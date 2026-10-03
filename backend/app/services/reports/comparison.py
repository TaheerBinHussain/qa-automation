"""Run-to-run regression comparison. Wording is evidence-based: a test that fails then passes is
reported as "passed in a subsequent run", never as "fixed"."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import TestResult, TestRun


def final_results(db: Session, run_id: str) -> dict[str, TestResult]:
    rows = db.scalars(select(TestResult).where(TestResult.run_id == run_id, TestResult.is_final.is_(True)))
    return {r.test_key: r for r in rows}


def previous_run(db: Session, run: TestRun) -> TestRun | None:
    return db.scalars(
        select(TestRun).where(TestRun.project_id == run.project_id, TestRun.created_at < run.created_at,
                              TestRun.status.in_(["completed", "partial"]))
        .order_by(TestRun.created_at.desc()).limit(1)
    ).first()


def compare_runs(db: Session, base: TestRun, head: TestRun) -> dict:
    a, b = final_results(db, base.id), final_results(db, head.id)
    bad = {"FAILED", "BLOCKED"}
    rows = []
    summary = {"new_failures": 0, "still_failing": 0, "passed_after_failure": 0, "still_passing": 0,
               "new_tests": 0, "not_rerun": 0, "status_changed": 0}
    for key in sorted(set(a) | set(b)):
        ra, rb = a.get(key), b.get(key)
        if ra is None:
            change = "new_test"
            summary["new_tests"] += 1
        elif rb is None:
            change = "not_rerun"
            summary["not_rerun"] += 1
        elif ra.status in bad and rb.status in bad:
            change = "still_failing"
            summary["still_failing"] += 1
        elif ra.status in bad and rb.status == "PASSED":
            change = "passed_after_failure"
            summary["passed_after_failure"] += 1
        elif ra.status == "PASSED" and rb.status in bad:
            change = "new_failure"
            summary["new_failures"] += 1
        elif ra.status == rb.status == "PASSED":
            change = "still_passing"
            summary["still_passing"] += 1
        else:
            change = "status_changed"
            summary["status_changed"] += 1
        rows.append({
            "test_id": key, "change": change,
            "base": {"status": ra.status, "version": ra.test_version, "error_type": ra.error_type} if ra else None,
            "head": {"status": rb.status, "version": rb.test_version, "error_type": rb.error_type} if rb else None,
            "version_changed": bool(ra and rb and ra.test_version != rb.test_version),
            "note": ("Passed in this run after failing in the base run. This is evidence of changed behaviour, "
                     "not proof that the underlying defect is fixed.") if change == "passed_after_failure" else "",
        })
    return {"base_run": {"id": base.id, "run_key": base.run_key, "created_at": base.created_at.isoformat()},
            "head_run": {"id": head.id, "run_key": head.run_key, "created_at": head.created_at.isoformat()},
            "summary": summary, "tests": rows}


def run_trend(db: Session, project_id: str, limit: int = 10) -> list[dict]:
    runs = db.scalars(select(TestRun).where(TestRun.project_id == project_id).order_by(TestRun.created_at.desc()).limit(limit))
    return [{"run_key": r.run_key, "id": r.id, "status": r.status, "created_at": r.created_at.isoformat(), "total": r.total,
             "passed": r.passed, "failed": r.failed, "blocked": r.blocked, "skipped": r.skipped} for r in runs][::-1]
