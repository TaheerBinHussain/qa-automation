"""Final report generation (spec §11): machine-readable JSON + rendered PDF.

Structure deliberately separates OBSERVED FACTS (execution results, evidence) from
AI HYPOTHESES (classifications, root causes, recommendations) and includes an AI audit.
Report generation tolerates partial data: missing analyses or evidence never prevent a report.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.redaction import redact_obj
from app.models import (
    DiscoveryRun,
    AIAnalysis,
    AIGeneration,
    Environment as EnvModel,
    EvidenceArtifact,
    Project,
    Recommendation,
    TestCase,
    TestResult,
    TestRun,
    StepResult,
    TestCaseVersion,
)
from app.services.llm.budget import SKIPPED
from app.services.reports.comparison import compare_runs, previous_run, run_trend
from app.services.reports.insights import (
    AREAS,
    access_verdict,
    invalid_verdict,
    run_validity,
    PLAIN_ERROR,
    area_of,
    build_insights,
    fix_guidance,
    noise_summary,
    reproduce_steps,
)
from app.services.reports.summary import (
    DEFECT,
    NEEDS_REVIEW,
    annotate,
    clip,
    concise_actual,
    consistency_errors,
    headline_counts,
    humanize,
)
from app.services.storage import get_storage

logger = logging.getLogger(__name__)
REPORT_SCHEMA_VERSION = "2.0"
TEMPLATES = Path(__file__).resolve().parents[2] / "templates"


def _pct(n: int, total: int) -> float:
    return round(100.0 * n / total, 1) if total else 0.0


def overall_status(run: TestRun) -> str:
    if run.status in ("cancelled",):
        return "CANCELLED"
    if run.total == 0:
        return "NO TESTS EXECUTED"
    if run.failed == 0 and run.blocked == 0:
        return "PASSED"
    if run.passed == 0:
        return "FAILED"
    return "PASSED WITH FAILURES"


_PRIO_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def _group_recs(recs: list[Recommendation], audience: str) -> list[dict]:
    """Merge identical recommendations across tests so the report lists each action once."""
    grouped: dict[tuple[str, str], dict] = {}
    for r in recs:
        if r.audience != audience:
            continue
        key = (r.title.strip().lower(), (r.detail or "").strip().lower())
        g = grouped.setdefault(key, {"title": r.title, "detail": r.detail, "priority": r.priority, "tests": [],
                                     "ai_inferred": r.ai_inferred})
        if _PRIO_RANK.get(r.priority, 2) < _PRIO_RANK.get(g["priority"], 2):
            g["priority"] = r.priority
        g["tests"] = sorted(set(g["tests"]) | set(r.related_test_keys or []))
    return sorted(grouped.values(), key=lambda g: (_PRIO_RANK.get(g["priority"], 2), -len(g["tests"])))


_SEV_TO_PRIO = {"Critical": "critical", "High": "high", "Medium": "medium", "Low": "low"}


def developer_recommendations(findings: list[dict], recs: list[Recommendation], rows: list[dict]) -> list[dict]:
    """One recommendation per confirmed cause, listing every affected page, at the cause's severity (item 6).
    Stored recommendations are kept only for defects that are not audit findings (their own analysis wrote them)."""
    out = [{"title": f["how_to_fix"][0] if f["how_to_fix"] else f["headline"], "detail": f["headline"],
            "priority": _SEV_TO_PRIO.get(f["severity"], "medium"), "tests": f["tests"], "pages": f["pages"],
            "ai_inferred": False} for f in findings if f.get("rule")]
    audit_tests = {t for f in findings if f.get("rule") for t in f["tests"]}
    rest = [r for r in recs if r.audience == "developer" and not set(r.related_test_keys or []) <= audit_tests]
    return out + _group_recs(rest, "developer")


def row_key(r) -> str:
    """A result's id in the report: the test key, plus its browser x screen-size profile when a run covers several."""
    return r.test_key + (f" [{r.profile}]" if getattr(r, "profile", "") else "")


