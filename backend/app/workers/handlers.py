"""Job handlers for the asynchronous QA pipeline (spec §17).

DISCOVERY -> TEST_GENERATION -> TEST_VALIDATION              (test design pipeline)
TEST_EXECUTION -> RESULT_NORMALIZATION -> FAILURE_ANALYSIS -> REPORT_GENERATION  (run pipeline)

Each handler is idempotent where practical and commits partial progress so that a crash or
cancellation never loses completed work.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.redaction import redact_obj, secret_registry
from app.db.session import SessionLocal
from app.models import (
    AIAnalysis,
    ApplicationElement,
    ApplicationPage,
    Credential,
    DiscoveryRun,
    Environment,
    EvidenceArtifact,
    Job,
    Organization,
    Project,
    Report,
    Requirement,
    StepResult,
    Target,
    TestCase,
    TestCaseVersion,
    TestResult,
    TestRun,
)
from app.models.enums import JobStatus, JobType, UsageKind, WebhookEvent
from app.schemas.domain import ExecutionResult
from app.services import jobs as jobsvc
from app.services.analysis.analyzer import analyze_failures, analyze_run
from app.services.audit import Actor, audit
from app.services.credentials import build_auth_config, get_session_state
from app.services.discovery.crawler import DiscoveryConfig, discover
from app.services.execution.adapter import ExecutableTest, ExecutionContext, ExecutionSettings, get_adapter
from app.services.execution.safety import SafetyPolicy, plan_run
from app.services.generation.generator import analyze_discovery, generate_tests
from app.services.llm.budget import ai_enabled, generation_budget, max_ai_tests, run_budget
from app.services.generation.validator import PRIORITY_ORDER, cap_per_condition, dedupe, scenario_key, validate_test
from app.services.inputs.openapi import generate_api_tests
from app.services.llm.client import cap
from app.services.reports.builder import build_report_data, render_pdf
from app.services.scope import Scope
from app.services.storage import get_storage
from app.services.test_cases import approve, condition_for, create_test_case, existing_hashes, review_before_run
from app.services.usage import record_usage
from app.services.webhooks import emit

logger = logging.getLogger(__name__)


class NonRetryableError(Exception):
    """Configuration/authorization problems that retries cannot fix."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


class _Throttled:
    """Cheap cancellation probe: re-reads the DB flag at most every `interval` seconds."""

    def __init__(self, job_id: str, run_id: str | None = None, interval: float = 2.0) -> None:
        self.job_id, self.run_id, self.interval = job_id, run_id, interval
        self._last, self._value = 0.0, False

    def __call__(self) -> bool:
        if self._value:
            return True
        now = time.monotonic()
        if now - self._last >= self.interval:
            self._last = now
            with SessionLocal() as db:
                job = db.get(Job, self.job_id)
                run = db.get(TestRun, self.run_id) if self.run_id else None
                self._value = bool((job and job.cancel_requested) or (run and run.cancel_requested))
        return self._value


def scope_for(target: Target, env: Environment | None, project_settings: dict | None = None) -> Scope:
    return Scope(allowed_domains=list(target.allowed_domains or []), excluded_paths=list(target.excluded_paths or []),
                 allow_private=settings.allow_private_network_targets,
                 allow_static_assets=bool((project_settings or {}).get("auto_allow_asset_hosts", True)),
                 allow_site_family=bool((project_settings or {}).get("auto_allow_site_hosts", True)))


def _require_authorization(target: Target) -> None:
    if not target.authorization_confirmed:
        raise NonRetryableError("Testing is not authorized: the client must confirm authorization for this target first")


def _chain(db: Session, job: Job, job_type: JobType, input: dict, **kw) -> Job:
    return jobsvc.create_and_enqueue(db, job_type, org_id=job.org_id, project_id=job.project_id, input=input,
                                     correlation_id=job.correlation_id, parent_job_id=job.id,
                                     idempotency_key=f"{job.id}:{job_type.value}", created_by=job.created_by, **kw)


# ---------------------------------------------------------------------------------------------------------------------
# DISCOVERY
# ---------------------------------------------------------------------------------------------------------------------
def discovery_pacing(environment_type: str | None) -> dict:
    """A production site is crawled like a patient visitor: paced page loads and fewer exploratory clicks."""
    if (environment_type or "production") == "production":
        return {"page_delay_ms": 1500, "max_interactions": 8}
    return {}


def handle_discovery(db: Session, job: Job) -> dict:
    dr = db.get(DiscoveryRun, job.discovery_run_id)
    target = db.get(Target, dr.target_id)
    env = db.get(Environment, target.environment_id)
    project = db.get(Project, dr.project_id)
    _require_authorization(target)
    cred = db.get(Credential, env.credential_id) if env and env.credential_id else None
    auth = build_auth_config(db, cred)
    if auth and auth.auth_type == "recorded":
        # Record login: a session that passes its health check (or a replay of the recorded steps), never a guess.
        state, msg = get_session_state(db, cred, auth, scope_for(target, env, project.settings), env.id)
        auth.storage_state = state
        auth.recorded = {**(auth.recorded or {}), "problem": "" if state else msg,
                         "memory_only": bool(state and state.get("_memory_only"))}
    dr.status, dr.started_at, dr.job_id = "running", _now(), job.id
    db.commit()
    storage = get_storage()
    prefix = f"projects/{project.id}/discovery/{dr.id}"
    shots: dict[str, dict] = {}

    def sink(page_key: str, png: bytes) -> str:
        obj = storage.put(f"{prefix}/{page_key}.png", png, "image/png")
        shots[page_key] = {"key": obj.key, "size": obj.size, "sha": obj.sha256}
        return obj.key

    cancelled = _Throttled(job.id)
    cfg = DiscoveryConfig(
        start_url=target.url, allowed_domains=list(target.allowed_domains), excluded_paths=list(target.excluded_paths),
        max_pages=target.max_pages, max_depth=target.max_depth, respect_robots=target.respect_robots,
        allow_form_probing=target.allow_form_probing, allow_destructive=target.allow_destructive_discovery,
        browser=env.browser if env else "chromium", viewport=(env.viewport_width, env.viewport_height) if env else (1366, 768),
        auth=auth, allow_private=settings.allow_private_network_targets,
        origin_rules=(project.settings or {}).get("origin_rules") or {},
        allow_static_assets=bool((project.settings or {}).get("auto_allow_asset_hosts", True)),
        allow_site_family=bool((project.settings or {}).get("auto_allow_site_hosts", True)),
        overlays=(project.settings or {}).get("overlays") or {},
        samples_per_template=int((project.settings or {}).get("samples_per_template", 3)),
        max_seconds=int((project.settings or {}).get("discovery_max_seconds", 900)),
        **discovery_pacing((project.settings or {}).get("environment_type")),
    )
    try:
        app_map = asyncio.run(discover(cfg, progress=lambda p, m: jobsvc.update_progress(job.id, p, m),
                                       cancelled=cancelled, screenshot_sink=sink))
    finally:
        if auth:
            secret_registry.unregister(*auth.secret_values())

    jobsvc.update_progress(job.id, 94, "Analyzing application structure")
    # No AI on an empty map: there is nothing to analyse, and the call would only cost money.
    insights = analyze_discovery(db, app_map, org_id=project.org_id, project_id=project.id, job_id=job.id) \
        if app_map["pages"] else {}
    if insights and not insights.get("error"):
        app_map["ai_insights"] = insights
        known = {j["type"] for j in app_map["journeys"]}
        for j in insights.get("journeys", []):
            if j.get("type") not in known:
                app_map["journeys"].append({
                    "journey_key": f"J-{len(app_map['journeys']) + 1:03d}", "name": j.get("name", "")[:120],
                    "type": j.get("type", "other"), "page_refs": j.get("page_refs", [])[:8], "steps": j.get("steps", [])[:10],
                    "confidence": float(j.get("confidence", 0.5)), "inferred": True, "source": "ai",
                })
    elif insights and insights.get("error"):
        app_map["ai_insights"] = {"error": insights["error"]}

    app_map["target"]["hosted_preview"] = target.target_type == "hosted_preview"
    obj = storage.put(f"{prefix}/application_map.json", json.dumps(app_map, default=str).encode(), "application/json")
    db.add(EvidenceArtifact(project_id=project.id, discovery_run_id=dr.id, kind="app_map", object_key=obj.key,
                            content_type="application/json", size_bytes=obj.size, sha256=obj.sha256))
    for p in app_map["pages"]:
        page = ApplicationPage(
            discovery_run_id=dr.id, project_id=project.id, page_key=p["page_key"], url=p["url"][:2000], route=p["route"][:2000],
            title=p.get("title", "")[:500], depth=p["depth"], status_code=p.get("status_code"), page_kinds=p["page_kinds"],
            visible_text=p.get("visible_text", "")[:4000], headings=p.get("headings", []), forms=p.get("forms", []),
            links=p.get("links", [])[:200], console_errors=p.get("console_errors", []), network_errors=p.get("network_errors", []),
            api_calls=p.get("api_calls", []), screenshot_key=p.get("screenshot_key", ""), requires_auth=p.get("requires_auth", False),
        )
        db.add(page)
        db.flush()
        if p["page_key"] in shots:
            s = shots[p["page_key"]]
            db.add(EvidenceArtifact(project_id=project.id, discovery_run_id=dr.id, kind="screenshot", object_key=s["key"],
                                    content_type="image/png", size_bytes=s["size"], sha256=s["sha"], meta={"page_key": p["page_key"]}))
        for e in p["elements"]:
            db.add(ApplicationElement(
                page_id=page.id, discovery_run_id=dr.id, element_key=e["element_key"], element_type=e["element_type"][:40],
                tag=e["tag"], role=(e["role"] or "")[:60], accessible_name=e["accessible_name"][:500], label=e["label"][:500],
                test_id=e["test_id"][:200], placeholder=e["placeholder"][:300], input_type=e["input_type"][:40],
                field_name=e["field_name"][:200], css=e["css"], xpath=e["xpath"], locators=e["locators"],
                validation=e["validation"], options=e["options"], form_key=e["form_key"], href=e["href"][:2000],
                is_destructive=e["is_destructive"], visible=e["visible"],
            ))
    stats = app_map["stats"]
    dr.app_map, dr.app_map_key = app_map, obj.key
    dr.pages_found, dr.elements_found, dr.forms_found = stats["pages"], stats["elements"], stats["forms"]
    dr.journeys_found = len(app_map["journeys"])
    dr.blocked_requests = stats["blocked_requests"]
    dr.errors = app_map["errors"][:100]
    dr.ai_summary = redact_obj(insights or {})
    was_cancelled = cancelled()
    auth_failed = app_map["authentication"]["status"] == "failed"
    dr.status = "cancelled" if was_cancelled else ("failed" if not app_map["pages"] else ("partial" if auth_failed else "completed"))
    dr.finished_at = _now()
    record_usage(db, project.org_id, UsageKind.DISCOVERY.value, 1, project_id=project.id)
    audit(db, action="discovery.completed", org_id=project.org_id, project_id=project.id, entity_type="discovery_run",
          entity_id=dr.id, details={"status": dr.status, "pages": dr.pages_found, "elements": dr.elements_found,
                                    "blocked_requests": dr.blocked_requests})
    db.commit()
    emit(db, project.org_id, project.id, WebhookEvent.DISCOVERY_COMPLETED.value,
         {"discovery_run_id": dr.id, "status": dr.status, "pages": dr.pages_found})
    if dr.status in ("completed", "partial") and any("needs_conversion" in (t.tags or []) for t in db.scalars(
            select(TestCase).where(TestCase.project_id == project.id, TestCase.deleted_at.is_(None)))):
        _chain(db, job, JobType.REQUIREMENT_PROCESSING, {"reason": "convert imported manual tests"})
    if job.input.get("auto_generate") and dr.status in ("completed", "partial"):
        _chain(db, job, JobType.TEST_GENERATION, {"discovery_run_id": dr.id, "max_tests": job.input.get("max_tests"),
                                                  "auto_run": bool(job.input.get("auto_run"))})
    if dr.status == "failed":
        # The job must not say "succeeded" when nothing was mapped: the dashboard shows this reason.
        raise NonRetryableError(no_pages_reason(app_map))
    return {"discovery_run_id": dr.id, "status": dr.status, "stats": stats, "cancelled": was_cancelled}


