"""Run-to-run regression comparison. Wording is evidence-based: a test that fails then passes is
reported as "passed in a subsequent run", never as "fixed"."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AIAnalysis, TestResult, TestRun
from app.services.reports.summary import BLOCKED, DEFECT, ENVIRONMENT, NEEDS_REVIEW, PASSED, SKIPPED, TEST_ISSUE, \
    outcome_bucket


def final_results(db: Session, run_id: str) -> dict[str, TestResult]:
    """Final results by test key (plus the browser x screen-size profile when a run covers several)."""
    rows = db.scalars(select(TestResult).where(TestResult.run_id == run_id, TestResult.is_final.is_(True)))
    return {r.test_key + (f" [{r.profile}]" if r.profile else ""): r for r in rows}


def previous_run(db: Session, run: TestRun) -> TestRun | None:
    return db.scalars(
        select(TestRun).where(TestRun.project_id == run.project_id, TestRun.created_at < run.created_at,
                              TestRun.status.in_(["completed", "partial"]))
        .order_by(TestRun.created_at.desc()).limit(1)
    ).first()


def run_buckets(db: Session, run: TestRun) -> dict[str, str]:
    """test key -> outcome bucket, exactly as the run's own report counts it (summary.outcome_bucket)."""
    finals = final_results(db, run.id)
    analyses = {a.test_result_id: a for a in db.scalars(select(AIAnalysis).where(AIAnalysis.run_id == run.id,
                                                                              AIAnalysis.scope == "failure"))}
    out = {}
    for key, r in finals.items():
        a = analyses.get(r.id)
        out[key] = outcome_bucket({"status": r.status, "error_type": r.error_type,
                                   "ai": {"bucket": (a.details or {}).get("bucket", "")} if a else None})
    return out


def compare_runs(db: Session, base: TestRun, head: TestRun) -> dict:
    """Per test, how its outcome bucket changed. Only confirmed defects count as failures, as everywhere in the report."""
    a, b = run_buckets(db, base), run_buckets(db, head)
    fa, fb = final_results(db, base.id), final_results(db, head.id)
    summary = {"new_defects": 0, "still_defects": 0, "passed_after_defect": 0, "still_passing": 0,
               "unchanged_other": 0, "other_changes": 0, "new_tests": 0, "not_rerun": 0}
    rows = []
    for key in sorted(set(a) | set(b)):
        ba, bb = a.get(key), b.get(key)
        if ba is None:
            change = "new_tests"
        elif bb is None:
            change = "not_rerun"
        elif ba == DEFECT and bb == DEFECT:
            change = "still_defects"
        elif ba == DEFECT and bb == PASSED:
            change = "passed_after_defect"
        elif bb == DEFECT:
            change = "new_defects"
        elif ba == bb == PASSED:
            change = "still_passing"
        elif ba == bb:
            change = "unchanged_other"  # same outcome both times (e.g. still needs review, still skipped by safe mode)
        else:
            change = "other_changes"  # the outcome really changed (e.g. needs review -> test issue)
        summary[change] += 1
        rows.append({
            "test_id": key, "change": change,
            "base": {"bucket": ba, "status": fa[key].status, "version": fa[key].test_version} if ba else None,
            "head": {"bucket": bb, "status": fb[key].status, "version": fb[key].test_version} if bb else None,
            "version_changed": bool(ba and bb and fa[key].test_version != fb[key].test_version),
            "note": ("Passed in this run after a confirmed defect in the base run. This is evidence of changed behaviour, "
                     "not proof that the underlying defect is fixed.") if change == "passed_after_defect" else "",
        })
    return {"base_run": {"id": base.id, "run_key": base.run_key, "created_at": base.created_at.isoformat()},
            "head_run": {"id": head.id, "run_key": head.run_key, "created_at": head.created_at.isoformat()},
            "summary": summary, "tests": rows}


def run_trend(db: Session, project_id: str, limit: int = 10, current: TestRun | None = None) -> list[dict]:
    """Earlier runs and this one, counted in the report's outcome buckets. The run being reported is shown with its
    final status (it is still 'reporting' while the report is generated)."""
    runs = list(db.scalars(select(TestRun).where(TestRun.project_id == project_id).order_by(TestRun.created_at.desc())
                           .limit(limit)))[::-1]
    out = []
    for r in runs:
        buckets = list(run_buckets(db, r).values())
        status = r.status
        if current is not None and r.id == current.id and status in ("reporting", "analyzing", "normalizing"):
            status = (r.config or {}).get("final_status") or "completed"
        out.append({"run_key": r.run_key, "id": r.id, "status": status, "created_at": r.created_at.isoformat(),
                    "total": len(buckets), "passed": buckets.count(PASSED), "defects": buckets.count(DEFECT),
                    "needs_review": buckets.count(NEEDS_REVIEW), "test_issues": buckets.count(TEST_ISSUE),
                    "not_run": sum(buckets.count(x) for x in (BLOCKED, ENVIRONMENT, SKIPPED)),
                    "is_current": current is not None and r.id == current.id,
                    # raw execution statuses, for charts that show them
                    "failed": r.failed, "blocked": r.blocked, "skipped": r.skipped})
    return out