def build_report_data(db: Session, run: TestRun) -> dict:
    project = db.get(Project, run.project_id)
    env = db.get(EnvModel, run.environment_id) if run.environment_id else None
    finals = list(db.scalars(select(TestResult).where(TestResult.run_id == run.id, TestResult.is_final.is_(True))
                             .order_by(TestResult.test_key)))
    all_attempts = list(db.scalars(select(TestResult).where(TestResult.run_id == run.id)))
    tests = {t.id: t for t in db.scalars(select(TestCase).where(TestCase.project_id == run.project_id))}
    evidence = list(db.scalars(select(EvidenceArtifact).where(EvidenceArtifact.run_id == run.id)))
    ev_by_result: dict[str, list[EvidenceArtifact]] = {}
    for e in evidence:
        ev_by_result.setdefault(e.test_result_id or "", []).append(e)
    analyses = list(db.scalars(select(AIAnalysis).where(AIAnalysis.run_id == run.id)))
    per_failure = {a.test_result_id: a for a in analyses if a.scope == "failure"}
    from app.models import ResultReview, User

    reviews = {rv.test_result_id: rv for rv in db.scalars(select(ResultReview).where(ResultReview.run_id == run.id))}
    reviewers = {u.id: u.email for u in db.scalars(select(User).where(
        User.id.in_({rv.decided_by for rv in reviews.values() if rv.decided_by} or {""})))}
    run_analysis = next((a for a in sorted(analyses, key=lambda x: x.created_at, reverse=True) if a.scope == "run"), None)
    recs = list(db.scalars(select(Recommendation).where(Recommendation.run_id == run.id)))
    dr = db.scalars(select(DiscoveryRun).where(DiscoveryRun.project_id == run.project_id,
                                               DiscoveryRun.status.in_(["completed", "partial"]))
                    .order_by(DiscoveryRun.created_at.desc()).limit(1)).first()
    app_map = dr.app_map if dr else {"pages": []}

    executed_tests = [tests[r.test_case_id] for r in finals if r.test_case_id in tests]
    active_tests = [t for t in tests.values() if t.deleted_at is None]
    by_cat_gen = Counter(t.category for t in active_tests)
    # Coverage counts what actually ran: tests safe mode (or a cancelled run) skipped are "not run", not executed.
    ran = [tests[r.test_case_id] for r in finals if r.test_case_id in tests and r.status != "SKIPPED"]
    not_run = [tests[r.test_case_id] for r in finals if r.test_case_id in tests and r.status == "SKIPPED"]
    by_cat_exec = Counter(t.category for t in ran)
    by_cat_skip = Counter(t.category for t in not_run)
    by_pri_gen = Counter(t.priority for t in active_tests)
    by_pri_exec = Counter(t.priority for t in ran)
    by_pri_skip = Counter(t.priority for t in not_run)
    status_count = Counter(r.status for r in finals)
    total = len(finals)
    errors_by_type = Counter(r.error_type for r in finals if r.error_type)

    # Step-level details (audit findings/metrics) and the exact executed test versions (for reproduction steps).
    step_rows = list(db.scalars(select(StepResult).where(StepResult.test_result_id.in_([r.id for r in finals] or [""]))
                                .order_by(StepResult.step_index)))
    steps_by_result: dict[str, list[StepResult]] = {}
    for st in step_rows:
        steps_by_result.setdefault(st.test_result_id, []).append(st)
    versions = {v.id: v for v in db.scalars(select(TestCaseVersion).where(
        TestCaseVersion.id.in_([r.test_case_version_id for r in finals] or [""])))}

    def audit_of(r: TestResult) -> dict:
        found = [st.details for st in steps_by_result.get(r.id, []) if st.details and st.details.get("type")]
        failed = [st.details for st in steps_by_result.get(r.id, []) if st.status == "failed" and st.details]
        return (failed or found or [{}])[0]

    human_rows = []
    for r in finals:
        t = tests.get(r.test_case_id)
        a = per_failure.get(r.id)
        snap = versions[r.test_case_version_id].snapshot if r.test_case_version_id in versions else {}
        step_log = []
        test_data = snap.get("test_data") or {}
        for st in steps_by_result.get(r.id, []):
            inner = (st.details or {}).get("checks") or {}
            step_log.append({"n": st.step_index, "action": st.action, "description": humanize(st.description, test_data),
                             "status": st.status, "is_check": st.action.startswith(("assert_", "audit_")),
                             "error": clip(st.error, 300),
                             "inner": {"total": inner.get("total", 0), "passed": inner.get("passed", 0), "failed": inner.get("failed", 0),
                                       "warnings": inner.get("warnings", 0),
                                       "issues": [i for i in inner.get("items", []) if i["status"] != "passed"][:15]} if inner else None})
        human_rows.append({
            "test_condition": (t.test_condition if t else "") or "Verify application behaviour",
            "checks_total": r.checks_total, "checks_passed": r.checks_passed, "checks_failed": r.checks_failed,
            "checks_not_run": r.checks_not_run, "check_failures": [c | {"error": clip(c.get("error"), 300)} for c in r.check_failures],
            "step_log": step_log, "test_data": {k: humanize(v, test_data) for k, v in test_data.items()},
            "preconditions": snap.get("preconditions") or [],
            "test_id": row_key(r), "title": t.title if t else r.test_key, "category": t.category if t else "functional",
            "profile": r.profile,
            "review": {"decision": reviews[r.id].decision, "note": reviews[r.id].note,
                       "by": reviewers.get(reviews[r.id].decided_by, ""),
                       "at": reviews[r.id].created_at.isoformat() if reviews[r.id].created_at else None}
            if r.id in reviews else None,
            "priority": t.priority if t else "P2", "origin": t.origin if t else "", "status": r.status, "severity": r.severity,
            "error_type": r.error_type, "error_message": r.error_message, "url": r.url, "target_url": t.target_url if t else "",
            "risk": t.risk if t else "", "signature": r.failure_signature, "duration_ms": r.duration_ms, "audit": audit_of(r),
            "verification": (r.environment or {}).get("verification"), "requires_auth": bool(t and t.requires_auth),
            "reproduce": [humanize(s, test_data) for s in reproduce_steps(snap, r.failed_step_index)],
            "expected": r.expected, "actual": concise_actual(r.actual, r.error_message),
            "ai": {"classification": a.classification, "hypothesis": a.root_cause_hypothesis, "confidence": a.confidence,
                   "uncertain": a.is_uncertain, "provider": a.provider, "model": a.model,
                   "bucket": (a.details or {}).get("bucket", ""), "evidence": (a.details or {}).get("evidence", [])[:4],
                   "developer_actions": (a.details or {}).get("developer_actions", []),
                   "test_actions": (a.details or {}).get("test_actions", []),
                   "security_finding": bool((a.details or {}).get("security_finding")),
                   "ai_status": (a.details or {}).get("ai_status", ""), "rule_based": a.provider == "rules",
                   "cluster_key": a.cluster_key, "cluster_size": (a.details or {}).get("cluster_size", 1)} if a else None,
        })
    # One annotation and one set of counts feed every number in the report (audit items 19-22).
    annotate(human_rows)
    headline = headline_counts(human_rows)
    pages_discovered = len(app_map.get("pages", []))
    insights = build_insights(human_rows, counts=headline, pages_discovered=pages_discovered)
    insights["verdict"] = access_verdict(app_map, insights["verdict"])
    invalid = run_validity(human_rows, app_map, (run.config or {}).get("session"))
    if invalid:
        insights["verdict"] = invalid_verdict(invalid)
        insights["score"] = {"score": None, "grade": "—", "reason": "No score: the run was not valid."}
    rows_by_key = {h["test_id"]: h for h in human_rows}
    log_index: dict[str, str] = {}

    def log_ref(line: str) -> str:
        """Each distinct log line is printed once, in the logs appendix; findings refer to it (audit item 30)."""
        if line not in log_index:
            log_index[line] = f"L{len(log_index) + 1}"
        return log_index[line]
    quality_metrics = _quality_metrics(human_rows)

    failures = []
    for r in finals:
        # Full cards only where a person needs the detail: confirmed defects and open questions. Test issues, blocked
        # and environment outcomes are listed compactly in their own section.
        if rows_by_key[row_key(r)]["bucket"] not in (DEFECT, NEEDS_REVIEW):
            continue
        t = tests.get(r.test_case_id)
        evs = ev_by_result.get(r.id, [])
        h = rows_by_key[row_key(r)]
        failures.append({
            "test_condition": h["test_condition"], "checks_total": h["checks_total"], "checks_passed": h["checks_passed"],
            "checks_failed": h["checks_failed"], "checks_not_run": h["checks_not_run"], "check_failures": h["check_failures"],
            "area": insights_area_name(h["category"]), "category": h["category"], "priority": h["priority"],
            "what_we_tested": h["expected"] or (t.expected_result if t else ""), "why_it_matters": why_it_matters(h),
            "plain_error": PLAIN_ERROR.get(r.error_type, ""), "reproduce": h["reproduce"], "audit": h["audit"],
            # The finding's own conclusion decides the advice: site fixes only for confirmed defects, otherwise what to
            # change in the test. The generic per-error-type sentence is only a last resort.
            # Audit findings use the current fix guidance (per rule / per issue); stored advice was written at analysis time.
            "how_to_fix": (fix_guidance(h["audit"], h["category"], r.error_type)
                           if h["bucket"] == DEFECT and (h["audit"] or {}).get("type") else
                           (h["ai"] or {}).get("developer_actions") or (h["ai"] or {}).get("test_actions")
                           or fix_guidance(h["audit"], h["category"], r.error_type)),
            "ai": h["ai"], "origin": h["origin"],
            "test_id": row_key(r), "test_version": r.test_version, "title": t.title if t else r.test_key,
            "status": r.status, "url": r.url, "target_url": t.target_url if t else "", "failed_step": humanize(r.failed_step),
            "expected": r.expected, "actual": h["actual"], "error_type": r.error_type, "error_message": clip(r.error_message, 400),
            "severity": h["severity"], "bucket": h["bucket"], "attempts": len([x for x in all_attempts if x.test_case_id == r.test_case_id]),
            "log_refs": list(dict.fromkeys(
                [log_ref(clip(c.get("text", ""), 400)) for c in r.console_errors][:5] +
                [log_ref(clip(f"{n.get('method')} {n.get('url')} -> {n.get('status') or n.get('error', '')}", 400))
                 for n in r.network_failures][:8])),
            "evidence": [{"id": e.id, "kind": e.kind, "step": e.step_index, "size_bytes": e.size_bytes,
                          "download": f"/api/v1/evidence/{e.id}/download"} for e in evs],
            "evidence_unavailable_reason": r.evidence_unavailable_reason,
            "result_confidence": r.confidence,
        })

    from app.services.analysis.analyzer import facts_for
    from app.services.analysis.rules import classify

    def evidence_lines(r: TestResult, a: AIAnalysis) -> list[str]:
        """Rule-based evidence is rebuilt from the stored result (no AI) so lines are never cut mid-word; used only
        when the rules still reach the stored conclusion."""
        if a.provider != "rules" or r.test_case_id not in tests:
            return a.evidence_refs or []
        snap = versions[r.test_case_version_id].snapshot if r.test_case_version_id in versions else None
        try:
            v = classify(facts_for(r, tests[r.test_case_id], steps_by_result.get(r.id, []), snap))
        except Exception:  # never let a display nicety break the report
            return a.evidence_refs or []
        return v.evidence if v.classification == a.classification else (a.evidence_refs or [])

    root_causes = []
    seen_clusters: dict[str, dict] = {}
    for r in finals:
        a = per_failure.get(r.id)
        if a and a.cluster_key and a.cluster_key in seen_clusters:
            seen_clusters[a.cluster_key]["tests"].append(row_key(r))  # one conclusion per cluster, listed once
            continue
        if a:
            root_causes.append({
                "tests": [row_key(r)], "bucket": (a.details or {}).get("bucket", ""),
                "test_id": row_key(r), "classification": a.classification, "summary": a.summary,
                "expected_vs_actual": a.expected_vs_actual, "hypothesis": a.root_cause_hypothesis,
                "evidence_refs": evidence_lines(r, a), "confidence": a.confidence, "uncertain": a.is_uncertain,
                "uncertainty_reason": (a.details or {}).get("uncertainty_reason", ""),
                "source": {"provider": a.provider, "model": a.model, "prompt_version": a.prompt_version},
                "rule_based": a.provider == "rules",
            })
            if a.cluster_key:
                seen_clusters[a.cluster_key] = root_causes[-1]

    prev = previous_run(db, run)
    regression = {"previous_run": prev.run_key if prev else None,
                  "comparison": compare_runs(db, prev, run) if prev else None,
                  "trend": run_trend(db, run.project_id, current=run)}
    from app.services.analysis.analyzer import missing_coverage

    gaps = missing_coverage(db, run)

    gens = {g.id: g for g in db.scalars(select(AIGeneration).where(AIGeneration.project_id == run.project_id))}
    ai_usage = llm_usage(gens.values(), run, executed_tests)
    ai_audit_tests = []
    for t in executed_tests:
        g = gens.get(t.generation_id or "")
        ai_audit_tests.append({"test_id": t.test_key, "version": t.current_version, "origin": t.origin,
                               "ai_generated": t.origin == "ai_generated", "confidence": t.confidence,
                               "inferred_items": t.inferred_items, "approved_by": t.approved_by,
                               "approved_at": t.approved_at.isoformat() if t.approved_at else None,
                               "approval_mode": t.approval_mode or ("unknown" if t.approved_at else ""),
                               "generator": {"provider": g.provider, "model": g.model, "prompt_version": g.prompt_version}
                               if g else None})
    artifacts = [{"id": e.id, "kind": e.kind, "test_result_id": e.test_result_id, "size_bytes": e.size_bytes,
                  "sha256": e.sha256, "download": f"/api/v1/evidence/{e.id}/download"} for e in evidence]

    duration_ms = run.duration_ms or (int((run.finished_at - run.started_at).total_seconds() * 1000)
                                      if run.finished_at and run.started_at else 0)
    conditions: dict[str, dict] = {}
    for h in human_rows:
        c = conditions.setdefault(h["test_condition"], {"condition": h["test_condition"], "test_cases": 0, "passed_cases": 0,
                                                        "failed_cases": 0, "other_cases": 0, "checks_total": 0, "checks_passed": 0,
                                                        "checks_failed": 0, "cases": []})
        c["test_cases"] += 1
        # Same outcome buckets as everywhere else: 'failed' here means a confirmed defect.
        key = {"passed": "passed_cases", DEFECT: "failed_cases"}.get(h["bucket"], "other_cases")
        c[key] += 1
        c["review_cases"] = c.get("review_cases", 0) + int(h["bucket"] == NEEDS_REVIEW)
        for k in ("checks_total", "checks_passed", "checks_failed"):
            c[k] += h[k]
        c["cases"].append({"test_id": h["test_id"], "title": h["title"], "status": h["status"], "bucket": h["bucket"],
                           "checks_total": h["checks_total"],
                           "checks_passed": h["checks_passed"], "checks_failed": h["checks_failed"],
                           "failed_checks": [f["check"] for f in h["check_failures"]][:6]})
    condition_list = sorted(conditions.values(), key=lambda c: (-c["failed_cases"], c["condition"]))
    for c in condition_list:
        # 'Pass' only when every test case passed; otherwise say what is still open.
        c["status"] = ("fail" if c["failed_cases"] else "review" if c.get("review_cases") else
                       "pass" if c["passed_cases"] and not c["other_cases"] else "partial" if c["passed_cases"] else "not_run")
        c["cases"] = [x for x in c["cases"] if x["bucket"] != "passed"]  # the drill-down lists what did not pass
    totals = {"test_conditions": len(condition_list), "test_cases": len(human_rows),
              "checks_total": sum(h["checks_total"] for h in human_rows), "checks_passed": sum(h["checks_passed"] for h in human_rows),
              "checks_failed": sum(h["checks_failed"] for h in human_rows), "checks_not_run": sum(h["checks_not_run"] for h in human_rows)}
    execution_log = [{k: h[k] for k in ("test_id", "title", "test_condition", "priority", "status", "severity", "bucket", "expected",
                                        "test_data", "preconditions", "checks_total", "checks_passed", "checks_failed",
                                        "checks_not_run", "step_log", "duration_ms", "origin")} for h in human_rows]
    inventory = [{"test_id": h["test_id"], "title": h["title"], "area": insights_area_name(h["category"]),
                  "test_condition": h["test_condition"], "checks": f"{h['checks_passed']}/{h['checks_total']}",
                  "priority": h["priority"], "status": h["status"], "severity": h["severity"], "bucket": h["bucket"],
                  "smoke_only": h["smoke_only"], "origin": h["origin"], "duration_ms": h["duration_ms"]} for h in human_rows]
    data = {
        "report_schema_version": REPORT_SCHEMA_VERSION,
        "headline": headline,
        "sections": SECTIONS,
        "sec": SECTION_HEADINGS,
        "logs": [{"id": i, "line": line} for line, i in log_index.items()],
        "not_tested": not_tested(insights["areas"], run, human_rows, pages_discovered, app_map),
        "pages": page_coverage(human_rows, app_map),
        "safety": run.config.get("safety") or {},
        "authorization": authorization_record(db, run),
        "overview": {"quality_score": insights["score"], "verdict": insights["verdict"], "areas": insights["areas"],
                     "not_checked": insights.get("not_checked", []),
                     "possible_issues": insights.get("possible_issues", []),
                     "session": session_summary((run.config or {}).get("session")),
                     "signed_in": signed_in_summary(app_map, human_rows, (run.config or {}).get("session")),
                     "test_maintenance": insights["test_maintenance"], "needs_review": insights["needs_review"],
                     "not_evaluated": insights["not_evaluated"],
                     "assessment": insights["assessment"],
                     "key_findings": insights["key_findings"], "pages_tested": sorted({h["url"] or h["target_url"] for h in human_rows
                                                                                       if h["url"] or h["target_url"]})[:30]},
        "quality_metrics": quality_metrics,
        "test_inventory": inventory,
        "test_conditions": condition_list,
        "totals": totals,
        "execution_log": execution_log,
        "glossary": GLOSSARY,
        "methodology": methodology(run, human_rows, executed_tests, all_attempts, per_failure, run_analysis),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "notice": ("Sections under 'observed_facts' are recorded execution results and evidence. Sections under "
                   "'ai_hypotheses' are AI- or rule-inferred interpretations with confidence scores; verify before acting."),
        "executive_summary": {
            "project": project.name, "report_title": (project.settings or {}).get("report_title") or project.name,
            "application_tested": env.base_url if env else run.config.get("base_url", ""),
            "environment": {"name": env.name if env else "", "base_url": env.base_url if env else "",
                            "browser": run.config.get("browser", "chromium"),
                            "viewport": run.config.get("viewport", "")},
            "run_id": run.run_key, "trigger": run.trigger, "parent_run": run.config.get("parent_run_key"),
            "started_at": run.started_at.isoformat() if run.started_at else None,
            "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            "run_time_ms": duration_ms, "run_status": run.config.get("final_status", run.status), "overall_status": overall_status(run),
        },
        "coverage": {
            "generated_tests": len(active_tests), "executed_tests": len(ran), "not_run_tests": len(not_run),
            "by_category": {c: {"generated": by_cat_gen.get(c, 0), "executed": by_cat_exec.get(c, 0),
                                "not_run": by_cat_skip.get(c, 0)}
                            for c in sorted(set(by_cat_gen) | set(by_cat_exec) | set(by_cat_skip))},
            "by_priority": {p: {"generated": by_pri_gen.get(p, 0), "executed": by_pri_exec.get(p, 0),
                                "not_run": by_pri_skip.get(p, 0)}
                            for p in ("P0", "P1", "P2", "P3")},
        },
        "noise": noise_summary([r.observations or [] for r in finals],
                               platform=next(((r.environment or {}).get("platform") for r in finals
                                              if (r.environment or {}).get("platform")), ""),
                               environment_results=status_count.get("ENVIRONMENT", 0)),
        "result_summary": {
            "total": total, "passed": status_count.get("PASSED", 0), "failed": status_count.get("FAILED", 0),
            "blocked": status_count.get("BLOCKED", 0), "skipped": status_count.get("SKIPPED", 0),
            "environment": status_count.get("ENVIRONMENT", 0),
            "environment_pct": _pct(status_count.get("ENVIRONMENT", 0), total),
            "passed_pct": _pct(status_count.get("PASSED", 0), total), "failed_pct": _pct(status_count.get("FAILED", 0), total),
            "blocked_pct": _pct(status_count.get("BLOCKED", 0), total), "skipped_pct": _pct(status_count.get("SKIPPED", 0), total),
            "error_pct": _pct(status_count.get("FAILED", 0) + status_count.get("BLOCKED", 0), total),
            "errors_by_type": dict(errors_by_type), "retried_attempts": len(all_attempts) - total,
        },
        "observed_facts": {
            "failures": failures,
            "severity_distribution": headline["defects_by_severity"],
            "affected_urls": sorted({f["url"] or f["target_url"] for f in failures if f["url"] or f["target_url"]}),
        },
        "ai_hypotheses": {
            "label": "AI-inferred — not verified facts",
            "root_cause_analysis": root_causes,
            "run_assessment": run_analysis.summary if run_analysis else "",
            "run_assessment_source": {"provider": run_analysis.provider, "model": run_analysis.model,
                                      "prompt_version": run_analysis.prompt_version} if run_analysis else None,
            "failure_clusters": (run_analysis.details or {}).get("clusters", []) if run_analysis else [],
            # Recomputed from the stored results at render time (global forms count once, templates once).
            "missing_coverage": gaps,
            "missing_coverage_at_analysis": (run_analysis.details or {}).get("missing_coverage", []) if run_analysis else [],
            "uncertain_conclusions": (run_analysis.details or {}).get("uncertain_conclusions", []) if run_analysis else [],
        },
        "recommendations": {"developer": developer_recommendations(insights["key_findings"], recs, human_rows),
                            "qa": _group_recs(recs, "qa"),
                            "test": _group_recs(recs, "test")},
        "regression_history": regression,
        "artifacts": artifacts,
        "ai_usage": ai_usage,
        "ai_audit": {
            "tests": ai_audit_tests,
            "ai_generated_test_count": sum(1 for t in ai_audit_tests if t["ai_generated"]),
            "rule_generated_test_count": sum(1 for t in ai_audit_tests if t["origin"] == "heuristic"),
            "approved_individually": sum(1 for t in ai_audit_tests if t["approval_mode"] == "individual"),
            "approved_in_bulk": sum(1 for t in ai_audit_tests if t["approval_mode"] == "bulk"),
            "auto_approved": sum(1 for t in ai_audit_tests if t["approval_mode"] == "auto"),
            "human_or_imported_test_count": sum(1 for t in ai_audit_tests if t["origin"] in ("manual", "imported", "api_spec")),
            "ai_inferred_conclusions": [{"test_id": rc["test_id"], "classification": rc["classification"],
                                         "provider": rc["source"]["provider"], "model": rc["source"]["model"]}
                                        for rc in root_causes],
            "note": "Classifications, hypotheses and recommendations are inferred; execution results are observed.",
        },
    }
    data["consistency_errors"] = consistency_errors(data)
    if data["consistency_errors"]:
        logger.error("report %s is inconsistent: %s", run.run_key, data["consistency_errors"])
        # The report's own numbers disagree: no verdict or score can be trusted.
        data["overview"]["verdict"] = invalid_verdict(
            (invalid or []) + [f"the report's own counts disagree ({data['consistency_errors'][0]})"])
        data["overview"]["quality_score"] = {"score": None, "grade": "—", "reason": "No score: the run was not valid."}
    # Report keys are platform-defined (e.g. the 'session' test category), so only values are scrubbed.
    # Personal data is redacted at display time, and only in content captured from the site.
    return redact_obj(data, mask_keys=False, pii_keys=CAPTURED_CONTENT_KEYS)