def no_pages_reason(app_map: dict) -> str:
    """Why discovery mapped no pages, in words a dashboard user can act on."""
    errors = app_map.get("errors") or []
    access = app_map.get("access") or {}
    if access.get("blocked"):
        return f"Discovery mapped no pages: the site blocks automated browsers ({access.get('reason')})."
    visits = [e for e in errors if e.get("stage") == "visit"]
    if visits and all("Timeout" in (e.get("error") or "") for e in visits):
        return (f"Discovery mapped no pages: the site did not respond in time ({len(visits)} attempt(s), the last "
                "with a longer wait). It may be down or overloaded; run discovery again later.")
    if visits and any("ERR_CERT" in (e.get("error") or "") for e in visits):
        return ("Discovery mapped no pages: the site's security certificate is not valid for its address (a problem on "
                "the site's side), so the platform did not open it. Nothing was tested.")
    if (app_map.get("skipped_links") or {}).get("robots_disallowed") and not visits:
        # Release bar round 2, site 4 (JPetStore): robots.txt says "Disallow: /" for every crawler.
        return ("Discovery mapped no pages: the site's robots.txt asks automated crawlers not to visit it, and the "
                "platform respects that. Nothing was tested. If you own the site, allow the crawler in robots.txt or "
                "turn off 'respect robots.txt' for this target.")
    if visits:
        return f"Discovery mapped no pages: the start page could not be loaded ({(visits[0].get('error') or '').splitlines()[0][:200]})."
    return "Discovery mapped no pages: check the start URL, the allowed domains and the excluded paths."


# ---------------------------------------------------------------------------------------------------------------------
# TEST_GENERATION
# ---------------------------------------------------------------------------------------------------------------------
def _requirements_for_generation(db: Session, project_id: str) -> tuple[list[dict], list[dict]]:
    reqs = db.scalars(select(Requirement).where(Requirement.project_id == project_id, Requirement.is_active.is_(True),
                                                Requirement.status == "processed")).all()
    context, api_tests = [], []
    for r in reqs:
        if r.kind == "openapi":
            api_tests += generate_api_tests(r.parsed, requirement_ref=f"DOC-{r.id[:8]}")
        elif r.kind == "manual_tests":
            continue  # imported directly as test cases at upload time
        else:
            context.append({"ref": f"DOC-{r.id[:8]}", "title": r.title or r.filename, "kind": r.kind,
                            "items": cap((r.parsed or {}).get("items", []), 120), "text": cap(r.extracted_text, 3000)})
    return context, api_tests


def _explore(db: Session, project: Project, dr: DiscoveryRun, app_map: dict, requirements: list[dict], budget, job: Job):
    """Guided exploration with the project's safety settings and, for signed-in goals, a checked session."""
    from app.services.generation.explorer import Explorer, plan_goals

    target = db.get(Target, dr.target_id)
    env = db.get(Environment, target.environment_id)
    scope = scope_for(target, env, project.settings)
    s = project.settings or {}
    env_type = s.get("environment_type") or "production"
    sm = s.get("safe_mode") or {}
    data_allowed = env_type != "production" or bool(sm.get("allow_data_creation"))
    state = None
    cred = db.get(Credential, env.credential_id) if env and env.credential_id else None
    auth = build_auth_config(db, cred)
    try:
        if auth and auth.auth_type in ("form_login", "storage_state", "recorded"):
            state, _ = get_session_state(db, cred, auth, scope, env.id)
            db.commit()
        reqs = []
        for doc in requirements:
            for n, it in enumerate(doc.get("items") or [], start=1):
                text = it if isinstance(it, str) else (it.get("text") or it.get("statement") or it.get("title") or "")
                if text:
                    reqs.append({"text": text, "ref": f"{doc['ref']}#{n}"})
        goals = plan_goals(app_map, reqs, signed_in=bool(state), data_allowed=data_allowed,
                           max_goals=int(s.get("exploration_goals", 10)))
        ex = Explorer(db, base_url=env.base_url, scope=scope, org_id=project.org_id, project_id=project.id, job_id=job.id,
                      budget=budget, storage_state=state, block_writes=not data_allowed,
                      allow_purchases=bool(sm.get("allow_purchases")) and env_type != "production",
                      environment_type=env_type)
        return asyncio.run(ex.run(goals))
    finally:
        if auth:
            secret_registry.unregister(*auth.secret_values())


def _prior_failures(db: Session, project_id: str) -> list[dict]:
    last = db.scalars(select(TestRun).where(TestRun.project_id == project_id, TestRun.status.in_(["completed", "partial"]))
                      .order_by(TestRun.created_at.desc()).limit(1)).first()
    if not last:
        return []
    rows = db.execute(select(TestResult, TestCase.title).join(TestCase, TestCase.id == TestResult.test_case_id)
                      .where(TestResult.run_id == last.id, TestResult.is_final.is_(True),
                             TestResult.status.in_(["FAILED", "BLOCKED"]))).all()
    return cap([{"test_id": r.TestResult.test_key, "title": r.title, "failed_step": cap(r.TestResult.failed_step, 150),
                 "error_type": r.TestResult.error_type, "error": cap(r.TestResult.error_message, 150)} for r in rows], 15)


