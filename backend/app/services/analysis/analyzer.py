"""LLM-based failure analysis (spec §10) with a deterministic fallback.

Inputs are the structured, redacted result records and evidence metadata — never raw
unrestricted system data. Outputs go to `ai_analyses` / `recommendations`, which are
separate from `test_results`; raw execution facts are never modified.
"""
from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.redaction import redact_obj
from app.models import (
    AIAnalysis,
    DiscoveryRun,
    EvidenceArtifact,
    Recommendation,
    StepResult,
    TestCase,
    TestResult,
    TestRun,
)
from app.models.enums import FailureClassification as FC
from app.schemas.domain import FailureAnalysisOutput, RecommendationOut, RunAnalysisOutput
from app.services.analysis.rules import (
    BUCKET_DEFECT,
    BUCKET_ENV,
    BUCKET_REVIEW,
    BUCKET_TEST,
    HOSTED_PLATFORMS,
    FailureFacts,
    Verdict,
    classify,
    independent_evidence,
)
from app.services.llm.client import LLMUnavailable, cap, get_llm
from app.services.llm.prompts import FAILURE_ANALYSIS, RUN_ANALYSIS
from app.services.llm.budget import BudgetExceeded
from app.services.llm.records import heuristic_record, run_llm
from app.services.storage import get_storage

logger = logging.getLogger(__name__)
HEURISTIC_ANALYSIS_VERSION = "ha-1.0"
RULES_VERSION = "ra-2.0"

_FIXED_CLAIM = re.compile(r"\b(has been|was|is now|is|been)\s+(fixed|resolved|repaired)\b", re.I)


def no_fix_claims(text: str) -> str:
    """Guardrail: the analysis may never claim a bug is fixed."""
    return _FIXED_CLAIM.sub(lambda m: "passed in a subsequent run (not proof of a fix)", text or "")


def _sanitize(out: FailureAnalysisOutput) -> FailureAnalysisOutput:
    out.summary = no_fix_claims(out.summary)
    out.root_cause_hypothesis = no_fix_claims(out.root_cause_hypothesis)
    out.developer_remediation = [no_fix_claims(x) for x in out.developer_remediation]
    out.qa_remediation = [no_fix_claims(x) for x in out.qa_remediation]
    if out.confidence < 0.5:
        out.is_uncertain = True
    return out


PLATFORM_NOTES = {
    "shopify": ("Hosted Shopify store. The merchant cannot change server code, routing or authentication middleware. "
                "Storefront pages (home, collections, products, cart, blogs, policy pages) are public by design; customer "
                "accounts and login are served by Shopify and protected by hCaptcha. The merchant controls the theme "
                "(Liquid templates and JS/CSS assets under /cdn/shop/t/<id>/assets/), installed apps and store settings. "
                "Analytics beacons (/.well-known/shopify/monorail, /api/collect) and third-party scripts are recorded as "
                "observations and never cause a failure."),
}


def failure_context(result: TestResult, test: TestCase, steps: list[StepResult], evidence: list[EvidenceArtifact],
                    history: list[dict]) -> dict[str, Any]:
    return {
        "test": {"test_id": result.test_key, "version": result.test_version, "title": test.title, "category": test.category,
                 "priority": test.priority, "expected_result": result.expected, "confidence_of_test_design": test.confidence,
                 "inferred_items": cap(test.inferred_items, 6), "requires_auth": test.requires_auth,
                 "origin": test.origin, "approval": test.approval_mode or ("approved" if test.approved_at else "")},
        "result": {"status": result.status, "failed_step": result.failed_step, "actual": cap(result.actual, 1500),
                   "error_type_rule_based": result.error_type, "error_message": cap(result.error_message, 1500),
                   "final_url": result.url, "duration_ms": result.duration_ms, "attempt": result.attempt,
                   "checks": {"total": result.checks_total, "passed": result.checks_passed, "failed": result.checks_failed,
                              "failed_checks": cap(result.check_failures, 8)}},
        "steps": cap([{"n": s.step_index, "action": s.action, "description": cap(s.description, 200), "status": s.status,
                       "error": cap(s.error, 300), "url": cap(s.url, 200)} for s in steps], 30),
        "first_party_console_errors": cap([cap(c.get("text", ""), 300) for c in result.console_errors], 10),
        "first_party_network_failures": cap([f"{n.get('method')} {cap(n.get('url', ''), 150)} -> {n.get('status') or n.get('error', '')}"
                                             for n in result.network_failures], 12),
        "background_noise_not_counted": len(result.observations or []),
        "blocked_by_scope": cap([cap(b.get("url", ""), 150) for b in result.blocked_requests], 5),
        "evidence": [{"id": e.id, "kind": e.kind, "step": e.step_index, "bytes": e.size_bytes} for e in evidence],
        "evidence_unavailable_reason": result.evidence_unavailable_reason,
        "page_text_at_failure": cap(_page_text(evidence), 2500),
        "history_for_this_test": cap(history, 5),
    }