# The table of contents and every body heading are generated from this one list, so they cannot drift (audit item 25).
SECTIONS: list[dict] = [
    {"key": k, "number": str(i + 1), "title": t} for i, (k, t) in enumerate([
        ("summary", "Executive summary"), ("areas", "Results by quality area"), ("conditions", "Test conditions & test cases"),
        ("findings", "Key findings: confirmed defects"), ("review", "Needs review, test issues and tests that could not run"),
        ("details", "Detailed findings for QA & developers"), ("metrics", "Quality metrics"),
        ("coverage", "Coverage & what was not tested"), ("rootcause", "Root-cause analysis"),
        ("recs", "Recommendations"), ("regression", "Regression history")])
] + [
    {"key": k, "number": f"Appendix {chr(65 + i)}", "title": t} for i, (k, t) in enumerate([
        ("inventory", "Test case inventory"), ("log", "Complete execution log"), ("logs", "Console & network log lines"),
        ("method", "Methodology & environment"), ("glossary", "Glossary"), ("audit", "AI audit trail")])
]
for _s in SECTIONS:
    _s["heading"] = f"{_s['number']}. {_s['title']}" if _s["number"].isdigit() else f"{_s['number']} — {_s['title']}"
SECTION_HEADINGS = {s["key"]: s["heading"] for s in SECTIONS}