def handle_generation(db: Session, job: Job) -> dict:
    project = db.get(Project, job.project_id)
    dr_id = job.input.get("discovery_run_id")
    dr = db.get(DiscoveryRun, dr_id) if dr_id else db.scalars(
        select(DiscoveryRun).where(DiscoveryRun.project_id == project.id, DiscoveryRun.status.in_(["completed", "partial"]))
        .order_by(DiscoveryRun.created_at.desc()).limit(1)).first()
    requirements, api_tests = _requirements_for_generation(db, project.id)
    if dr is None and not requirements and not api_tests:
        failed = db.scalars(select(DiscoveryRun).where(DiscoveryRun.project_id == project.id)
                            .order_by(DiscoveryRun.created_at.desc()).limit(1)).first()
        if failed is not None and failed.status == "failed":
            raise NonRetryableError(no_pages_reason(failed.app_map or {}) + " Tests are generated from a discovery that "
                                    "mapped pages.")
        raise NonRetryableError("Run discovery or upload requirements / an API specification before generating tests")
    app_map = dr.app_map if dr else {"pages": [], "journeys": [], "target": {}}
    env = db.scalars(select(Environment).where(Environment.project_id == project.id)
                     .order_by(Environment.is_default.desc())).first()
    has_creds = bool(env and env.credential_id)
    max_tests = int(job.input.get("max_tests") or project.settings.get("max_tests_per_generation", 40))
    existing_titles = list(db.scalars(select(TestCase.title).where(TestCase.project_id == project.id,
                                                                   TestCase.deleted_at.is_(None))).all())
    jobsvc.update_progress(job.id, 10, "Generating test cases")
    budget = generation_budget(db, project, job.id)
    # Client delivery, part 2: functional tests come from guided exploration (the AI makes one small decision per call
    # on elements actually on the page; a test is kept only if it replays twice). The older mode, where the AI writes
    # whole tests, stays available as a project setting.
    explore = (project.settings or {}).get("functional_tests", "explore") == "explore" and dr is not None \
        and ai_enabled(project.settings) and bool(app_map.get("pages"))
    outcome = generate_tests(db, app_map=app_map, requirements=requirements, prior_failures=_prior_failures(db, project.id),
                             existing_titles=existing_titles, org_id=project.org_id, project_id=project.id, job_id=job.id,
                             max_tests=max_tests, has_credentials=has_creds,
                             include_baseline=job.input.get("include_baseline", True), focus=job.input.get("focus", ""),
                             budget=budget, max_ai_tests=0 if explore else max_ai_tests(project.settings),
                             use_cache=not job.input.get("bypass_cache", False),
                             coverage=(project.settings or {}).get("coverage"))
    candidates = [{"spec": c.spec.model_dump(), "origin": c.origin, "generation_id": c.generation_id} for c in outcome.candidates]
    if explore:
        jobsvc.update_progress(job.id, 40, "Exploring the site to build functional tests (one AI decision per step)")
        ex = _explore(db, project, dr, app_map, requirements, budget, job)
        candidates += [{"spec": spec, "origin": "ai_explored", "generation_id": (ex.generation_ids or [None])[0]}
                       for spec in ex.specs]
        outcome.coverage_notes.append(
            f"Guided exploration: {ex.stats['goals']} goal(s), {ex.stats['ai_calls']} AI decision(s), "
            f"{ex.stats['refused']} refused, {ex.stats['kept']} test(s) kept after two replays"
            + (f"; dropped: {', '.join(f'{k} {v}' for k, v in ex.stats['discarded'].items())}" if ex.stats["discarded"] else ""))
        outcome.coverage_notes += ex.notes[:10]
        outcome.llm_used = outcome.llm_used or ex.stats["ai_calls"] > 0
    candidates += [{"spec": t, "origin": "api_spec", "generation_id": None} for t in api_tests]
    payload = {"discovery_run_id": dr.id if dr else None, "candidates": candidates, "conflicts": outcome.conflicts,
               "rejected": outcome.rejected, "coverage_notes": outcome.coverage_notes, "assumptions": outcome.assumptions,
               "ai_budget": budget.as_dict(), "max_ai_tests": max_ai_tests(project.settings)}
    obj = get_storage().put(f"projects/{project.id}/generation/{job.id}/candidates.json",
                            json.dumps(payload, default=str).encode(), "application/json")
    audit(db, action="tests.generation_completed", org_id=project.org_id, project_id=project.id, entity_type="job",
          entity_id=job.id, details={"candidates": len(candidates), "rejected": len(outcome.rejected),
                                     "llm_used": outcome.llm_used, "conflicts": len(outcome.conflicts)})
    db.commit()
    _chain(db, job, JobType.TEST_VALIDATION, {"candidates_key": obj.key, "discovery_run_id": payload["discovery_run_id"],
                                              "auto_run": bool(job.input.get("auto_run"))})
    return {"candidates": len(candidates), "rejected": len(outcome.rejected), "llm_used": outcome.llm_used,
            "llm_error": outcome.llm_error, "conflicts": outcome.conflicts[:50], "coverage_notes": outcome.coverage_notes[:20],
            "assumptions": outcome.assumptions[:20], "generation_ids": outcome.generation_ids, "candidates_key": obj.key,
            "ai_budget": budget.as_dict(), "ai_test_cap_reached": outcome.ai_test_cap_reached}


# ---------------------------------------------------------------------------------------------------------------------
# TEST_VALIDATION
# ---------------------------------------------------------------------------------------------------------------------
def retire_outdated_rule_tests(db: Session, project_id: str, rule_candidates: list, dr) -> list[str]:
    """Rule-based tests no person ever edited are kept in step with the latest discovery: one the new discovery no
    longer produces (a page now known to be dead) is disabled with the reason; one it produces with different steps (a
    rule the platform now builds differently) gets the new steps as a new version. Tests a person wrote or edited, and AI
    tests, are never touched. Only when this generation ran the rule-based generator. Returns the retired keys; refreshed
    ones are tagged "refreshed"."""
    from app.services.generation.validator import title_key
    from app.services.test_cases import _add_version

    if dr is None or not rule_candidates:
        return []
    by_title = {title_key(v[1].get("title", "")): v for v in rule_candidates}
    hashes = {v[2].dedupe_hash for v in rule_candidates} - {""}
    edited = set(db.scalars(select(TestCaseVersion.test_case_id).where(TestCaseVersion.created_by.is_not(None))))
    out = []
    for t in db.scalars(select(TestCase).where(TestCase.project_id == project_id, TestCase.deleted_at.is_(None),
                                               TestCase.origin == "heuristic", TestCase.is_enabled.is_(True))):
        if t.id in edited or t.dedupe_hash in hashes:
            continue  # a person's version, or exactly what discovery produces now
        fresh = by_title.get(title_key(t.title))
        if fresh is not None and not fresh[1].get("steps"):
            continue
        if fresh is not None:
            # Same check, built differently now (Pilot 3: link checks kept a not-found fingerprint fixed since).
            t.steps, t.dedupe_hash = fresh[1]["steps"], fresh[2].dedupe_hash
            t.expected_result = fresh[1].get("expected_result", t.expected_result)
            t.current_version += 1
            t.tags = list(dict.fromkeys(list(t.tags or []) + ["refreshed"]))
            _add_version(db, t, reason=f"refreshed by the discovery of {dr.created_at:%Y-%m-%d %H:%M}", user_id=None,
                         by_ai=False, generation_id=None)
            continue
        t.is_enabled = False
        t.tags = list(dict.fromkeys(list(t.tags or []) + ["outdated"]))
        t.validation_issues = list(t.validation_issues or []) + [
            f"Retired: the discovery of {dr.created_at:%Y-%m-%d %H:%M} no longer produces this rule-based test "
            "(the page or the rule changed). Enable it again to keep running it."]
        out.append(t.test_key)
    return out