def _page_text(evidence: list[EvidenceArtifact]) -> str:
    snap = next((e for e in evidence if e.kind == "dom_snapshot"), None)
    if not snap:
        return ""
    try:
        import json

        return json.loads(get_storage().get(snap.object_key)).get("visible_text", "")
    except Exception:
        return ""


def facts_for(result: TestResult, test: TestCase, steps: list[StepResult], snapshot: dict | None = None) -> FailureFacts:
    """Collect the observed facts the rule engine classifies from (no AI, no logs-first guessing)."""
    failed = next((s for s in steps if s.step_index == result.failed_step_index), None) or \
        next((s for s in steps if s.status == "failed"), None)
    spec_steps = (snapshot or {}).get("steps") or test.steps or []
    spec_step = spec_steps[failed.step_index - 1] if failed and 0 < failed.step_index <= len(spec_steps) else {}
    action = failed.action if failed else ""
    msg = result.error_message or ""
    if not action:  # older results without step rows: infer the check from its message
        action = "assert_http_ok" if msg.startswith("HTTP error observed") else \
            "assert_no_console_errors" if "console error" in msg or "script error" in msg else ""
    locator = (failed.locator_used or {}).get("used", "") if failed else ""
    if not locator and spec_step.get("locator"):
        loc = spec_step["locator"]
        locator = f"{loc.get('strategy')}={loc.get('value')!r}"
    details = (failed.details or {}) if failed else {}
    return FailureFacts(
        test_key=result.test_key, status=result.status, error_type=result.error_type, error_message=msg,
        actual=result.actual or "", expected=result.expected or "", failed_action=action, failed_step=result.failed_step or "",
        failed_step_index=failed.step_index if failed else result.failed_step_index, failed_step_details=details,
        failed_step_soft=bool(spec_step.get("soft")), failed_locator=locator, check_failures=result.check_failures or [],
        category=test.category, test_condition=test.test_condition or "", title=test.title, tags=list(test.tags or []),
        review_reasons=[i.removeprefix("Needs review: ") for i in (test.validation_issues or []) if i.startswith("Needs review: ")],
        inferred_items=list(test.inferred_items or []), route=test.target_url or "", final_url=result.url or "",
        platform=(result.environment or {}).get("platform", ""), network_failures=result.network_failures or [],
        console_errors=result.console_errors or [], audit=details if details.get("type") else {},
    )


def heuristic_failure_analysis(result: TestResult, test: TestCase) -> FailureAnalysisOutput:
    """Rule-engine conclusion in the analysis output shape (kept for callers that need one result)."""
    v = classify(facts_for(result, test, []))
    return FailureAnalysisOutput(
        summary=f"{test.title}: {v.reason}"[:1000], expected_vs_actual=f"Expected: {result.expected[:300]} | Actual: {result.actual[:300]}",
        classification=v.classification, root_cause_hypothesis=v.reason, evidence_refs=v.evidence,
        developer_remediation=v.developer_actions, qa_remediation=v.test_actions, confidence=v.confidence,
        is_uncertain=v.bucket == BUCKET_REVIEW, uncertainty_reason="Needs a person to decide" if v.bucket == BUCKET_REVIEW else "")


def _test_history(db: Session, project_id: str, test_case_id: str, run_id: str) -> list[dict]:
    rows = db.execute(
        select(TestResult.status, TestRun.run_key, TestResult.error_type)
        .join(TestRun, TestRun.id == TestResult.run_id)
        .where(TestRun.project_id == project_id, TestResult.test_case_id == test_case_id,
               TestResult.is_final.is_(True), TestResult.run_id != run_id)
        .order_by(TestRun.created_at.desc()).limit(5)
    ).all()
    return [{"run": r.run_key, "status": r.status, "error_type": r.error_type} for r in rows]