def why_it_matters(h: dict) -> str:
    """Impact stated per rule for accessibility findings (not a blanket claim); the test's own risk otherwise."""
    from app.services.reports.insights import axe_rule

    a = h.get("audit") or {}
    if a.get("type") == "accessibility" and a.get("violations") and h.get("bucket") == DEFECT:
        return " ".join(f"{axe_rule(v)[0]}: {axe_rule(v)[1]}" for v in a["violations"])
    return h.get("risk") or ""


_OVERLAY_LABELS = {"cookie_consent": "a cookie-consent banner", "newsletter_popup": "a newsletter popup",
                   "age_gate": "an age gate", "country_selector": "a country selector", "chat_widget": "a chat widget",
                   "modal": "a pop-up dialog", "configured": "a project-configured overlay"}


def authorization_record(db: Session, run: TestRun) -> dict:
    """Who confirmed they are authorised to test this site, and when (required before any discovery or run)."""
    from app.models import Target, User

    t = db.get(Target, run.target_id) if run.target_id else None
    if t is None:
        return {}
    who = db.get(User, t.authorization_confirmed_by) if t.authorization_confirmed_by else None
    return {"confirmed": bool(t.authorization_confirmed), "by": who.email if who else "",
            "at": t.authorization_confirmed_at.isoformat() if t.authorization_confirmed_at else None,
            "statement": t.authorization_statement or "", "target": t.url}