def retire_outdated_explored_tests(db: Session, project_id: str, explored_candidates: list) -> list[str]:
    """An explored test records what the site did when it was explored. When a new exploration has produced tests, the
    explored tests of earlier explorations that it did not produce again are retired (disabled, with the reason), so an
    expectation recorded before the site or the platform changed is not checked for ever (proof run 2: TC-0103).
    Tests a person edited are never touched. Returns the retired keys."""
    if not explored_candidates:
        return []
    hashes = {v[2].dedupe_hash for v in explored_candidates} - {""}
    edited = set(db.scalars(select(TestCaseVersion.test_case_id).where(TestCaseVersion.created_by.is_not(None))))
    out = []
    for t in db.scalars(select(TestCase).where(TestCase.project_id == project_id, TestCase.deleted_at.is_(None),
                                               TestCase.origin == "ai_explored", TestCase.is_enabled.is_(True))):
        if t.id in edited or t.dedupe_hash in hashes:
            continue
        t.is_enabled = False
        t.tags = list(dict.fromkeys(list(t.tags or []) + ["outdated"]))
        t.validation_issues = list(t.validation_issues or []) + [
            f"Retired: the exploration of {_now():%Y-%m-%d %H:%M} did not produce this test again (it recorded what the "
            "site did at an earlier time). Enable it again to keep running it."]
        out.append(t.test_key)
    return out


def reinstate_retired_tests(db: Session, project_id: str, candidates: list) -> tuple[list[str], list[str]]:
    """Tests retired by an earlier generation. One this generation produces again (same steps) is switched back on,
    with its retirement note removed; the others stay retired and must not block or crowd out what this generation
    produced (Toolshop: retired explored tests left the project with none, the new ones dropped as their duplicates).
    Returns (reinstated keys, keys still retired)."""
    hashes = {v[2].dedupe_hash for v in candidates} - {""}
    back, still = [], []
    for t in db.scalars(select(TestCase).where(TestCase.project_id == project_id, TestCase.deleted_at.is_(None),
                                               TestCase.is_enabled.is_(False),
                                               TestCase.origin.in_(["heuristic", "ai_explored"]))):
        if "outdated" not in (t.tags or []):
            continue  # switched off by a person
        if t.dedupe_hash and t.dedupe_hash in hashes:
            t.is_enabled = True
            t.tags = [x for x in (t.tags or []) if x != "outdated"]
            t.validation_issues = [x for x in (t.validation_issues or []) if not str(x).startswith("Retired:")]
            back.append(t.test_key)
        else:
            still.append(t.test_key)
    return back, still


def handle_validation(db: Session, job: Job) -> dict:
    if job.output.get("created"):
        return job.output  # idempotent re-delivery
    project = db.get(Project, job.project_id)
    payload = json.loads(get_storage().get(job.input["candidates_key"]))
    dr = db.get(DiscoveryRun, payload["discovery_run_id"]) if payload.get("discovery_run_id") else None
    app_map = dr.app_map if dr else {"pages": []}
    dr_target = db.get(Target, dr.target_id) if dr else None
    target = dr_target or db.scalars(select(Target).where(Target.project_id == project.id).order_by(Target.created_at)).first()
    env = db.get(Environment, target.environment_id) if target else None
    scope = scope_for(target, env) if target else Scope(allowed_domains=[])
    base_url = (env.base_url if env else "") or (target.url if target else "")
    from app.services.generation.validator import build_index

    indexes = build_index(app_map)
    has_creds = bool(env and env.credential_id)
    held_for_review = review_before_run(project.settings)
    auto_approved: list[str] = []
    not_approved: list[dict] = []
    validated = []
    for i, c in enumerate(payload["candidates"]):
        spec, rep = validate_test(dict(c["spec"]), app_map, scope, base_url, indexes=indexes, has_credentials=has_creds)
        validated.append((f"cand-{i}", spec, rep, c["origin"], c.get("generation_id")))
    # Preference for dedup: higher confidence first, then priority.
    validated.sort(key=lambda v: (-v[2].confidence, PRIORITY_ORDER.get(v[2].priority, 2)))
    retired = retire_outdated_rule_tests(db, project.id, [v for v in validated if v[3] == "heuristic"], dr)
    retired += retire_outdated_explored_tests(db, project.id, [v for v in validated if v[3] == "ai_explored"])
    ex_hash, ex_titles = existing_hashes(db, project.id)
    existing = list(db.scalars(select(TestCase).where(TestCase.project_id == project.id, TestCase.deleted_at.is_(None))))
    ex_scenarios = {scenario_key({"category": t.category}, t.steps or [], indexes): t.test_key for t in existing}
    # A retired test is replaced by what this generation produced, not counted as "already there".
    reinstated, still_retired = reinstate_retired_tests(db, project.id, validated)
    gone = (set(retired) | set(still_retired)) - set(reinstated)
    ex_hash, ex_titles, ex_scenarios = ({k: v for k, v in d.items() if v not in gone} for d in (ex_hash, ex_titles, ex_scenarios))
    dups = dedupe([(v[0], v[2]) for v in validated], ex_hash, ex_titles, ex_scenarios)
    # Keep the suite proportionate: at most N test cases per test condition (existing ones included).
    limit = int(project.settings.get("max_tests_per_condition", 8))
    ex_counts: dict[str, int] = {}
    for t in existing:
        if t.test_key in gone:
            continue  # retired tests take no place in the suite
        ex_counts[t.test_condition] = ex_counts.get(t.test_condition, 0) + 1
    ordered = sorted((v for v in validated if v[0] not in dups),
                     key=lambda v: (PRIORITY_ORDER.get(v[2].priority, 2), -v[2].confidence))
    # Rule-based page audits (links, images, accessibility...) are one per page and bounded by the generator; capping
    # them at N would leave most pages unchecked (RUN-2026-000030), so only other tests count against the cap.
    from app.services.generation.heuristic import audit_kind
    capped = cap_per_condition([(v[0], v[1].get("test_condition") or condition_for(v[1]), v[2]) for v in ordered
                                if not (v[3] == "heuristic" and audit_kind(v[1]))], limit, ex_counts)
    conflicts_by_title: dict[str, list] = {}
    for c in payload.get("conflicts", []):
        conflicts_by_title.setdefault(c.get("test_title", ""), []).append(c)
    created, duplicates, blocked, over_cap = [], [], 0, []
    ai_cap = int(payload.get("max_ai_tests", max_ai_tests(project.settings)))
    ai_created, over_ai_cap = 0, []
    tmp_to_key: dict[str, str] = {}
    from app.models import AIGeneration

    for tid, spec, rep, origin, gen_id in sorted(validated, key=lambda v: PRIORITY_ORDER.get(v[2].priority, 2)):
        if tid in dups:
            dup_of = dups[tid]
            duplicates.append({"title": spec["title"], "duplicate_of": tmp_to_key.get(dup_of, dup_of), "origin": origin})
            continue
        if tid in capped:
            over_cap.append({"title": spec["title"], "test_condition": spec.get("test_condition") or condition_for(spec),
                             "origin": origin})
            continue
        if origin == "ai_generated":
            if ai_created >= ai_cap:
                over_ai_cap.append({"title": spec["title"], "origin": origin})
                continue
            ai_created += 1
        spec["conflicts"] = spec.get("conflicts", []) + conflicts_by_title.get(spec["title"], [])
        gen = db.get(AIGeneration, gen_id) if gen_id else None
        tc = create_test_case(db, project.id, spec, origin=origin, report=rep, generation_id=gen_id,
                              discovery_run_id=dr.id if dr else None, prompt_version=gen.prompt_version if gen else "",
                              reason=f"generated ({origin})")
        tmp_to_key[tid] = tc.test_key
        created.append(tc.test_key)
        blocked += int(rep.blocking)
        if not held_for_review:
            # Final goal, part D: no manual step in a normal run. Approved by the platform, and labelled so.
            ok, why = approve(db, tc, mode="auto")
            (auto_approved if ok else not_approved).append(tc.test_key if ok else {"test_id": tc.test_key, "reason": why})
    audit(db, action="tests.validated", org_id=project.org_id, project_id=project.id, entity_type="job", entity_id=job.id,
          details={"created": len(created), "duplicates": len(duplicates), "over_condition_cap": len(over_cap),
                   "blocking_issues": blocked})
    if auto_approved or not_approved:
        audit(db, action="tests.auto_approved", org_id=project.org_id, project_id=project.id, entity_type="job",
              entity_id=job.id, details={"approved": len(auto_approved), "left_for_review": len(not_approved)})
    out = {"auto_approved": len(auto_approved), "left_for_review": not_approved[:100], "held_for_review": held_for_review,
           "created": created, "retired_outdated": retired, "reinstated": reinstated, "duplicates": duplicates, "over_condition_cap": over_cap[:100], "blocking_issues": blocked,
           "over_ai_test_cap": over_ai_cap[:100], "ai_budget": payload.get("ai_budget"),
           "conflicts": payload.get("conflicts", [])[:50], "rejected": payload.get("rejected", [])[:50],
           "coverage_notes": payload.get("coverage_notes", [])[:20], "assumptions": payload.get("assumptions", [])[:20]}
    job.output = out
    db.commit()
    emit(db, project.org_id, project.id, WebhookEvent.GENERATION_COMPLETED.value,
         {"created": len(created), "duplicates": len(duplicates)})
    if job.input.get("auto_run"):
        out["auto_run"] = start_automatic_run(db, project, job, held_for_review)
        job.output = out
        db.commit()
    return out