def _observed_page(app_map: dict, url: str) -> dict:
    from urllib.parse import urlparse

    path = (urlparse(url or "").path or "/").rstrip("/") or "/"
    for p in app_map.get("pages", []):
        if ((urlparse(p.get("route", "")).path or "/").rstrip("/") or "/") == path:
            return {"route": p.get("route"), "loaded_without_login": not p.get("requires_auth"),
                    "status_code": p.get("status_code"), "title": p.get("title"),
                    "headings": cap([h.get("text") for h in p.get("headings", [])], 8),
                    "visible_text_excerpt": cap(p.get("visible_text", ""), 800)}
    return {"route": path, "note": "page not observed during discovery"}


def _ref_supported(ref: str, context_text: str) -> bool:
    """An evidence reference counts only if what it names is actually in the analysed context."""
    body = re.sub(r"^\w+:", "", ref or "").strip().lower()
    tokens = [t for t in re.findall(r"[a-z0-9_./-]{3,}", body) if t not in ("the", "and", "with", "from")]
    if not tokens:
        return False
    found = sum(1 for t in tokens if t in context_text)
    return found / len(tokens) >= 0.7


_HOSTED_IMPOSSIBLE = re.compile(r"middleware|server[- ]side logs?|server logs?|unit tests?|route guard|backend|database|"
                                r"auth(entication)? (layer|check) on the (route|server)", re.I)


def failure_cache_basis(ctx: dict) -> dict:
    """What a failure analysis depends on, without what differs on every run of the same failure (timings, attempt
    numbers, evidence ids, history, the screenshot): a repeat of the same failure is answered from the cache."""
    basis = json.loads(json.dumps(ctx, default=str))
    for k in ("duration_ms", "attempt"):
        basis.get("result", {}).pop(k, None)
    basis["evidence"] = sorted({e.get("kind", "") for e in basis.get("evidence", [])})
    basis.pop("history_for_this_test", None)
    basis.pop("background_noise_not_counted", None)
    return basis


def _ai_review(db: Session, run: TestRun, rep: TestResult, test: TestCase, verdict: Verdict, members: list[TestResult],
               app_map: dict, *, org_id: str, job_id: str | None,
               budget=None) -> tuple[FailureAnalysisOutput | None, Any, str]:
    """Ask the model to explain one cluster. Returns (validated output or None, generation, status)."""
    llm = get_llm()
    if budget is not None and budget.disabled:
        return None, None, "skipped: AI was turned off for this run"
    if not llm.is_available():
        return None, None, "not configured"
    steps = list(db.scalars(select(StepResult).where(StepResult.test_result_id == rep.id).order_by(StepResult.step_index)))
    evidence = list(db.scalars(select(EvidenceArtifact).where(EvidenceArtifact.test_result_id == rep.id)))
    ctx = failure_context(rep, test, steps, evidence, _test_history(db, run.project_id, rep.test_case_id, run.id))
    platform = (rep.environment or {}).get("platform", "")
    ctx["platform"] = {"name": platform or "unknown", "notes": PLATFORM_NOTES.get(platform, "")}
    ctx["observed_during_discovery"] = _observed_page(app_map, rep.url or test.target_url)
    ctx["cluster"] = {"size": len(members), "members": cap([{"test_id": m.test_key, "page": m.url} for m in members], 20),
                      "rule_verdict": verdict.as_dict()}
    image = None
    if llm.supports_vision:
        shot = next((e for e in evidence if e.kind == "screenshot" and e.meta.get("on_failure")), None)
        if shot and shot.size_bytes < 3_500_000:
            try:
                image = get_storage().get(shot.object_key)
            except Exception:
                image = None
    try:
        resp, gen = run_llm(db, template=FAILURE_ANALYSIS, context=ctx, org_id=org_id, project_id=run.project_id,
                            job_id=job_id, run_id=run.id, image_png=image, budget=budget,
                            cache_basis=failure_cache_basis(ctx),
                            max_tokens=1500 if settings.llm_compact_context else 4000)
    except BudgetExceeded as exc:
        return None, None, f"skipped: {str(exc)[:240]}"
    except LLMUnavailable as exc:
        return None, None, f"failed: {str(exc)[:200]}"
    try:
        out = _sanitize(FailureAnalysisOutput.model_validate(resp.data))
    except ValidationError as exc:
        gen.schema_valid = False
        gen.error = str(exc)[:1000]
        return None, gen, "failed: output did not match the schema"
    context_text = json.dumps(ctx, default=str).lower()
    if out.classification == FC.APPLICATION_DEFECT.value and not any(_ref_supported(r, context_text) for r in out.evidence_refs):
        out.classification = FC.INCONCLUSIVE.value
        out.is_uncertain = True
        out.uncertainty_reason = "The AI called this a defect without citing evidence present in this run"
    if platform in HOSTED_PLATFORMS:
        out.developer_remediation = [r for r in out.developer_remediation if not _HOSTED_IMPOSSIBLE.search(r)]
    return out, gen, "used"