_AUDIT_LABELS = {"accessibility": "Accessibility scan (WCAG)", "performance": "Performance budget", "seo": "SEO and metadata",
                 "security": "Security headers and HTTPS", "links": "Broken-link check", "images": "Image loading check",
                 "responsive": "Layout on phone, tablet and wide screens", "keyboard": "Keyboard access",
                 "functional_rules": "Rule-based functional checks (sorting, filters, cart, forms, search)"}


def coverage_notes(config: dict, rows: list[dict]) -> list[str]:
    """Browsers, screen sizes and audits this run did and did not cover (Part 6)."""
    out = []
    profiles = config.get("profiles") or []
    if profiles:
        browsers = sorted({p["browser"] for p in profiles})
        sizes = sorted({f"{p['viewport'][0]}x{p['viewport'][1]}" for p in profiles})
        out.append(f"Every test ran in {len(profiles)} browser and screen-size combination(s): "
                   + ", ".join(p["label"] for p in profiles) + ".")
    else:
        browsers = [config.get("browser", "chromium")]
        sizes = [config.get("viewport", "")]
        layout = sorted({r["title"].split("(")[-1].split(")")[0] for r in rows if r["title"].startswith("Layout fits")
                         and "(" in r["title"]})
        out.append(f"Browsers: only {browsers[0]} was used; every test ran at one screen size ({sizes[0]})"
                   + (f", plus layout checks at {', '.join(layout)}" if layout else "") + ".")
    missing = [b.capitalize() if b != "webkit" else "WebKit (Safari engine)" for b in ("chromium", "firefox", "webkit")
               if b not in browsers]
    if missing:
        out.append(f"Not selected for this project: {', '.join(missing)}.")
    if not any(int(s.split("x")[0]) <= 480 for s in sizes if "x" in s):
        out.append("Phone screen size: not selected for whole runs (only the layout checks used phone widths).")
    audits = (config.get("coverage") or {}).get("audits") or {}
    off = [_AUDIT_LABELS[k] for k, v in audits.items() if v is False and k in _AUDIT_LABELS]
    if off:
        out.append(f"Not selected for this project: {', '.join(off)}.")
    scope = (config.get("coverage") or {}).get("accessibility_scope")
    if scope != "per_template" and audits.get("accessibility", True):
        out.append("Accessibility: scanned on key pages only, not one page per page template.")
    return out


def session_summary(session: dict | None) -> str:
    """One sentence on the signed-in session of this run ('' when no session was used)."""
    if not session:
        return ""
    kind = "recorded login" if session.get("auth_type") == "recorded" else "test login"
    if session.get("status") == "failed":
        return f"Signed-in session ({kind}): not valid before the run: {session.get('reason')}"
    if session.get("status") == "lost":
        return f"Signed-in session ({kind}): lost during the run: {session.get('reason')}"
    n = session.get("renewals") or 0
    return (f"Signed-in session ({kind}): checked before the run and held for the whole run"
            + (f"; it ended {n} time(s) and was renewed by replaying the recorded login" if n else "") + ".")


def signed_in_summary(app_map: dict | None, rows: list[dict], session: dict | None) -> dict:
    """Whether the signed-in part of the site was tested in this run, in one plain statement (final goal, item 6).
    {"status": "tested" | "not_tested" | "none", "text"}. "none": no login was configured for the run. It is "tested"
    only when sign-in was proven: a valid session, pages that need the login, and tests that ran on them signed in."""
    app_map = app_map or {}
    auth = app_map.get("authentication") or {}
    configured = bool(session) or auth.get("status") in ("authenticated", "failed", "configured")
    if not configured:
        return {"status": "none", "text": ""}

    def no(why: str) -> dict:
        return {"status": "not_tested", "text": f"Signed-in areas not tested: {why}. No result in this report is for a "
                                                "signed-in page, and none is scored as one."}

    if session and session.get("status") == "failed":
        return no(f"the sign-in was not valid before the run ({session.get('reason') or 'no session'})")
    if auth.get("status") == "failed":
        return no(f"signing in failed during discovery ({(auth.get('reason') or 'no reason recorded').splitlines()[0][:160]})")
    pages = [p for p in app_map.get("pages", []) if p.get("requires_auth")]
    if not pages:
        return no("signing in worked, but no page that needs the login was found")
    signed = [r for r in rows if r.get("requires_auth") and r.get("bucket") != "skipped"]
    ended_out = [r for r in signed if "ended on a login page" in str((r.get("verification") or {}).get("reason", ""))
                 or (r.get("bucket") == "blocked" and "Authentication precondition" in str(r.get("error_message", "")))]
    ran = [r for r in signed if r not in ended_out and r.get("bucket") not in ("blocked", "environment")]
    if session and session.get("status") == "lost":
        return no(f"the sign-in was lost during the run and could not be renewed ({session.get('reason') or 'it ended'})")
    if not signed:
        return no(f"{len(pages)} page(s) that need the login were found, but no test for them was run")
    if not ran:
        return no(f"none of the {len(signed)} test(s) for signed-in pages could sign in")
    text = f"Signed-in areas tested: {len(ran)} test(s) ran signed in, on {len(pages)} page(s) that need the login."
    if ended_out:
        text += f" {len(ended_out)} more could not sign in or ended signed out; they are not scored."
    return {"status": "tested", "text": text}