def start_automatic_run(db: Session, project: Project, job: Job, held_for_review: bool) -> dict:
    """The run that follows discovery and generation with no manual step: every approved, enabled test of the project.
    Not started when the project holds tests for review, or when a rule of a normal run refuses it (the reason is kept)."""
    from types import SimpleNamespace

    from fastapi import HTTPException

    from app.api.routes.runs import _create_run
    from app.services.audit import Actor
    from app.services.test_cases import RUNNABLE_STATUSES

    if held_for_review:
        return {"started": False, "reason": "the project holds generated tests for a person's approval"}
    target = db.scalars(select(Target).where(Target.project_id == project.id).order_by(Target.created_at)).first()
    env = db.get(Environment, target.environment_id) if target and target.environment_id else None
    if not target or not env:
        return {"started": False, "reason": "the project has no target and environment"}
    tests = list(db.scalars(select(TestCase).where(TestCase.project_id == project.id, TestCase.deleted_at.is_(None),
                                                   TestCase.status.in_(RUNNABLE_STATUSES), TestCase.is_enabled.is_(True))
                            .order_by(TestCase.test_key)))
    who = SimpleNamespace(user_id=job.created_by, actor=lambda: Actor(user_id=job.created_by, label="automatic run"))
    try:
        run = _create_run(db, project, who, tests, env=env, target=target, trigger="automatic")
        db.commit()
    except HTTPException as exc:
        db.rollback()
        return {"started": False, "reason": str(exc.detail)}
    return {"started": True, "run_id": run.id, "run_key": run.run_key, "tests": len(tests)}


# ---------------------------------------------------------------------------------------------------------------------
# TEST_EXECUTION
# ---------------------------------------------------------------------------------------------------------------------
def _latest_app_map(db: Session, project_id: str) -> dict:
    dr = db.scalars(select(DiscoveryRun).where(DiscoveryRun.project_id == project_id,
                                               DiscoveryRun.status.in_(["completed", "partial"]))
                    .order_by(DiscoveryRun.created_at.desc()).limit(1)).first()
    return dr.app_map if dr else {}


def _baseline_for(db: Session, project_id: str) -> dict:
    """Per-page errors learned during the latest discovery (empty for discoveries made before baselines existed)."""
    from app.services.execution.baseline import Baseline

    return Baseline.from_app_map(_latest_app_map(db, project_id)).as_dict()


def run_profiles(config: dict, env=None) -> list[dict]:
    """The run's browser x screen-size profiles (Part 6). A run with one profile keeps the key '' (as before)."""
    profiles = config.get("profiles") or []
    if not profiles:
        vp = config.get("viewport_tuple") or ([env.viewport_width, env.viewport_height] if env else [1366, 768])
        return [{"key": "", "browser": config.get("browser", "chromium"), "viewport": vp,
                 "label": f"{config.get('browser', 'chromium')} {vp[0]}x{vp[1]}"}]
    return profiles


def _ext(content_type: str) -> str:
    return {"image/png": "png", "application/zip": "zip", "video/webm": "webm", "application/json": "json",
            "text/html": "html"}.get(content_type, "bin")


