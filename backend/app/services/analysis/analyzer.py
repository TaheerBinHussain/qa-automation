"""LLM-based failure analysis (spec §10) with a deterministic fallback.

Inputs are the structured, redacted result records and evidence metadata — never raw
unrestricted system data. Outputs go to `ai_analyses` / `recommendations`, which are
separate from `test_results`; raw execution facts are never modified.
"""
from __future__ import annotations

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
from app.schemas.domain import FailureAnalysisOutput, RunAnalysisOutput
from app.services.llm.client import LLMUnavailable, cap, get_llm
from app.services.llm.prompts import FAILURE_ANALYSIS, RUN_ANALYSIS
from app.services.llm.records import heuristic_record, run_llm
from app.services.storage import get_storage

logger = logging.getLogger(__name__)
HEURISTIC_ANALYSIS_VERSION = "ha-1.0"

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


def failure_context(result: TestResult, test: TestCase, steps: list[StepResult], evidence: list[EvidenceArtifact],
                    history: list[dict]) -> dict[str, Any]:
    return {
        "test": {"test_id": result.test_key, "version": result.test_version, "title": test.title, "category": test.category,
                 "priority": test.priority, "expected_result": result.expected, "confidence_of_test_design": test.confidence,
                 "inferred_items": cap(test.inferred_items, 6), "requires_auth": test.requires_auth,
                 "origin": test.origin, "human_approved": bool(test.approved_at)},
        "result": {"status": result.status, "failed_step": result.failed_step, "actual": cap(result.actual, 1500),
                   "error_type_rule_based": result.error_type, "error_message": cap(result.error_message, 1500),
                   "final_url": result.url, "duration_ms": result.duration_ms, "attempt": result.attempt,
                   "checks": {"total": result.checks_total, "passed": result.checks_passed, "failed": result.checks_failed,
                              "failed_checks": cap(result.check_failures, 8)}},
        "steps": cap([{"n": s.step_index, "action": s.action, "description": cap(s.description, 200), "status": s.status,
                       "error": cap(s.error, 300), "url": cap(s.url, 200)} for s in steps], 30),
        "console_errors": cap([cap(c.get("text", ""), 300) for c in result.console_errors], 10),
        "network_failures": cap([f"{n.get('method')} {cap(n.get('url', ''), 150)} -> {n.get('status') or n.get('error', '')}"
                                 for n in result.network_failures], 12),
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


def heuristic_failure_analysis(result: TestResult, test: TestCase) -> FailureAnalysisOutput:
    et = result.error_type
    server = [n for n in result.network_failures if (n.get("status") or 0) >= 500]
    page_errors = [c for c in result.console_errors if c.get("type") == "pageerror"]
    refs = [f"network:{n.get('method')} {re.sub(r'^https?://[^/]+', '', n.get('url', ''))} {n.get('status')}" for n in server[:3]]
    client_err = [n for n in result.network_failures if 400 <= (n.get("status") or 0) < 500 and n.get("status") not in (401, 403)]
    console_errs = [c for c in result.console_errors if c.get("type") in ("error", "pageerror")]
    refs += [f"console:{c.get('text', '')[:80]}" for c in page_errors[:2]]
    refs += [f"network:{n.get('method')} {re.sub(r'^https?://[^/]+', '', n.get('url', ''))} {n.get('status')}" for n in client_err[:3]]
    if et == "Application":
        cls, conf = FC.APPLICATION_DEFECT, 0.7 if (server or page_errors or client_err) else 0.55
        if server:
            hyp = ("The server returned an error response (" + ", ".join(refs[:2]) + ") while executing the step, "
                   "so the expected behaviour could not occur.")
        elif page_errors or (console_errs and not client_err):
            hyp = ("An uncaught client-side JavaScript error was thrown (" + (console_errs[0].get("text", "")[:120]
                   if console_errs else "") + "); a script on the page likely references an element or object that does not exist.")
        elif client_err:
            hyp = ("A resource referenced by the page could not be loaded (" + ", ".join(refs[-len(client_err[:3]):]) +
                   "); the asset is missing or its URL is wrong.")
        else:
            hyp = "The application reported an error condition during the test."
        dev = ["Inspect server logs for the failing request around the recorded timestamp",
               "Add error handling so the user receives a meaningful message instead of a failure"]
        qa = ["Re-run the test after the fix to confirm the behaviour"]
    elif et == "Locator":
        cls, conf = FC.LOCATOR_ISSUE, 0.6
        hyp = "The element targeted by the failed step was not found; the UI may have changed or the locator is fragile."
        dev = ["Add stable data-testid attributes to key interactive elements"]
        qa = ["Update the test's locator using the latest Application Map (re-run discovery)"]
    elif et == "Environment":
        cls, conf = FC.ENVIRONMENT_ISSUE, 0.65
        hyp = "Network/infrastructure error prevented the page or request from completing."
        dev = ["Verify the environment is reachable and healthy"]
        qa = ["Re-run once the environment is stable"]
    elif et == "Authentication":
        cls, conf = FC.AUTHENTICATION_ISSUE, 0.6
        hyp = "The session was not authenticated (redirect to login or 401/403 observed)."
        dev = ["Check session lifetime and authorization rules for this route"]
        qa = ["Verify the configured test credentials and login settings"]
    elif et == "Scope":
        cls, conf = FC.TEST_DEFECT, 0.7
        hyp = "The test attempted to reach a URL outside the configured testing scope; it was blocked by the allowlist."
        dev = []
        qa = ["Adjust the test to stay inside the allowlist, or extend the allowlist if the domain is authorized"]
    elif et == "Assertion":
        if test.inferred_items or test.confidence < 0.6:
            cls, conf = FC.TEST_DEFECT, 0.4
            hyp = "The observed behaviour differs from the expected result, but the expectation was partly inferred; the test may be wrong."
            qa = ["Confirm the expected behaviour against requirements and correct the test if needed"]
            dev = []
        else:
            cls, conf = FC.APPLICATION_DEFECT, 0.5
            hyp = "The application's observable behaviour did not match the expected result."
            dev = ["Compare the actual behaviour with the specification for this flow"]
            qa = ["Confirm the expected result with the product owner"]
    elif et == "Timeout":
        cls, conf = FC.INCONCLUSIVE, 0.35
        hyp = "The step timed out; slowness, a hanging request, or a missing element could all explain it."
        dev = ["Check response times for the pages involved"]
        qa = ["Re-run to check whether the timeout is intermittent; review the trace"]
    else:
        cls, conf = FC.INCONCLUSIVE, 0.25
        hyp = "Evidence is insufficient to determine a cause."
        dev, qa = [], ["Review the screenshot and trace manually"]
    if result.status == "BLOCKED" and cls == FC.APPLICATION_DEFECT:
        conf = min(conf, 0.5)
    return FailureAnalysisOutput(
        summary=f"'{test.title}' {result.status.lower()} at {result.failed_step or 'setup'}: {result.error_message[:200]}",
        expected_vs_actual=f"Expected: {result.expected[:300]} | Actual: {result.actual[:300]}",
        classification=cls.value, root_cause_hypothesis=hyp, evidence_refs=refs or [f"error_type:{et}"],
        developer_remediation=dev, qa_remediation=qa, confidence=conf, is_uncertain=conf < 0.6,
        uncertainty_reason="Rule-based classification (no LLM configured or available)" if conf < 0.6 else "",
    )


def _test_history(db: Session, project_id: str, test_case_id: str, run_id: str) -> list[dict]:
    rows = db.execute(
        select(TestResult.status, TestRun.run_key, TestResult.error_type)
        .join(TestRun, TestRun.id == TestResult.run_id)
        .where(TestRun.project_id == project_id, TestResult.test_case_id == test_case_id,
               TestResult.is_final.is_(True), TestResult.run_id != run_id)
        .order_by(TestRun.created_at.desc()).limit(5)
    ).all()
    return [{"run": r.run_key, "status": r.status, "error_type": r.error_type} for r in rows]


def analyze_failure(db: Session, run: TestRun, result: TestResult, *, org_id: str, job_id: str | None,
                    use_llm: bool = True) -> AIAnalysis:
    test = db.get(TestCase, result.test_case_id)
    steps = list(db.scalars(select(StepResult).where(StepResult.test_result_id == result.id).order_by(StepResult.step_index)))
    evidence = list(db.scalars(select(EvidenceArtifact).where(EvidenceArtifact.test_result_id == result.id)))
    history = _test_history(db, run.project_id, result.test_case_id, run.id)
    llm = get_llm()
    out: FailureAnalysisOutput | None = None
    gen = None
    provider, model, version = "heuristic", "rule-engine", HEURISTIC_ANALYSIS_VERSION
    if use_llm and llm.is_available():
        ctx = failure_context(result, test, steps, evidence, history)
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
                                job_id=job_id, image_png=image,
                                max_tokens=1500 if settings.llm_compact_context else 4000)
            try:
                out = FailureAnalysisOutput.model_validate(resp.data)
                provider, model, version = gen.provider[:40], gen.model[:120], gen.prompt_version
            except ValidationError as exc:
                gen.schema_valid = False
                gen.error = str(exc)[:1000]
                out = None
        except LLMUnavailable as exc:
            logger.warning("failure analysis LLM unavailable: %s", exc)
    if out is None:
        out = heuristic_failure_analysis(result, test)
        gen = gen or heuristic_record(db, purpose="failure_analysis", version=HEURISTIC_ANALYSIS_VERSION, org_id=org_id,
                                      project_id=run.project_id, job_id=job_id, context_summary={"result": result.id})
    out = _sanitize(out)
    analysis = AIAnalysis(
        run_id=run.id, test_result_id=result.id, scope="failure", test_key=result.test_key,
        classification=out.classification, summary=out.summary, expected_vs_actual=out.expected_vs_actual,
        root_cause_hypothesis=out.root_cause_hypothesis, evidence_refs=out.evidence_refs[:20], confidence=out.confidence,
        is_uncertain=out.is_uncertain, cluster_key=result.failure_signature,
        details=redact_obj({"developer_remediation": out.developer_remediation, "qa_remediation": out.qa_remediation,
                            "uncertainty_reason": out.uncertainty_reason, "history": history}),
        provider=provider, model=model, prompt_version=version, generation_id=gen.id if gen else None,
    )
    db.add(analysis)
    db.flush()
    for audience, items in (("developer", out.developer_remediation), ("qa", out.qa_remediation)):
        for item in items[:5]:
            db.add(Recommendation(run_id=run.id, analysis_id=analysis.id, audience=audience, title=item[:500],
                                  detail="", priority=_prio_for(result.severity), related_test_keys=[result.test_key]))
    return analysis