def discovery_notes(app_map: dict) -> list[str]:
    """What discovery covered on a large or unusual site: sampling per template, overlays, budgets, blocked actions."""
    out = []
    access = app_map.get("access") or {}
    if access.get("blocked"):
        out.append(f"The site blocked automated browsers ({access.get('reason')}), so nothing on it could be evaluated. "
                   "The platform does not try to get past bot protection; ask the site owner to allow the test traffic.")
    elif access.get("pages_blocked"):
        out.append(f"{access['pages_blocked']} page(s) were behind bot protection or a CAPTCHA and could not be evaluated "
                   f"({access.get('reason')}).")
    auth = app_map.get("authentication") or {}
    if auth.get("status") == "authenticated" and app_map.get("pages") and \
            not any(p.get("discovered_in") == "authenticated" or p.get("requires_auth") for p in app_map["pages"]):
        # Release bar round 2 (practice.expandtesting.com): signing in worked, but no signed-in page was mapped, and the
        # report did not say so.
        why = " (discovery's time budget ran out before it)" if (app_map.get("crawl") or {}).get("time_budget_reached") else ""
        out.append("Signed-in area: not tested. Signing in with the test account worked, but no page that needs a login "
                   f"was mapped{why}, so every result here is for pages anyone can see.")
    gone = app_map.get("unreachable_pages") or []
    if gone:
        out.append(f"{len(gone)} page(s) could not be loaded during discovery ({gone[0]['reason']}), so they were not tested: "
                   f"{', '.join(g['url'].split('://', 1)[-1].split('/', 1)[-1] or '/' for g in gone[:5])}.")
    assets = app_map.get("asset_hosts_auto_allowed") or []
    if assets:
        out.append(f"Files and data the pages requested came from {len(assets)} other host(s), the way a visitor's "
                   f"browser loads them: {', '.join(a['host'] for a in assets[:5])}. Static files only from outside hosts; "
                   "the site's own sister hosts (same registered domain) also answered the pages' data requests. "
                   "No page on those hosts was visited.")
    held = [h for h in app_map.get("blocked_hosts") or [] if h.get("recommendation") == "allow"]
    if held:
        out.append(f"The platform blocked {len(held)} host(s) the site loads files from ({', '.join(h['host'] for h in held[:5])}); "
                   "pages may look or behave differently, and errors caused by the blocking are not counted against the site.")
    prot = app_map.get("protected_pages") or []
    if prot:
        out.append(f"{len(prot)} page(s) need a login the project has no credentials for (HTTP authentication), so they "
                   f"were not tested: {', '.join(p['url'].split('://', 1)[-1].split('/', 1)[-1] or '/' for p in prot[:5])}.")
    auth = app_map.get("authentication") or {}
    if auth.get("status") == "failed":
        out.append(f"Protected area: not tested. {auth.get('reason') or 'Signing in with the test account failed.'}")
    crawl = app_map.get("crawl") or {}
    if crawl.get("pages_found"):
        sampled = crawl.get("pages_sampled", 0)
        line = (f"Discovery found {crawl['pages_found']} page address(es) built from {crawl.get('templates_found', 0)} "
                f"page template(s) and mapped {sampled}")
        if crawl["pages_found"] > sampled:
            line += (f"; pages that share a template were sampled (up to {_samples(crawl)} per template), so page-specific "
                     "content on the others was not checked")
        out.append(line + ".")
        if crawl.get("time_budget_reached"):
            out.append(f"Discovery stopped at its time budget ({crawl.get('time_budget_s')} s); some pages were not mapped.")
    for o in app_map.get("overlays") or []:
        label = _OVERLAY_LABELS.get(o.get("type"), "an overlay")
        out.append(f"Overlays: {label} appeared on {len(o.get('pages', []))} page(s) and was handled as follows: {o.get('action')}.")
    if app_map.get("blocked_state_changes"):
        out.append(f"{len(app_map['blocked_state_changes'])} control(s) that would change data were found during discovery; "
                   "their requests were blocked, so what they do was not explored.")
    return out


def _samples(crawl: dict) -> int:
    return max((t.get("sampled", 0) for t in crawl.get("templates", [])), default=3) or 3


def page_coverage(rows: list[dict], app_map: dict) -> dict:
    """Discovered pages that tests visited, and other addresses tests reached (search results, sorted views)."""
    from urllib.parse import urlparse

    def path(u: str) -> str:
        pu = urlparse(u or "")
        base = (pu.path or u or "/").rstrip("/") or "/"
        # A single-page app's client route (#/contact) is a page of its own, not the home page.
        return base + ("#" + pu.fragment.rstrip("/") if pu.fragment.startswith("/") else "") if pu.scheme or pu.fragment else base

    discovered = {path(p.get("route") or p.get("url", "")) for p in app_map.get("pages", [])}
    visited = {path(r.get("url") or r.get("target_url") or "") for r in rows if r.get("bucket") != "skipped"} - {""}
    tested = sorted(discovered & visited)
    from app.services.analysis.coverage import page_template

    tested_templates = {page_template(p) for p in tested}
    same_template = [p for p in sorted(discovered - visited) if page_template(p) in tested_templates]
    return {"discovered": len(discovered), "tested": len(tested), "tested_pages": tested,
            "untested_same_template": len(same_template), "other_addresses": sorted(visited - discovered)}


def not_tested(areas: list[dict], run, rows: list[dict], pages_discovered: int, app_map: dict | None = None) -> list[str]:
    """Plain statements of what this run did not cover, so area descriptions never over-claim (audit item 23)."""
    out: list[str] = []
    out += coverage_notes(run.config, rows)
    for a in areas:
        for label in a.get("not_tested", []):
            out.append(f"{a['name']}: {label} not tested in this run.")
    for a in [a for a in areas if a["status"] == "smoke"]:
        out.append(f"{a['name']}: the passing tests only checked that pages load without errors.")
    if pages_discovered:
        pc = page_coverage(rows, app_map or {"pages": []})
        line = f"Pages: {pc['tested']} of the {pc['discovered']} discovered pages were tested."
        if pc["tested"] < pc["discovered"]:
            missing = pc["discovered"] - pc["tested"]
            line = line[:-1] + f"; {missing} were not"
            if pc["untested_same_template"]:
                line += (f" ({pc['untested_same_template']} of them are built from the same page template as a tested page, "
                         "e.g. other product pages)")
            line += "."
        if pc["other_addresses"]:
            line += (f" Tests also reached {len(pc['other_addresses'])} other address(es) that discovery did not list "
                     "(such as search results or sorted views).")
        out.append(line)
    out += discovery_notes(app_map or {})
    slow = [(r.get("audit") or {}).get("timings_not_judged") for r in rows if (r.get("audit") or {}).get("timings_not_judged")]
    if slow:
        out.append(f"Performance: load times were not judged on {len(slow)} page(s): {slow[0]}, so the timings would "
                   "measure that connection, not the site. Page weight and request counts were still checked.")
    safety = run.config.get("safety") or {}
    if safety.get("skipped"):
        kinds = {"login": ("login attempt", "login attempts"), "security": ("security probe", "security probes"),
                 "this test would create data": ("data-creating test", "data-creating tests"),
                 "configure a test email": ("test needing a test email address", "tests needing a test email address"),
                 "form submission limit": ("form submission over the limit", "form submissions over the limit"),
                 "purchase or payment": ("purchase or payment (never on production)", "purchases or payments (never on production)"),
                 "destructive": ("destructive test", "destructive tests")}
        parts = []
        for reason in (safety.get("skipped_tests") or {}).values():
            label = next((v for k, v in kinds.items() if k in reason), ("other test", "other tests"))
            parts.append(label)
        counts = Counter(parts)
        out.append(f"Safe mode ({safety.get('environment_type', 'production')}): {safety['skipped']} test(s) were not run "
                   f"against the live site: " + ", ".join(f"{n} {k[0] if n == 1 else k[1]}" for k, n in counts.most_common()) + ".")
    blocked_login = [r for r in rows if r["bucket"] == "blocked" and r.get("category") in ("authentication", "session")]
    if blocked_login:
        out.append(f"Login and account flows: {len(blocked_login)} test(s) could not run (no test credentials or a CAPTCHA).")
    return out


# Report fields that hold text captured from the site during the run (as opposed to test definitions and ids).
CAPTURED_CONTENT_KEYS = frozenset({"actual", "page_text", "console_errors", "network_failures", "observations",
                                   "expected_vs_actual"})