def handle_execution(db: Session, job: Job) -> dict:
    run = db.get(TestRun, job.run_id)
    project = db.get(Project, run.project_id)
    org = db.get(Organization, project.org_id)
    env = db.get(Environment, run.environment_id)
    target = db.get(Target, run.target_id)
    _require_authorization(target)
    scope = scope_for(target, env, project.settings)
    if not scope.is_url_allowed(env.base_url):
        raise NonRetryableError(f"Cannot run: {scope.explain(env.base_url) or 'the environment URL is not allowed'}")
    cred = db.get(Credential, env.credential_id) if env.credential_id else None
    auth = build_auth_config(db, cred)
    storage_state, auth_error = None, ""
    planned: list[dict] = run.config.get("tests", [])
    profiles = run_profiles(run.config, env)
    done = set(db.execute(select(TestResult.test_case_id, TestResult.profile).where(
        TestResult.run_id == run.id, TestResult.is_final.is_(True))).all())
    done_ids = {tc for tc, _ in done}
    pending_by_profile = {pr["key"]: [p for p in planned if (p["test_case_id"], pr["key"]) not in done] for pr in profiles}
    pending = [p for pr in profiles for p in pending_by_profile[pr["key"]]]
    session: dict | None = None
    if auth and any(p.get("requires_auth") for p in pending) and auth.auth_type in ("form_login", "storage_state", "recorded"):
        jobsvc.update_progress(job.id, 2, "Establishing authenticated session")
        storage_state, msg = get_session_state(db, cred, auth, scope, env.id)
        if not storage_state:
            auth_error = msg
        # What happened to the signed-in session, for the run's validity: a run whose session was not valid is not scored.
        session = {"auth_type": auth.auth_type, "status": "ok" if storage_state else "failed", "renewals": 0,
                   "reason": "" if storage_state else msg, "checked_before_run": True}
        db.commit()

    run.status = "running"
    run.started_at = run.started_at or _now()
    run.progress_message = f"Executing {len(pending)} test(s)"
    db.commit()
    audit(db, action="run.execution_started", org_id=org.id, project_id=project.id, entity_type="test_run", entity_id=run.id,
          details={"pending": len(pending), "resumed": len(done_ids) > 0})
    db.commit()
    if not pending:
        _chain(db, job, JobType.RESULT_NORMALIZATION, {"run_id": run.id}, run_id=run.id)
        return {"executed": 0, "note": "nothing pending (all tests already have results)"}

    max_attempt = {(tc, pr): n for tc, pr, n in db.execute(
        select(TestResult.test_case_id, TestResult.profile, func.max(TestResult.attempt))
        .where(TestResult.run_id == run.id).group_by(TestResult.test_case_id, TestResult.profile)).all()}
    versions = {v.id: v for v in db.scalars(select(TestCaseVersion).where(
        TestCaseVersion.id.in_([p["version_id"] for p in planned])))}

    def executable(p: dict, profile: str) -> ExecutableTest:
        v = versions[p["version_id"]]
        snap = v.snapshot
        return ExecutableTest(
            test_case_id=p["test_case_id"], version_id=v.id, test_key=snap["test_id"], version=v.version, title=snap["title"],
            category=snap["category"], priority=snap["priority"], steps=snap["steps"], test_data=snap.get("test_data") or {},
            expected_result=snap["expected_result"], target_url=snap.get("target_url", ""),
            requires_auth=bool(snap.get("requires_auth")), is_destructive=bool(snap.get("is_destructive")),
            start_attempt=(max_attempt.get((p["test_case_id"], profile)) or 0) + 1, tags=list(snap.get("tags") or []))

    tests_by_profile = {pr["key"]: [executable(p, pr["key"]) for p in pending_by_profile[pr["key"]]] for pr in profiles}
    # Safe mode: decide before anything runs which tests may touch a production site (audit item 32). One plan for
    # the run: the submission limit counts once, and a test that submits a form or pays runs in one profile only.
    policy = SafetyPolicy.from_settings(run.config.get("environment_type"), run.config.get("safe_mode"))
    safety = plan_run([executable(p, profiles[0]["key"]) for p in planned], policy, app_map=_latest_app_map(db, project.id))
    for i, pr in enumerate(profiles):
        for t in tests_by_profile[pr["key"]]:
            t.safety_skip = safety.skip.get(t.test_key, "")
            t.no_retry = t.test_key in safety.no_retry
            t.block_writes = t.test_key in safety.block_writes
            if i and not t.safety_skip and t.test_key in safety.no_retry:
                t.safety_skip = (f"Runs in one browser and screen size only ({profiles[0]['label']}): it submits a form, "
                                 "so other profiles do not repeat it")
    tests = [t for pr in profiles for t in tests_by_profile[pr["key"]]]
    run.config = {**run.config, "safety": policy.as_dict() | safety.summary() | {"skipped_tests": safety.skip}}
    for t in db.scalars(select(TestCase).where(TestCase.id.in_([t.test_case_id for t in tests]))):
        t.status = "executing"
    db.commit()

    cfg = run.config
    es = ExecutionSettings(
        browser=profiles[0]["browser"], viewport=tuple(profiles[0]["viewport"]),
        workers=cfg.get("workers", 2), retries=cfg.get("retries", 1), retry_on=cfg.get("retry_on", ["Timeout", "Environment"]),
        step_timeout_ms=cfg.get("step_timeout_ms", 10000), test_timeout_ms=cfg.get("test_timeout_ms", 120000),
        navigation_timeout_ms=cfg.get("navigation_timeout_ms", 30000), screenshot_every_step=cfg.get("screenshot_every_step", False),
        trace_on_failure=cfg.get("trace_on_failure", True), video_enabled=cfg.get("video_enabled", False),
        allow_destructive=cfg.get("allow_destructive", False), origin_rules=cfg.get("origin_rules") or {},
        overlays=cfg.get("overlays") or {},
        session_spacing_ms=cfg.get("session_spacing_ms", 1500), user_agent_suffix=cfg.get("user_agent_suffix", ""),
        locale=cfg.get("locale", "en-US"), test_email=policy.test_email, baseline=_baseline_for(db, project.id),
        environment_type=run.config.get("environment_type") or "production")
    storage = get_storage()
    pending_evidence: dict[tuple[str, int], list[str]] = {}
    cancelled = _Throttled(job.id, run.id)
    started = time.monotonic()

    def _store_evidence(test_key, attempt, kind, data, ctype, step_index, meta) -> dict:
        key = f"projects/{project.id}/runs/{run.id}/{test_key}/a{attempt}/{kind}-{step_index or 0}-{uuid.uuid4().hex[:8]}.{_ext(ctype)}"
        obj = storage.put(key, data, ctype)
        with SessionLocal() as s:
            art = EvidenceArtifact(project_id=project.id, run_id=run.id, kind=kind, object_key=obj.key, content_type=ctype,
                                   size_bytes=obj.size, sha256=obj.sha256, step_index=step_index, meta=meta or {})
            s.add(art)
            s.commit()
            pending_evidence.setdefault((test_key, attempt), []).append(art.id)
            return {"artifact_id": art.id, "kind": kind, "object_key": obj.key, "step_index": step_index}

    async def evidence_sink(*args) -> dict:
        return await asyncio.to_thread(_store_evidence, *args)

    def _store_result(test: ExecutableTest, raw: dict) -> None:
        with SessionLocal() as s:
            existing = s.scalars(select(TestResult).where(TestResult.run_id == run.id, TestResult.test_case_id == test.test_case_id,
                                                          TestResult.profile == raw.get("profile", ""),
                                                          TestResult.attempt == raw["attempt"])).first()
            if existing:  # redelivered job: never duplicate or overwrite a recorded fact
                return
            tr = TestResult(
                run_id=run.id, test_case_id=test.test_case_id, test_case_version_id=test.version_id, test_key=test.test_key,
                test_version=test.version, attempt=raw["attempt"], profile=raw.get("profile", ""),
                is_final=raw.get("is_final", True), status=raw["status"],
                duration_ms=raw.get("duration_ms", 0), failed_step=raw.get("failed_step", ""),
                failed_step_index=raw.get("failed_step_index"), expected=raw.get("expected", ""), actual=raw.get("actual", ""),
                error_type=raw.get("error_type", ""), error_message=raw.get("error_message", ""), severity=raw.get("severity", ""),
                confidence=raw.get("confidence", 1.0), url=raw.get("url", ""), environment=raw.get("environment", {}),
                console_errors=raw.get("console_errors", []), network_failures=raw.get("network_failures", []),
                observations=raw.get("observations", []), blocked_requests=raw.get("blocked_requests", []),
                evidence_unavailable_reason=raw.get("evidence_unavailable_reason", "") or (
                    "No evidence captured for this outcome" if raw["status"] in ("FAILED", "BLOCKED") and not raw.get("evidence") else ""),
                failure_signature=raw.get("failure_signature", ""),
                checks_total=raw.get("checks_total", 0), checks_passed=raw.get("checks_passed", 0),
                checks_failed=raw.get("checks_failed", 0),
                checks_not_run=raw.get("checks_not_run", raw.get("checks_total", 0) - raw.get("checks_passed", 0) - raw.get("checks_failed", 0)),
                check_failures=raw.get("check_failures", []),
                started_at=datetime.fromisoformat(raw["started_at"]), finished_at=datetime.fromisoformat(raw["finished_at"]),
                finalized=True,
            )
            s.add(tr)
            s.flush()
            for st in raw.get("steps", []):
                s.add(StepResult(test_result_id=tr.id, step_index=st["step_index"], action=st["action"],
                                 description=st.get("description", "")[:2000], status=st["status"],
                                 duration_ms=st.get("duration_ms", 0), error=st.get("error", ""), url=st.get("url", ""),
                                 locator_used=st.get("locator_used", {}), details=st.get("details") or {},
                                 screenshot_artifact_id=(st.get("screenshot") or {}).get("artifact_id"), created_at=_now()))
            for art_id in pending_evidence.pop((test.test_key, raw["attempt"]), []):
                art = s.get(EvidenceArtifact, art_id)
                if art:
                    art.test_result_id = tr.id
            if tr.is_final:
                # Atomic increments: results from parallel workers finish concurrently in separate sessions.
                field = {"PASSED": "passed", "FAILED": "failed", "BLOCKED": "blocked", "SKIPPED": "skipped",
                         "ENVIRONMENT": "environment"}[tr.status]
                s.execute(update(TestRun).where(TestRun.id == run.id).values(
                    completed=TestRun.completed + 1, **{field: getattr(TestRun, field) + 1}))
                tc = s.get(TestCase, test.test_case_id)
                tc.last_result_status = tr.status
                tc.status = tr.status.lower()
            s.commit()

    async def result_sink(test: ExecutableTest, raw: dict) -> None:
        await asyncio.to_thread(_store_result, test, raw)

    async def progress(msg: str) -> None:
        def _p():
            with SessionLocal() as s:
                r = s.get(TestRun, run.id)
                r.progress_message = msg[:500]
                pct = int(100 * (r.completed or 0) / max(1, r.total))
                s.commit()
            jobsvc.update_progress(job.id, pct, msg)
        await asyncio.to_thread(_p)

    try:
        for pr in profiles:  # every selected browser x screen size; results are kept per profile
            if not tests_by_profile[pr["key"]] or cancelled():
                continue
            es_p = dataclasses.replace(es, browser=pr["browser"], viewport=tuple(pr["viewport"]))
            ctx = ExecutionContext(run_id=run.id, run_key=run.run_key, base_url=env.base_url, scope=scope, settings=es_p,
                                   evidence_sink=evidence_sink, result_sink=result_sink, is_cancelled=cancelled, auth=auth,
                                   auth_storage_state=storage_state, auth_error=auth_error,
                                   env_vars=env.variables or {}, progress=progress, profile=pr["key"])
            asyncio.run(get_adapter(cfg.get("adapter", "playwright")).execute(tests_by_profile[pr["key"]], ctx))
            storage_state, auth_error = ctx.auth_storage_state, ctx.auth_error  # a renewed session carries on
            if session is not None:
                session["renewals"] += sum(1 for e in ctx.session_log if e["event"] == "renewed")
                if ctx.session_lost:
                    session.update(status="lost", reason=ctx.auth_error)
    finally:
        if auth:
            secret_registry.unregister(*auth.secret_values())
        if session is not None:
            r = db.get(TestRun, run.id)
            r.config = {**(r.config or {}), "session": session}
            db.commit()
    elapsed = int((time.monotonic() - started) * 1000)
    db.expire_all()
    record_usage(db, org.id, UsageKind.EXECUTION_MS.value, elapsed, project_id=project.id, run_id=run.id)
    record_usage(db, org.id, UsageKind.TESTS_EXECUTED.value, len(tests), project_id=project.id, run_id=run.id)
    was_cancelled = cancelled()
    db.commit()
    _chain(db, job, JobType.RESULT_NORMALIZATION, {"run_id": run.id}, run_id=run.id)
    return {"executed": len(tests), "elapsed_ms": elapsed, "cancelled": was_cancelled}