def _prio_for(severity: str) -> str:
    return {"Critical": "critical", "High": "high", "Medium": "medium", "Low": "low"}.get(severity, "medium")


def missing_coverage(db: Session, run: TestRun) -> list[str]:
    """Deterministic coverage gaps: observed pages/forms/journeys with no executed test touching them."""
    dr = db.scalars(select(DiscoveryRun).where(DiscoveryRun.project_id == run.project_id, DiscoveryRun.status == "completed")
                    .order_by(DiscoveryRun.created_at.desc()).limit(1)).first()
    if not dr:
        return []
    executed = db.scalars(select(TestCase).join(TestResult, TestResult.test_case_id == TestCase.id)
                          .where(TestResult.run_id == run.id)).unique().all()
    pages_touched = {r for t in executed for r in (t.source or {}).get("page_refs", [])}
    routes_touched = {t.target_url for t in executed}
    elements_touched = {r for t in executed for r in (t.source or {}).get("element_refs", [])}
    gaps = []
    for p in dr.app_map.get("pages", []):
        if p["page_key"] not in pages_touched and p["route"] not in routes_touched:
            gaps.append(f"Page {p['route']} ({', '.join(p.get('page_kinds', []))}) has no executed test")
        for f in p.get("forms", []):
            if f.get("fields") and not (set(f["fields"]) & elements_touched):
                gaps.append(f"Form {f['form_key']} on {p['route']} has no executed test covering its fields")
    cats = {t.category for t in executed}
    for c in ("functional", "validation", "negative", "boundary", "navigation", "authentication", "session",
              "error_handling", "responsive"):
        if c not in cats:
            gaps.append(f"No executed tests in category '{c}'")
    return cap(gaps, 30)