GLOSSARY = [
    ("Test condition", "What is being verified, e.g. “Verify email format validation”. Several test cases usually cover one condition."),
    ("Test case", "A specific scenario with input data, steps and an expected result, e.g. “Invalid email: ali@ → shows ‘Invalid email format’”."),
    ("Check", "A single verification performed inside a test case (a message is shown, a URL is correct, no errors occurred, "
              "an accessibility rule passes…). A test case fails if any of its checks fail; all checks are still evaluated."),
    ("Passed", "The test ran and the application behaved as expected. A load-only pass only checked that the page loaded "
               "without errors."),
    ("Confirmed application defect", "A failure backed by direct evidence from its own check (expected vs actual, a "
                                     "first-party server or script error, an audit finding). Only these count against the site."),
    ("Needs review", "The test expected something discovery never observed, or the evidence does not decide between the site "
                     "and the test. A person decides; it does not count against the site."),
    ("Test issue", "The test itself was wrong (it could not operate its target, or its premise contradicted what was observed). "
                   "Fix the test; it does not count against the site."),
    ("Environment / noise", "The site refused or throttled the automated browser (rate limiting, bot protection), so the "
                            "test could not be evaluated. Background requests and scripts from analytics and third parties "
                            "are recorded but never fail a test."),
    ("Failed", "The test ran and the application did not behave as expected — a defect or a quality issue."),
    ("Blocked", "The test could not run to completion (e.g. login failed, environment unreachable, outside the approved scope)."),
    ("Not run (skipped)", "The test was intentionally not run: safe mode protects a live site from logins, security "
                          "probes and real submissions; also cancelled runs and destructive tests, which are off by default."),
    ("Severity", "Impact of a failure: Critical (release blocker), High (fix before release), Medium (fix soon), Low (minor)."),
    ("Priority (P0–P3)", "Importance of the tested behaviour: P0 business-critical … P3 nice-to-have."),
    ("Quality audit", "An automated industry-standard check (WCAG accessibility via axe-core, performance budget, SEO, "
                      "security headers, links, images, layout)."),
    ("Confidence", "How sure the platform is about a label or AI conclusion (0–100%). Low confidence = verify manually."),
    ("Inferred", "An expectation the AI assumed but could not observe directly; verify against requirements."),
    ("AI-inferred", "Content written by the AI analysis. Observed facts (results, evidence) are always shown separately."),
]
def methodology(run, rows: list[dict], executed_tests, all_attempts, per_failure: dict, run_analysis) -> list[str]:
    """What this run actually did (item 9): no claims about retries or AI that did not happen."""
    origins = Counter(t.origin for t in executed_tests)
    approvals = Counter(t.approval_mode or ("unknown" if t.approved_at else "") for t in executed_tests)
    retried = len(all_attempts) - len(rows)
    ai_concl = sum(1 for a in per_failure.values() if a.provider != "rules")
    rule_concl = sum(1 for a in per_failure.values() if a.provider == "rules")
    safety = run.config.get("safety") or {}
    design = (f"Test design: {origins.get('heuristic', 0)} test case(s) were generated by rules from the discovered pages "
              f"(standard audits and observed behaviour)")
    if origins.get("ai_generated"):
        design += f" and {origins['ai_generated']} were written by AI"
    if origins.get("ai_explored"):
        design += (f"; {origins['ai_explored']} came from guided exploration (built from observed steps, each kept only "
                   "after passing two replays)")
    if origins.get("manual") or origins.get("imported"):
        design += f", {origins.get('manual', 0) + origins.get('imported', 0)} by people"
    how = [f"{approvals['auto']} were auto-approved (approved by the platform after validation; no person reviewed them)"
           if approvals.get("auto") else "",
           f"{approvals['bulk']} were approved by a person in one bulk action" if approvals.get("bulk") else "",
           f"{approvals['individual']} were approved by a person individually" if approvals.get("individual") else ""]
    design += (". Every test was checked against what discovery observed and de-duplicated before it ran; "
               + "; ".join(h for h in how if h) + ".")
    execution = ("Execution: every test ran in a fresh, isolated browser session. Failures captured screenshots, page "
                 "snapshots, console and network logs. ")
    execution += (f"{retried} failed attempt(s) were retried; every attempt is kept." if retried else
                  "No test needed a retry in this run.")
    if safety.get("environment_type") == "production":
        execution += (f" The site is a live production site, so safe mode limited what tests may do; "
                      f"{safety.get('skipped', 0)} test(s) were not run for that reason.")
    if ai_concl and rule_concl:
        analysis = (f"Analysis: {rule_concl} failure conclusion(s) followed from the recorded evidence by fixed rules and "
                    f"{ai_concl} were explained by an AI model; AI conclusions are labelled.")
    elif ai_concl:
        analysis = f"Analysis: all {ai_concl} failure conclusion(s) were explained by an AI model and are labelled."
    elif rule_concl:
        analysis = ("Analysis: every failure conclusion in this report followed from the recorded evidence by fixed rules; "
                    "no AI interpretation was needed.")
    else:
        analysis = "Analysis: there were no failures to analyse."
    analysis += " Nothing in the analysis changes the recorded results."
    return [METHODOLOGY[0], design, execution, analysis]


METHODOLOGY = [
    "Discovery: an isolated browser crawled the application within the approved domain allowlist, recorded pages, "
    "interactive elements, forms and validation, and safely clicked non-destructive controls to learn dynamic behaviour "
    "(menus, dialogs, filters, carts).",
    "Test design: tests were generated by rules (standard audits and observed behaviour) and by AI, validated against the "
    "discovered application map, de-duplicated and approved before execution (individually or in bulk, as stated in the "
    "AI audit trail).",
    "Execution: every test ran in a fresh, isolated browser session. Failures captured screenshots, DOM snapshots, "
    "console and network logs and (where safe) Playwright traces. Transient failures were retried; all attempts are kept.",
    "Analysis: failures were classified by rules and explained by an AI model. AI conclusions are labelled and never "
    "modify the recorded results.",
]


def insights_area_name(category: str) -> str:
    key = area_of(category)
    return next(name for k, name, _, _ in AREAS if k == key)


def _quality_metrics(rows: list[dict]) -> dict:
    """Collect audit measurements (passed or failed) into per-area tables."""
    out: dict[str, list] = {"accessibility": [], "performance": [], "security": [], "seo": [], "links": [], "layout": []}
    for h in rows:
        d = h.get("audit") or {}
        t = d.get("type")
        page = h.get("url") or h.get("target_url")
        if t == "accessibility":
            out["accessibility"].append({"page": page, "counts": d.get("counts", {}), "violations": [
                {"id": v["id"], "impact": v["impact"], "help": v["help"], "count": v["count"], "wcag": ", ".join(v.get("tags", [])[:3]),
                 "example": (v.get("samples") or [{}])[0].get("target", ""), "url": v.get("helpUrl", "")} for v in d.get("violations", [])]})
        elif t == "performance":
            out["performance"].append({"page": page, "metrics": d.get("metrics", {}), "budget": d.get("budget", {}),
                                       "over_budget": d.get("over_budget", [])})
        elif t == "security":
            out["security"].append({"page": page, "headers": d.get("headers", {}), "required": d.get("required_issues", []),
                                    "recommendations": d.get("recommendations", [])})
        elif t == "seo":
            out["seo"].append({"page": page, "info": d.get("page", {}), "required": d.get("required_issues", []),
                               "recommendations": d.get("recommendations", [])})
        elif t == "links":
            out["links"].append({"page": page, "total": d.get("total_links"), "checked": d.get("checked"),
                                 "broken": d.get("broken", []), "malformed": d.get("malformed", []),
                                 "missing_anchors": d.get("missing_anchors", [])})
        elif t == "layout":
            out["layout"].append({"test": h["title"], "viewport": d.get("viewport_width"), "content_width": d.get("content_width"),
                                  "ok": h["status"] == "PASSED"})
    return out


def _thumbs(data: dict) -> dict[str, str]:
    """Inline failure screenshots (base64) for the PDF."""
    storage = get_storage()
    out: dict[str, str] = {}
    for f in data["observed_facts"]["failures"][:40]:
        shot = next((e for e in f["evidence"] if e["kind"] == "screenshot"), None)
        if not shot:
            continue
        try:
            from app.db.session import SessionLocal

            with SessionLocal() as db:
                art = db.get(EvidenceArtifact, shot["id"])
                if art and art.size_bytes < 4_000_000:
                    out[f["test_id"]] = "data:image/png;base64," + base64.b64encode(storage.get(art.object_key)).decode()
        except Exception as exc:
            logger.warning("thumbnail load failed: %s", exc)
    return out