_BUCKET_OF = {FC.APPLICATION_DEFECT.value: BUCKET_DEFECT, FC.TEST_DEFECT.value: BUCKET_TEST,
              FC.LOCATOR_ISSUE.value: BUCKET_TEST, FC.ENVIRONMENT_ISSUE.value: BUCKET_ENV,
              FC.AUTHENTICATION_ISSUE.value: BUCKET_REVIEW, FC.INCONCLUSIVE.value: BUCKET_REVIEW}


def analyze_failures(db: Session, run: TestRun, results: list[TestResult], *, org_id: str, job_id: str | None,
                     ai_budget: int | None = None, progress=None, budget=None) -> list[AIAnalysis]:
    """Classify every failure by rules, cluster identical ones and conclude once per cluster (audit items 14, 15).

    The rule verdict is final when its evidence is decisive. Otherwise the AI may explain or reclassify the cluster,
    but a defect claim needs evidence that exists in the run. Recommendations: developer actions only for confirmed
    application defects; test fixes in their own list."""
    from app.models import TestCaseVersion

    limit = settings.max_ai_failure_analyses if ai_budget is None else ai_budget
    tests = {t.id: t for t in db.scalars(select(TestCase).where(TestCase.id.in_([r.test_case_id for r in results] or [""])))}
    versions = {v.id: v for v in db.scalars(select(TestCaseVersion).where(
        TestCaseVersion.id.in_([r.test_case_version_id for r in results] or [""])))}
    steps_by: dict[str, list[StepResult]] = defaultdict(list)
    for st in db.scalars(select(StepResult).where(StepResult.test_result_id.in_([r.id for r in results] or [""]))
                         .order_by(StepResult.step_index)):
        steps_by[st.test_result_id].append(st)
    dr = db.scalars(select(DiscoveryRun).where(DiscoveryRun.project_id == run.project_id,
                                               DiscoveryRun.status.in_(["completed", "partial"]))
                    .order_by(DiscoveryRun.created_at.desc()).limit(1)).first()
    app_map = dr.app_map if dr else {"pages": []}

    verdicts: dict[str, Verdict] = {}
    facts: dict[str, Any] = {}
    clusters: dict[str, list[TestResult]] = defaultdict(list)
    for r in results:
        snap = versions[r.test_case_version_id].snapshot if r.test_case_version_id in versions else None
        facts[r.id] = facts_for(r, tests[r.test_case_id], steps_by.get(r.id, []), snap)
        v = classify(facts[r.id])
        verdicts[r.id] = v
        clusters[v.cluster_key].append(r)

    analyses: list[AIAnalysis] = []
    ai_used = 0
    for n, (key, members) in enumerate(clusters.items()):
        if progress:
            progress(n, len(clusters), members[0].test_key)
        rep = members[0]
        verdict = verdicts[rep.id]
        test = tests[rep.test_case_id]
        ai, gen, ai_status = None, None, "not needed: the evidence is decisive"
        if not verdict.decisive:
            if limit and ai_used >= limit:
                ai_status = "skipped: AI analysis limit for this run reached"
            else:
                # Past the spend limit only free answers (prompt cache hits) are still used; the rest say why they stopped.
                ai, gen, ai_status = _ai_review(db, run, rep, test, verdict, members, app_map, org_id=org_id, job_id=job_id,
                                                budget=budget)
                ai_used += int(gen is not None)
        final_cls = ai.classification if ai is not None else verdict.classification
        bucket = verdict.bucket if ai is None else _BUCKET_OF.get(final_cls, BUCKET_REVIEW)
        provisional = ""
        if ai is None and not verdict.decisive and (ai_status.startswith("failed") or ai_status.startswith("skipped")):
            # No silent fallback: an undecided cluster whose AI review failed (or was skipped by the configured limit)
            # stays open for a person instead of taking the rule engine's provisional verdict.
            provisional = (f"AI analysis {ai_status}. The rule engine's provisional verdict was "
                           f"'{verdict.classification.replace('_', ' ')}'; a person needs to decide.")
            final_cls, bucket = FC.INCONCLUSIVE.value, BUCKET_REVIEW
        confirmed = bucket == BUCKET_DEFECT
        dev_actions = (ai.developer_remediation if ai is not None and ai.developer_remediation else verdict.developer_actions) \
            if confirmed else []
        test_actions = verdict.test_actions if not confirmed else []
        if ai is not None and not confirmed:
            test_actions = test_actions + [a for a in ai.qa_remediation if a not in test_actions]
        reason = ai.root_cause_hypothesis if ai is not None and ai.root_cause_hypothesis else verdict.reason
        if provisional:
            reason = f"{provisional} {reason}"
        source = (gen.provider, gen.model, gen.prompt_version) if ai is not None and gen is not None else \
            ("rules", "rule-engine", RULES_VERSION)
        confirmed_keys, review_keys = [], []
        for m in members:
            mv = verdicts[m.id]
            m_cls, m_bucket, m_reason, m_dev, m_test, m_unsure = final_cls, bucket, reason, dev_actions, test_actions, ""
            if confirmed and tests[m.test_case_id].origin in ("ai_generated", "ai_explored") and not independent_evidence(facts[m.id]):
                # An AI-written test that only failed its own expectation is not proof of a defect, whoever says so
                # (decided per test: a cluster can mix tests with and without independent evidence).
                m_unsure = (ai_gate := "Written by AI and failed only its own expectation; no first-party HTTP error, "
                            "uncaught first-party script error or audit finding confirms a defect. A person needs to "
                            "decide whether the site or the test is wrong.")
                m_cls, m_bucket, m_reason, m_dev = FC.INCONCLUSIVE.value, BUCKET_REVIEW, f"{ai_gate} {reason}", []
                m_test = (ai.qa_remediation if ai is not None else []) or \
                    ["Check the AI-written expectation against the live page; correct the test if it guessed wrong."]
            (confirmed_keys if m_bucket == BUCKET_DEFECT else review_keys).append(m.test_key)
            details = {"bucket": m_bucket, "evidence": mv.evidence, "rule_verdict": mv.as_dict(), "ai_status": ai_status,
                       "ai_classification": ai.classification if ai is not None else None,
                       "cluster_size": len(members), "cluster_representative": rep.test_key,
                       "security_finding": mv.security_finding and m_bucket == BUCKET_DEFECT,
                       "developer_actions": m_dev, "test_actions": [a.replace(rep.test_key, m.test_key) for a in m_test],
                       "uncertainty_reason": m_unsure or (ai.uncertainty_reason if ai is not None else
                                                          (provisional or ("Needs a person to decide"
                                                                           if m_bucket == BUCKET_REVIEW else "")))}
            a = AIAnalysis(
                run_id=run.id, test_result_id=m.id, scope="failure", test_key=m.test_key, classification=m_cls,
                summary=no_fix_claims(f"{tests[m.test_case_id].title}: {m_reason}")[:2000],
                expected_vs_actual=f"Expected: {m.expected[:300]} | Actual: {m.actual[:300]}",
                root_cause_hypothesis=no_fix_claims(m_reason), evidence_refs=(ai.evidence_refs if ai is not None else mv.evidence)[:20],
                confidence=ai.confidence if ai is not None else mv.confidence,
                is_uncertain=m_bucket == BUCKET_REVIEW or (ai is not None and ai.is_uncertain), cluster_key=key,
                details=redact_obj(details), provider=source[0][:40], model=source[1][:120], prompt_version=source[2],
                generation_id=gen.id if gen is not None else None)
            db.add(a)
            analyses.append(a)
        db.flush()
        prio = _prio_for(max((m.severity for m in members), key=lambda s: _SEV_RANK.get(s, 0), default=""))
        if confirmed and review_keys:  # AI-written tests held back from 'confirmed' by the gate above
            test_actions = ["Check the AI-written expectation against the live page; correct the test if it guessed wrong."]
            if not confirmed_keys:
                dev_actions = []
        for item in dev_actions[:5]:
            db.add(Recommendation(run_id=run.id, analysis_id=analyses[-1].id, audience="developer", title=no_fix_claims(item)[:500],
                                  detail=f"Confirmed by: {'; '.join(verdict.evidence[:2])}"[:2000], priority=prio,
                                  related_test_keys=confirmed_keys, ai_inferred=ai is not None and bool(ai.developer_remediation)))
        for item in test_actions[:3]:
            keys = review_keys if confirmed else [m.test_key for m in members]
            db.add(Recommendation(run_id=run.id, analysis_id=analyses[-1].id, audience="test", title=item[:500],
                                  detail=f"Applies to {len(keys)} test case(s)" if len(keys) > 1 else "",
                                  priority="medium" if bucket != BUCKET_REVIEW else "high", related_test_keys=keys,
                                  ai_inferred=False))
    return analyses