def analyze_run(db: Session, run: TestRun, *, org_id: str, job_id: str | None) -> AIAnalysis:
    finals = list(db.scalars(select(TestResult).where(TestResult.run_id == run.id, TestResult.is_final.is_(True))))
    failures = [r for r in finals if r.status in ("FAILED", "BLOCKED")]
    per_failure = {a.test_result_id: a for a in db.scalars(select(AIAnalysis).where(AIAnalysis.run_id == run.id,
                                                                                    AIAnalysis.scope == "failure"))}
    # Deterministic clustering by failure signature (observed-fact based).
    groups: dict[str, list[TestResult]] = defaultdict(list)
    for r in failures:
        groups[r.failure_signature or r.id].append(r)
    det_clusters = [{"signature": sig, "test_ids": [r.test_key for r in rs], "error_type": rs[0].error_type,
                     "example_error": rs[0].error_message[:200]} for sig, rs in groups.items() if len(rs) > 1]
    gaps = missing_coverage(db, run)
    llm = get_llm()
    out: RunAnalysisOutput | None = None
    gen = None
    provider, model, version = "heuristic", "rule-engine", HEURISTIC_ANALYSIS_VERSION
    if llm.is_available() and failures:
        ctx = {
            "run": {"id": run.run_key, "total": run.total, "passed": run.passed, "failed": run.failed,
                    "blocked": run.blocked, "skipped": run.skipped},
            "failures": cap([{"test_id": r.test_key, "status": r.status, "error_type": r.error_type, "severity": r.severity,
                              "failed_step": cap(r.failed_step, 150), "error": cap(r.error_message, 200),
                              "signature": r.failure_signature,
                              "ai_classification": per_failure[r.id].classification if r.id in per_failure else None,
                              "ai_hypothesis": cap(per_failure[r.id].root_cause_hypothesis, 250) if r.id in per_failure else None}
                             for r in failures], 40),
            "precomputed_signature_groups": cap(det_clusters, 15),
            "deterministic_coverage_gaps": cap(gaps, 20),
        }
        try:
            resp, gen = run_llm(db, template=RUN_ANALYSIS, context=ctx, org_id=org_id, project_id=run.project_id,
                                job_id=job_id, max_tokens=2500 if settings.llm_compact_context else 8000)
            try:
                out = RunAnalysisOutput.model_validate(resp.data)
                provider, model, version = gen.provider, gen.model, gen.prompt_version
            except ValidationError as exc:
                gen.schema_valid = False
                gen.error = str(exc)[:1000]
        except LLMUnavailable as exc:
            logger.warning("run analysis LLM unavailable: %s", exc)
    if out is None:
        clusters = [{"title": f"{len(c['test_ids'])} tests share the same failure ({c['error_type']})", "test_ids": c["test_ids"],
                     "common_root_cause": f"Identical failure signature: {c['example_error']}", "confidence": 0.6}
                    for c in det_clusters]
        by_type: dict[str, int] = defaultdict(int)
        for r in failures:
            by_type[r.error_type] += 1
        recs = []
        if by_type.get("Application"):
            recs.append({"audience": "developer", "title": f"Investigate {by_type['Application']} application-level failure(s)",
                         "detail": "Server errors or client-side exceptions were observed; see per-failure evidence.",
                         "priority": "high", "related_test_ids": [r.test_key for r in failures if r.error_type == "Application"]})
        if by_type.get("Locator"):
            recs.append({"audience": "qa", "title": "Refresh locators for tests failing with element-not-found",
                         "detail": "Re-run discovery and regenerate/update affected tests; ask developers for data-testid attributes.",
                         "priority": "medium", "related_test_ids": [r.test_key for r in failures if r.error_type == "Locator"]})
        if gaps:
            recs.append({"audience": "qa", "title": "Close coverage gaps", "detail": "; ".join(gaps[:5]), "priority": "medium",
                         "related_test_ids": []})
        out = RunAnalysisOutput(
            overall_assessment=(f"{run.passed}/{run.total} tests passed; {run.failed} failed, {run.blocked} blocked, "
                                f"{run.skipped} skipped. Failure types: " + ", ".join(f"{k}={v}" for k, v in by_type.items()))
            if run.total else "No tests were executed.",
            clusters=clusters, missing_coverage=gaps, recommendations=recs, confidence=0.6,
            uncertain_conclusions=["Rule-based summary; no LLM analysis was performed"] if not llm.is_available() else [],
        )
        gen = gen or heuristic_record(db, purpose="run_analysis", version=HEURISTIC_ANALYSIS_VERSION, org_id=org_id,
                                      project_id=run.project_id, job_id=job_id, context_summary={"run": run.id})
    out.overall_assessment = no_fix_claims(out.overall_assessment)
    analysis = AIAnalysis(
        run_id=run.id, test_result_id=None, scope="run", classification="", summary=out.overall_assessment,
        root_cause_hypothesis="", evidence_refs=[], confidence=out.confidence,
        is_uncertain=bool(out.uncertain_conclusions) or out.confidence < 0.6,
        details={"clusters": [c.model_dump() for c in out.clusters], "deterministic_clusters": det_clusters,
                 "missing_coverage": out.missing_coverage or gaps, "uncertain_conclusions": out.uncertain_conclusions},
        provider=provider, model=model, prompt_version=version, generation_id=gen.id if gen else None,
    )
    db.add(analysis)
    db.flush()
    for rec in out.recommendations[:20]:
        db.add(Recommendation(run_id=run.id, analysis_id=analysis.id, audience=rec.audience, title=no_fix_claims(rec.title)[:500],
                              detail=no_fix_claims(rec.detail), priority=rec.priority, related_test_keys=rec.related_test_ids))
    return analysis