def _fmt_dt(value: str | None) -> str:
    if not value:
        return "—"
    try:
        return datetime.fromisoformat(value).strftime("%Y-%m-%d %H:%M:%S UTC")
    except (TypeError, ValueError):
        return str(value)


AUDIENCES = ("full", "client")
_ORIGIN_LABELS = {"heuristic": "rule-based", "ai_generated": "AI-written", "ai_explored": "explored (AI-guided, replayed)",
                  "manual": "written by a person",
                  "imported": "imported", "api_spec": "from the API specification"}


def client_reason(reason: str) -> str:
    """Safe-mode and other internal reasons in plain words, without setting names (client mode)."""
    r = reason or ""
    if "allow_login_attempts" in r or "login attempt" in r:
        return "Not run on the live site: it would try to sign in."
    if "allow_security_probes" in r or "security probe" in r:
        return "Not run on the live site: it sends a security test input (script injection) to the site."
    if "configure a test email" in r or "test email" in r:
        return "Not run on the live site: it needs a dedicated test email address."
    if "allow_data_creation" in r or "create data" in r:
        return "Not run on the live site: it would create real data (a subscription, message or account)."
    if "limit reached" in r:
        return "Not run on the live site: the limit on form submissions per run was reached."
    r = re.sub(r"\s*;?\s*it needs opt-in", "", r)
    r = re.sub(r"\s*\((?:allow|max)_\w+\)", "", r)
    return r.replace("Safe mode: ", "Not run on the live site: ")


def render_html(data: dict, *, include_images: bool = True, audience: str = "full") -> str:
    """audience 'client' hides internal details (setting names, models and prompt versions, AI cost, earlier
    internal runs); 'full' is the complete version for the QA team."""
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=select_autoescape(["html"]))
    env.filters["dt"] = _fmt_dt
    env.filters["plain"] = client_reason
    env.filters["origin_label"] = lambda o: _ORIGIN_LABELS.get(o or "", (o or "").replace("_", " "))
    tpl = env.get_template("report.html")
    return tpl.render(r=data, thumbs=_thumbs(data) if include_images else {}, json=json, client=audience == "client")


async def _html_to_pdf(html: str, footer_label: str = "") -> bytes:
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True, args=["--disable-dev-shm-usage"])
        try:
            ctx = await browser.new_context(java_script_enabled=False, offline=True)
            page = await ctx.new_page()
            await page.set_content(html, wait_until="load")
            return await page.pdf(format="A4", print_background=True,
                                  margin={"top": "14mm", "bottom": "14mm", "left": "12mm", "right": "12mm"},
                                  display_header_footer=True, header_template="<div></div>",
                                  footer_template='<div style="font-size:7.5px;width:100%;padding:0 12mm;color:#777;display:flex;'
                                                  'justify-content:space-between;font-family:Helvetica,Arial,sans-serif">'
                                                  f'<span>Confidential · {footer_label}</span>'
                                                  '<span>Page <span class="pageNumber"></span> / <span class="totalPages"></span></span></div>')
        finally:
            await browser.close()


def render_pdf(data: dict, audience: str = "full") -> bytes:
    import html as _html

    es = data.get("executive_summary", {})
    label = _html.escape(f"{es.get('report_title') or es.get('project', '')} · QA report {es.get('run_id', '')}")
    return asyncio.run(_html_to_pdf(render_html(data, audience=audience), label))


def llm_usage(gens, run, executed_tests) -> dict:
    """Every AI call behind this report: this run's analysis and the generation jobs that produced its tests.
    Calls, cache hits, failures, tokens and estimated cost per stage; failed calls are listed (never hidden)."""
    gen_ids = {t.generation_id for t in executed_tests if t.generation_id}
    jobs = {g.job_id for g in gens if g.id in gen_ids and g.job_id}
    every = [g for g in gens if g.provider != "heuristic" and (g.run_id == run.id or (g.job_id and g.job_id in jobs))]
    # Calls the spend limit did not allow were never sent: listed separately, not counted as calls.
    stopped = [g for g in every if g.status == SKIPPED]
    relevant = [g for g in every if g.status != SKIPPED]
    stages: dict[str, dict] = {}
    for g in relevant:
        s = stages.setdefault(g.purpose, {"stage": g.purpose, "calls": 0, "cached": 0, "failed": 0, "tokens_in": 0,
                                          "tokens_out": 0, "cost_usd": 0.0, "cost_unknown": 0, "models": set()})
        s["calls"] += 1
        s["cached"] += int(bool(g.cached))
        s["failed"] += int(g.status == "failed")
        s["tokens_in"] += g.tokens_in or 0
        s["tokens_out"] += g.tokens_out or 0
        if g.cost_usd is None and g.status != "failed" and not g.cached:
            s["cost_unknown"] += 1
        s["cost_usd"] += g.cost_usd or 0.0
        if g.model:
            s["models"].add(g.model)
    rows = [{**s, "models": sorted(s["models"]), "cost_usd": round(s["cost_usd"], 4)} for s in stages.values()]
    failures = [{"stage": g.purpose, "model": g.model, "error": clip(g.error, 240),
                 "at": g.created_at.isoformat() if g.created_at else None} for g in relevant if g.status == "failed"]
    return {"stages": sorted(rows, key=lambda r: r["stage"]), "failures": failures,
            "total_calls": sum(r["calls"] for r in rows), "failed_calls": len(failures),
            "cached_calls": sum(r["cached"] for r in rows),
            "tokens": sum(r["tokens_in"] + r["tokens_out"] for r in rows),
            "cost_usd": round(sum(r["cost_usd"] for r in rows), 4),
            "cost_complete": all(r["cost_unknown"] == 0 for r in rows),
            "provider_cached_tokens": sum((g.output_summary or {}).get("provider_cached_tokens", 0) for g in relevant),
            "budget": budget_summary(run, stopped)}


def budget_summary(run, stopped) -> dict:
    """The run's AI spend limit and, when it stopped AI work, a plain statement of what was not done."""
    cfg = (run.config or {}).get("ai_budget") or {}
    by_stage: dict[str, int] = {}
    for g in stopped:
        by_stage[g.purpose] = by_stage.get(g.purpose, 0) + 1
    limit = cfg.get("limit_usd")
    message = ""
    if cfg.get("disabled"):
        return {"limit_usd": limit, "spent_usd": cfg.get("spent_usd"), "reached": False, "disabled": True,
                "stopped_calls": 0, "stopped_by_stage": {},
                "message": "AI was turned off for this run: every test and conclusion is rule-based."}
    if stopped:
        parts = ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in sorted(by_stage.items()))
        effects = []
        if "test_generation" in by_stage:
            effects.append("fewer AI-generated tests were written (the rule-based tests still ran)")
        if "failure_analysis" in by_stage:
            effects.append("failures that needed an AI review are marked “needs review”")
        if "run_analysis" in by_stage:
            effects.append("the overall assessment is rule-based")
        message = (f"AI spend limit reached{f' (${limit:.2f} per run)' if limit is not None else ''}: {len(stopped)} AI "
                   f"call(s) were not made ({parts}). As a result, {'; '.join(effects) or 'some AI work was not done'}. "
                   "The limit can be raised in the project settings.")
    return {"limit_usd": limit, "spent_usd": cfg.get("spent_usd"), "reached": bool(stopped), "stopped_calls": len(stopped),
            "stopped_by_stage": by_stage, "message": message}