def analyze_failure(db: Session, run: TestRun, result: TestResult, *, org_id: str, job_id: str | None,
                    use_llm: bool = True) -> AIAnalysis:
    """One result (e.g. a manual re-analysis)."""
    return analyze_failures(db, run, [result], org_id=org_id, job_id=job_id, ai_budget=None if use_llm else -1)[0]


_SEV_RANK = {"Critical": 4, "High": 3, "Medium": 2, "Low": 1}


def _prio_for(severity: str) -> str:
    return {"Critical": "critical", "High": "high", "Medium": "medium", "Low": "low"}.get(severity, "medium")


def missing_coverage(db: Session, run: TestRun) -> list[str]:
    """Deterministic coverage gaps: observed pages/forms with no executed test (see analysis/coverage.py)."""
    from app.services.analysis.coverage import coverage_gaps

    dr = db.scalars(select(DiscoveryRun).where(DiscoveryRun.project_id == run.project_id,
                                               DiscoveryRun.status.in_(["completed", "partial"]))
                    .order_by(DiscoveryRun.created_at.desc()).limit(1)).first()
    if not dr:
        return []
    finals = list(db.scalars(select(TestResult).where(TestResult.run_id == run.id, TestResult.is_final.is_(True))))
    tests = list(db.scalars(select(TestCase).where(TestCase.id.in_({r.test_case_id for r in finals} or {""}))))
    skipped = {r.test_case_id for r in finals if r.status == "SKIPPED"}
    return coverage_gaps(dr.app_map, tests, skipped)