# ---------------------------------------------------------------------------------------------------------------------
# RESULT_NORMALIZATION
# ---------------------------------------------------------------------------------------------------------------------
def handle_normalization(db: Session, job: Job) -> dict:
    run = db.get(TestRun, job.run_id)
    run.status = "normalizing"
    db.commit()
    planned = run.config.get("tests", [])
    profiles = [pr["key"] for pr in run_profiles(run.config)]
    finals = {(r.test_case_id, r.profile): r for r in db.scalars(select(TestResult).where(TestResult.run_id == run.id,
                                                                                         TestResult.is_final.is_(True)))}
    missing = [(p, pr) for pr in profiles for p in planned if (p["test_case_id"], pr) not in finals]
    for p, profile in missing:
        status = "SKIPPED" if run.cancel_requested else "BLOCKED"
        msg = "Run was cancelled before this test executed" if run.cancel_requested else \
            "No result recorded: execution did not complete for this test (engine or infrastructure failure)"
        v = db.get(TestCaseVersion, p["version_id"])
        prev_attempts = db.scalar(select(func.max(TestResult.attempt)).where(TestResult.run_id == run.id,
                                                                             TestResult.test_case_id == p["test_case_id"],
                                                                             TestResult.profile == profile)) or 0
        tr = TestResult(run_id=run.id, test_case_id=p["test_case_id"], test_case_version_id=p["version_id"],
                        test_key=v.snapshot["test_id"], test_version=v.version, attempt=prev_attempts + 1, is_final=True,
                        profile=profile,
                        status=status, expected=v.snapshot.get("expected_result", ""), error_message=msg,
                        error_type="" if status == "SKIPPED" else "Environment",
                        severity="" if status == "SKIPPED" else "Medium", confidence=0.9,
                        evidence_unavailable_reason="Test did not execute, so no evidence exists" if status == "BLOCKED" else "",
                        checks_total=sum(1 for st in v.snapshot.get("steps", []) if str(st.get("action", "")).startswith(("assert_", "audit_"))),
                        checks_not_run=sum(1 for st in v.snapshot.get("steps", []) if str(st.get("action", "")).startswith(("assert_", "audit_"))),
                        environment={"base_url": run.config.get("base_url")}, started_at=_now(), finished_at=_now(), finalized=True)
        db.add(tr)
        finals[(p["test_case_id"], profile)] = tr
        tc = db.get(TestCase, p["test_case_id"])
        tc.status = status.lower()
        tc.last_result_status = status
    db.flush()
    results = list(finals.values())
    counts = {s: sum(1 for r in results if r.status == s) for s in ("PASSED", "FAILED", "BLOCKED", "SKIPPED", "ENVIRONMENT")}
    run.total = len(planned) * len(profiles)
    run.completed = len(results)
    run.passed, run.failed, run.blocked, run.skipped = counts["PASSED"], counts["FAILED"], counts["BLOCKED"], counts["SKIPPED"]
    run.environment = counts["ENVIRONMENT"]
    ev_counts = dict(db.execute(select(EvidenceArtifact.test_result_id, func.count()).where(EvidenceArtifact.run_id == run.id)
                                .group_by(EvidenceArtifact.test_result_id)).all())
    anomalies = [r.test_key for r in results if r.status in ("FAILED", "BLOCKED", "ENVIRONMENT") and not ev_counts.get(r.id)
                 and not r.evidence_unavailable_reason]
    normalized = []
    for r in sorted(results, key=lambda x: x.test_key):
        evs = db.scalars(select(EvidenceArtifact).where(EvidenceArtifact.test_result_id == r.id)).all()
        normalized.append(ExecutionResult(
            run_id=run.run_key, test_id=r.test_key, test_version=r.test_version, status=r.status, duration_ms=r.duration_ms,
            failed_step=r.failed_step, expected=r.expected, actual=r.actual, error_type=r.error_type, severity=r.severity,
            evidence=[{"artifact_id": e.id, "kind": e.kind, "object_key": e.object_key, "step_index": e.step_index} for e in evs],
            evidence_unavailable_reason=r.evidence_unavailable_reason, confidence=r.confidence,
            timestamp=(r.finished_at or _now()).isoformat(), environment=r.environment, attempt=r.attempt).model_dump())
    obj = get_storage().put(f"projects/{run.project_id}/runs/{run.id}/normalized_results.json",
                            json.dumps({"run_id": run.run_key, "results": normalized}, default=str).encode(), "application/json")
    run.normalized_key = obj.key
    run.finished_at = run.finished_at or _now()
    if run.started_at:
        run.duration_ms = int((run.finished_at - run.started_at).total_seconds() * 1000)
    final = "cancelled" if run.cancel_requested else ("partial" if missing or run.error else "completed")
    run.config = {**run.config, "final_status": final}
    project = db.get(Project, run.project_id)
    db.commit()
    auto_analyze = run.config.get("auto_analyze", True)
    if auto_analyze and (run.failed or run.blocked):
        _chain(db, job, JobType.FAILURE_ANALYSIS, {"run_id": run.id}, run_id=run.id)
    elif run.config.get("auto_report", True):
        _chain(db, job, JobType.REPORT_GENERATION, {"run_id": run.id}, run_id=run.id)
    else:
        _finish_run(db, run)
    audit(db, action="run.results_normalized", org_id=project.org_id, project_id=project.id, entity_type="test_run",
          entity_id=run.id, details={"counts": counts, "missing": len(missing), "evidence_anomalies": anomalies})
    db.commit()
    return {"counts": counts, "missing_filled": len(missing), "evidence_anomalies": anomalies, "normalized_key": obj.key}


def _finish_run(db: Session, run: TestRun) -> None:
    run.status = run.config.get("final_status", "completed")
    run.progress_message = f"Run {run.status}"
    project = db.get(Project, run.project_id)
    db.commit()
    event = WebhookEvent.RUN_COMPLETED if run.status in ("completed", "partial", "cancelled") else WebhookEvent.RUN_FAILED
    emit(db, project.org_id, project.id, event.value, {"run_id": run.id, "run_key": run.run_key, "status": run.status,
                                                        "total": run.total, "passed": run.passed, "failed": run.failed,
                                                        "blocked": run.blocked, "skipped": run.skipped})


# ---------------------------------------------------------------------------------------------------------------------
# FAILURE_ANALYSIS
# ---------------------------------------------------------------------------------------------------------------------
def handle_analysis(db: Session, job: Job) -> dict:
    run = db.get(TestRun, job.run_id)
    project = db.get(Project, run.project_id)
    run.status = "analyzing"
    db.commit()
    only = set(job.input.get("test_result_ids") or [])
    failures = list(db.scalars(select(TestResult).where(TestResult.run_id == run.id, TestResult.is_final.is_(True),
                                                        TestResult.status.in_(["FAILED", "BLOCKED", "ENVIRONMENT"]))))
    already = set(db.scalars(select(AIAnalysis.test_result_id).where(AIAnalysis.run_id == run.id, AIAnalysis.scope == "failure")))
    todo = [f for f in failures if (not only or f.id in only) and (f.id not in already or job.input.get("force"))]
    errors: list[dict] = []
    analyzed = 0
    budget = run_budget(db, project, run)
    if todo:
        def progress(i: int, n: int, key: str) -> None:
            jobsvc.update_progress(job.id, int(90 * i / max(1, n)), f"Analyzing failure cluster {i + 1}/{n} ({key})")

        try:
            # Every failure is classified by rules; identical failures form one cluster with one conclusion.
            analyzed = len(analyze_failures(db, run, todo, org_id=project.org_id, job_id=job.id, progress=progress,
                                            budget=budget))
            db.commit()
        except Exception as exc:
            db.rollback()
            logger.exception("failure analysis failed for %s", run.run_key)
            errors.append({"scope": "failures", "error": str(exc)[:200]})
    if not only:
        try:
            analyze_run(db, run, org_id=project.org_id, job_id=job.id, budget=budget)
            db.commit()
        except Exception as exc:
            db.rollback()
            errors.append({"scope": "run", "error": str(exc)[:200]})
    # The report states the limit and, when it was reached, what was not done.
    run.config = {**(run.config or {}), "ai_budget": budget.as_dict()}
    audit(db, action="run.analyzed", org_id=project.org_id, project_id=project.id, entity_type="test_run", entity_id=run.id,
          details={"analyzed": analyzed, "errors": len(errors), "ai_budget": budget.as_dict()})
    db.commit()
    if job.input.get("chain_report", True) and run.config.get("auto_report", True):
        _chain(db, job, JobType.REPORT_GENERATION, {"run_id": run.id}, run_id=run.id)
    else:
        _finish_run(db, run)
    return {"analyzed": analyzed, "errors": errors, "ai_budget": budget.as_dict()}