_PRIO_SEV = {"P0": "Critical", "P1": "High", "P2": "Medium", "P3": "Low"}


def _confirmed_causes(failures: list[TestResult], per_failure: dict) -> list[dict]:
    """Confirmed defect clusters with their severity, so the AI summary's tone can match them."""
    out: dict[str, dict] = {}
    for r in failures:
        a = per_failure.get(r.id)
        if not a or (a.details or {}).get("bucket") != "application_defect":
            continue
        c = out.setdefault(a.cluster_key or r.id, {"cause": a.root_cause_hypothesis[:200], "tests": [], "severity": "Low"})
        c["tests"].append(r.test_key)
        sev = r.severity or "Low"
        if ["Low", "Medium", "High", "Critical"].index(sev if sev in _PRIO_SEV.values() else "Low") > \
                ["Low", "Medium", "High", "Critical"].index(c["severity"]):
            c["severity"] = sev
    return list(out.values())[:30]


def analyze_run(db: Session, run: TestRun, *, org_id: str, job_id: str | None, budget=None) -> AIAnalysis:
    finals = list(db.scalars(select(TestResult).where(TestResult.run_id == run.id, TestResult.is_final.is_(True))))
    failures = [r for r in finals if r.status in ("FAILED", "BLOCKED", "ENVIRONMENT")]
    per_failure = {a.test_result_id: a for a in db.scalars(select(AIAnalysis).where(AIAnalysis.run_id == run.id,
                                                                                    AIAnalysis.scope == "failure"))}
    # Clusters come from the rule engine's cluster keys: one cause, one conclusion.
    groups: dict[str, list[TestResult]] = defaultdict(list)
    for r in failures:
        a = per_failure.get(r.id)
        groups[a.cluster_key if a and a.cluster_key else r.failure_signature or r.id].append(r)
    det_clusters = []
    for key, rs in groups.items():
        a = per_failure.get(rs[0].id)
        det_clusters.append({"signature": key, "test_ids": [r.test_key for r in rs], "error_type": rs[0].error_type,
                             "bucket": (a.details or {}).get("bucket", "") if a else "",
                             "classification": a.classification if a else "", "conclusion": a.root_cause_hypothesis[:300] if a else "",
                             "example_error": rs[0].error_message[:200]})
    by_bucket: dict[str, int] = defaultdict(int)
    for r in failures:
        a = per_failure.get(r.id)
        by_bucket[(a.details or {}).get("bucket", "unanalysed") if a else "unanalysed"] += 1
    gaps = missing_coverage(db, run)
    llm = get_llm()
    out: RunAnalysisOutput | None = None
    gen = None
    ai_status = "not configured"
    provider, model, version = "rules", "rule-engine", RULES_VERSION
    if budget is not None and budget.disabled:
        ai_status = "AI was turned off for this run"
    elif llm.is_available() and failures:
        ctx = {
            "run": {"id": run.run_key, "total": run.total, "passed": run.passed, "failed": run.failed,
                    "blocked": run.blocked, "skipped": run.skipped, "environment": run.environment},
            "outcomes_by_category": dict(by_bucket),
            "confirmed_causes": _confirmed_causes(failures, per_failure),
            "clusters": cap(det_clusters, 40),
            "deterministic_coverage_gaps": cap(gaps, 20),
        }
        try:
            resp, gen = run_llm(db, template=RUN_ANALYSIS, context=ctx, org_id=org_id, project_id=run.project_id,
                                job_id=job_id, run_id=run.id, budget=budget,
                                cache_basis={k: v for k, v in ctx.items() if k != "run"} | {"run": {
                                    k: v for k, v in ctx["run"].items() if k != "id"}},
                                max_tokens=2500 if settings.llm_compact_context else 8000)
            try:
                out = RunAnalysisOutput.model_validate(resp.data)
                provider, model, version = gen.provider, gen.model, gen.prompt_version
                ai_status = "used"
            except ValidationError as exc:
                gen.schema_valid = False
                gen.error = str(exc)[:1000]
                ai_status = "failed: output did not match the schema"
        except BudgetExceeded as exc:
            ai_status = f"skipped: {str(exc)[:240]}"
        except LLMUnavailable as exc:
            logger.warning("run analysis LLM unavailable: %s", exc)
            ai_status = f"failed: {str(exc)[:200]}"
    labels = {"application_defect": "confirmed application defect(s)", "test_issue": "test issue(s)",
              "environment": "environment/noise outcome(s)", "blocked": "blocked test(s)", "needs_review": "needing review"}
    assessment = (f"{run.passed}/{run.total} tests passed. Of the rest: " +
                  ", ".join(f"{n} {labels.get(k, k)}" for k, n in sorted(by_bucket.items())) + ".") if run.total else \
        "No tests were executed."
    if out is None:
        out = RunAnalysisOutput(overall_assessment=assessment, clusters=[], missing_coverage=gaps, recommendations=[],
                                confidence=0.8, uncertain_conclusions=[])
        if gaps:
            out.recommendations = [RecommendationOut(audience="qa", title="Close coverage gaps", detail="; ".join(gaps[:5]),
                                                     priority="medium", related_test_ids=[])]
        gen = gen or heuristic_record(db, purpose="run_analysis", version=RULES_VERSION, org_id=org_id,
                                      project_id=run.project_id, job_id=job_id, context_summary={"run": run.id})
    out.overall_assessment = no_fix_claims(out.overall_assessment)
    analysis = AIAnalysis(
        run_id=run.id, test_result_id=None, scope="run", classification="", summary=out.overall_assessment,
        root_cause_hypothesis="", evidence_refs=[], confidence=out.confidence,
        is_uncertain=bool(out.uncertain_conclusions) or out.confidence < 0.6,
        details={"clusters": [c.model_dump() for c in out.clusters], "deterministic_clusters": det_clusters,
                 "outcomes_by_category": dict(by_bucket), "rule_assessment": assessment, "ai_status": ai_status,
                 "missing_coverage": out.missing_coverage or gaps, "uncertain_conclusions": out.uncertain_conclusions},
        provider=provider, model=model, prompt_version=version, generation_id=gen.id if gen else None,
    )
    db.add(analysis)
    db.flush()
    # Site fixes come only from confirmed-defect clusters (analyze_failures); the run summary may add QA/coverage work.
    for rec in out.recommendations[:20]:
        if rec.audience != "qa":
            continue
        db.add(Recommendation(run_id=run.id, analysis_id=analysis.id, audience=rec.audience, title=no_fix_claims(rec.title)[:500],
                              detail=no_fix_claims(rec.detail), priority=rec.priority, related_test_keys=rec.related_test_ids))
    return analysis