# ---------------------------------------------------------------------------------------------------------------------
# REPORT_GENERATION
# ---------------------------------------------------------------------------------------------------------------------
def handle_report(db: Session, job: Job) -> dict:
    run = db.get(TestRun, job.run_id)
    project = db.get(Project, run.project_id)
    if run.status not in ("completed", "partial", "cancelled", "failed"):
        run.status = "reporting"
        db.commit()
    version = (db.scalar(select(func.max(Report.version)).where(Report.run_id == run.id)) or 0) + 1
    rep = Report(project_id=project.id, run_id=run.id, version=version, status="generating", generated_by=job.created_by)
    db.add(rep)
    db.commit()
    storage = get_storage()
    data = build_report_data(db, run)
    prefix = f"projects/{project.id}/runs/{run.id}/reports/v{version}"
    rep.json_key = storage.put(f"{prefix}/report.json", json.dumps(data, indent=1, default=str).encode(), "application/json").key
    try:
        pdf = render_pdf(data)
        rep.pdf_key = storage.put(f"{prefix}/report.pdf", pdf, "application/pdf").key
        # Client version: same results, internal details hidden (setting names, models, AI cost, internal runs).
        client_key = storage.put(f"{prefix}/report-client.pdf", render_pdf(data, audience="client"), "application/pdf").key
        rep.status = "ready"
    except Exception as exc:  # JSON report is still available
        logger.exception("PDF rendering failed")
        rep.status = "partial"
        rep.error = f"PDF rendering failed: {str(exc)[:300]}"
    rep.summary = {"overall_status": data["executive_summary"]["overall_status"], **data["result_summary"]}
    if rep.status == "ready":
        rep.summary["client_pdf_key"] = client_key
    rep.generated_at = _now()
    audit(db, action="report.generated", org_id=project.org_id, project_id=project.id, entity_type="report", entity_id=rep.id,
          details={"run": run.run_key, "version": version, "status": rep.status})
    db.commit()
    if run.status in ("reporting", "analyzing", "normalizing"):
        _finish_run(db, run)
    emit(db, project.org_id, project.id, WebhookEvent.REPORT_READY.value,
         {"run_id": run.id, "report_id": rep.id, "version": version, "status": rep.status})
    return {"report_id": rep.id, "version": version, "status": rep.status}


# ---------------------------------------------------------------------------------------------------------------------
# MANUAL TEST CONVERSION (imported "Test Case | Input | Expected Result" tables -> executable steps)
# ---------------------------------------------------------------------------------------------------------------------
def handle_conversion(db: Session, job: Job) -> dict:
    import re as _re

    from app.schemas.domain import TestCaseSpec
    from app.services.generation.generator import compact_page
    from app.services.generation.heuristic import route_template
    from app.services.llm.client import LLMUnavailable, get_llm
    from app.services.llm.prompts import MANUAL_CONVERSION
    from app.services.llm.records import run_llm
    from app.services.test_cases import update_test_case

    project = db.get(Project, job.project_id)
    q = select(TestCase).where(TestCase.project_id == project.id, TestCase.deleted_at.is_(None))
    if job.input.get("test_case_ids"):
        q = q.where(TestCase.id.in_(job.input["test_case_ids"]))
    todo = [t for t in db.scalars(q) if "needs_conversion" in (t.tags or [])]
    if not todo:
        return {"converted": 0, "note": "nothing to convert"}
    dr = db.scalars(select(DiscoveryRun).where(DiscoveryRun.project_id == project.id, DiscoveryRun.status.in_(["completed", "partial"]))
                    .order_by(DiscoveryRun.created_at.desc())).first()
    if dr is None:
        return {"converted": 0, "pending": len(todo), "note": "Waiting for discovery: conversion runs automatically after discovery."}
    if not get_llm().is_available():
        return {"converted": 0, "pending": len(todo), "note": "No AI provider configured; edit the imported steps manually."}
    target = db.get(Target, dr.target_id)
    env = db.get(Environment, target.environment_id) if target else None
    scope = scope_for(target, env)
    seen: set = set()
    pages = [p for p in dr.app_map.get("pages", []) if not (route_template(p["route"]) in seen or seen.add(route_template(p["route"])))]
    converted, failed = [], []
    for i in range(0, len(todo), 5):
        chunk = todo[i:i + 5]
        words = set(_re.findall(r"[a-z]{4,}", " ".join(f"{t.title} {t.test_condition} {t.expected_result}" for t in chunk).lower()))
        ranked = sorted(pages, key=lambda p: -len(words & set(_re.findall(r"[a-z]{4,}", (p["route"] + " " + p.get("title", "") + " " +
                        " ".join(p.get("page_kinds", []))).lower()))))
        context = {"manual_tests": [{"ref": t.test_key, "title": t.title, "test_condition": t.test_condition,
                                     "input": (t.test_data or {}).get("input", ""), "expected_result": t.expected_result,
                                     "notes": t.preconditions} for t in chunk],
                   "application": {"start_url": dr.app_map.get("target", {}).get("start_url")},
                   "pages": [compact_page(p) for p in cap(ranked, 3)]}
        jobsvc.update_progress(job.id, int(90 * i / len(todo)), f"Converting imported test cases {i + 1}-{i + len(chunk)} of {len(todo)}")
        try:
            resp, gen = run_llm(db, template=MANUAL_CONVERSION, context=context, org_id=project.org_id, project_id=project.id,
                                job_id=job.id, max_tokens=6000 if settings.llm_compact_context else settings.llm_max_output_tokens)
        except LLMUnavailable as exc:
            failed += [{"test_id": t.test_key, "error": str(exc)[:200]} for t in chunk]
            continue
        by_ref = {t.test_key: t for t in chunk}
        for item in resp.data.get("test_cases", []) if isinstance(resp.data.get("test_cases"), list) else []:
            tc = by_ref.pop(str(item.get("ref", "")), None)
            if tc is None:
                continue
            try:
                spec = TestCaseSpec.model_validate({**item, "title": tc.title, "test_condition": tc.test_condition or item.get("test_condition", ""),
                                                    "expected_result": tc.expected_result or item.get("expected_result", "")}).model_dump()
            except Exception as exc:
                failed.append({"test_id": tc.test_key, "error": f"AI output invalid: {str(exc)[:160]}"})
                continue
            spec, rep = validate_test(spec, dr.app_map, scope, env.base_url if env else "",
                                      has_credentials=bool(env and env.credential_id))
            spec["test_data"] = {**(tc.test_data or {}), **(spec.get("test_data") or {})}
            update_test_case(db, tc, {k: spec[k] for k in ("steps", "test_data", "target_url", "category", "preconditions", "priority")
                                      if spec.get(k) not in (None, "", [])},
                             user_id=None, reason=f"Converted to executable steps by AI ({gen.model})", report=rep)
            tc.tags = [x for x in tc.tags if x != "needs_conversion"] + ["ai_converted"]
            tc.generation_id = gen.id
            converted.append(tc.test_key)
        failed += [{"test_id": k, "error": "AI did not return this test case"} for k in by_ref]
        db.commit()
    audit(db, action="tests.converted", org_id=project.org_id, project_id=project.id, entity_type="job", entity_id=job.id,
          details={"converted": len(converted), "failed": len(failed)})
    db.commit()
    return {"converted": converted, "failed": failed}


HANDLERS = {
    JobType.REQUIREMENT_PROCESSING.value: handle_conversion,
    JobType.DISCOVERY.value: handle_discovery,
    JobType.TEST_GENERATION.value: handle_generation,
    JobType.TEST_VALIDATION.value: handle_validation,
    JobType.TEST_EXECUTION.value: handle_execution,
    JobType.RESULT_NORMALIZATION.value: handle_normalization,
    JobType.FAILURE_ANALYSIS.value: handle_analysis,
    JobType.REPORT_GENERATION.value: handle_report,
}


def on_final_failure(db: Session, job: Job, error: str) -> None:
    """Keep the pipeline moving after a permanent failure so completed work is still reported."""
    jt = job.job_type
    if jt == JobType.DISCOVERY.value and job.discovery_run_id:
        dr = db.get(DiscoveryRun, job.discovery_run_id)
        if dr and dr.status not in ("completed", "partial"):
            dr.status, dr.finished_at = "failed", _now()
            dr.errors = list(dr.errors or []) + [{"stage": "job", "error": error[:500]}]
    elif jt == JobType.TEST_EXECUTION.value and job.run_id:
        run = db.get(TestRun, job.run_id)
        run.error = error[:2000]
        db.commit()
        _chain(db, job, JobType.RESULT_NORMALIZATION, {"run_id": run.id}, run_id=run.id)
    elif jt == JobType.RESULT_NORMALIZATION.value and job.run_id:
        run = db.get(TestRun, job.run_id)
        run.status, run.error = "failed", error[:2000]
        _finish_run(db, run)
    elif jt == JobType.FAILURE_ANALYSIS.value and job.run_id:
        run = db.get(TestRun, job.run_id)
        if run.config.get("auto_report", True):
            db.commit()
            _chain(db, job, JobType.REPORT_GENERATION, {"run_id": run.id}, run_id=run.id)
        else:
            _finish_run(db, run)
    elif jt == JobType.REPORT_GENERATION.value and job.run_id:
        run = db.get(TestRun, job.run_id)
        run.error = (run.error + "\n" if run.error else "") + f"Report generation failed: {error[:500]}"
        if run.status in ("reporting",):
            _finish_run(db, run)
    db.commit()
