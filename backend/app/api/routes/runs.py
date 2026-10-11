"""Runs (start/cancel/resume/rerun/status/history/compare), results, evidence, AI analysis, reports, jobs."""
from __future__ import annotations

import json
from datetime import datetime

from pydantic import BaseModel, Field
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.api.deps import Principal, get_principal, load_project
from app.core.logging import correlation_id_var
from app.db.session import get_db
from app.models import (
    AIAnalysis,
    Environment,
    EvidenceArtifact,
    Job,
    Organization,
    Project,
    Recommendation,
    Report,
    StepResult,
    Target,
    TestCase,
    TestResult,
    TestRun,
)
from app.models.enums import JobType, Role
from app.schemas.api import (
    AnalysisOut,
    EvidenceOut,
    JobOut,
    RecommendationOut,
    ReportOut,
    RerunIn,
    ResultOut,
    RunIn,
    RunOut,
    StepResultOut,
)
from app.services import jobs as jobsvc
from app.services.audit import audit
from app.services.reports.comparison import compare_runs, previous_run, run_trend
from app.services.scope import Scope
from app.services.storage import get_storage
from app.services.test_cases import RUNNABLE_STATUSES
from app.services.usage import enforce_limit, plan_limits, record_usage

router = APIRouter(tags=["runs & results"])


BROWSERS = ("chromium", "firefox", "webkit")


def coverage_profiles(settings: dict, env) -> list[dict]:
    """Browser x screen-size profiles selected in the project's coverage settings (Part 6). One combination (the
    default) returns [] so the run behaves exactly as before."""
    cov = settings.get("coverage") or {}
    browsers = [b for b in (cov.get("browsers") or []) if b in BROWSERS] or [settings.get("browser") or env.browser]
    viewports = [v for v in (cov.get("viewports") or []) if v.get("width") and v.get("height")] or \
        [{"name": "desktop", "width": env.viewport_width, "height": env.viewport_height}]
    if len(browsers) * len(viewports) <= 1:
        return []
    return [{"key": f"{b}-{v['width']}x{v['height']}", "browser": b, "viewport": [v["width"], v["height"]],
             "label": f"{b.capitalize()} {v.get('name') or ''} {v['width']}x{v['height']}".replace("  ", " ")}
            for b in browsers for v in viewports][:9]


def _next_run_key(db: Session) -> str:
    n = db.execute(text("SELECT nextval('run_key_seq')")).scalar_one()
    return f"RUN-{datetime.utcnow().year}-{n:06d}"


def _create_run(db: Session, project: Project, p: Principal, tests: list[TestCase], *, env: Environment, target: Target,
                trigger: str, parent: TestRun | None = None, overrides: dict | None = None,
                pinned_versions: dict[str, str] | None = None) -> TestRun:
    org = db.get(Organization, project.org_id)
    enforce_limit(db, org, "runs")
    limits = plan_limits(org)
    if limits["tests_per_run"] >= 0 and len(tests) > limits["tests_per_run"]:
        raise HTTPException(402, f"Plan allows at most {limits['tests_per_run']} tests per run")
    if not tests:
        raise HTTPException(422, "No runnable tests selected (tests must be approved and enabled)")
    if not target.authorization_confirmed:
        raise HTTPException(409, "Testing authorization for this target has not been confirmed")
    sc = Scope(allowed_domains=target.allowed_domains)
    if not sc.is_url_allowed(env.base_url):
        raise HTTPException(422, f"Cannot start the run: {sc.explain(env.base_url) or 'the environment URL is not allowed'}")
    s = {**project.settings, **{k: v for k, v in (overrides or {}).items() if v is not None}}
    s["workers"] = min(int(s.get("workers", 2)), limits["max_workers"])
    profiles = coverage_profiles(s, env)
    planned = [{"test_case_id": t.id, "test_key": t.test_key,
                "version_id": (pinned_versions or {}).get(t.id) or t.current_version_id,
                "requires_auth": t.requires_auth} for t in tests]
    run = TestRun(
        project_id=project.id, run_key=_next_run_key(db), environment_id=env.id, target_id=target.id, status="queued",
        trigger=trigger, parent_run_id=parent.id if parent else None, total=len(tests) * max(1, len(profiles)),
        created_by=p.user_id,
        correlation_id=correlation_id_var.get() or "",
        config={"tests": planned, "base_url": env.base_url, "browser": s.get("browser") or env.browser,
                "viewport": f"{env.viewport_width}x{env.viewport_height}", "viewport_tuple": [env.viewport_width, env.viewport_height],
                "workers": s["workers"], "retries": s.get("retries", 1), "retry_on": s.get("retry_on", ["Timeout", "Environment"]),
                "step_timeout_ms": s.get("step_timeout_ms", 10000), "test_timeout_ms": s.get("test_timeout_ms", 120000),
                "navigation_timeout_ms": s.get("navigation_timeout_ms", 30000),
                "screenshot_every_step": s.get("screenshot_every_step", False), "trace_on_failure": s.get("trace_on_failure", True),
                "video_enabled": s.get("video_enabled", False), "allow_destructive": s.get("allow_destructive", False),
                "auto_analyze": s.get("auto_analyze", True), "auto_report": s.get("auto_report", True),
                "origin_rules": s.get("origin_rules") or {},
                "overlays": s.get("overlays") or {},
                "environment_type": s.get("environment_type") or "production", "safe_mode": s.get("safe_mode") or {},
                "session_spacing_ms": s.get("session_spacing_ms", 1500),
                "user_agent_suffix": s.get("user_agent_suffix", ""), "locale": s.get("locale", "en-US"),
                "adapter": "playwright", "parent_run_key": parent.run_key if parent else None,
                "profiles": profiles, "coverage": s.get("coverage") or {}},
    )
    db.add(run)
    db.flush()
    record_usage(db, org.id, "run", 1, project_id=project.id, run_id=run.id)
    job = jobsvc.create_job(db, JobType.TEST_EXECUTION, org_id=org.id, project_id=project.id, run_id=run.id,
                            correlation_id=run.correlation_id or None, created_by=p.user_id, input={"run_id": run.id})
    run.correlation_id = job.correlation_id
    audit(db, action="run.started", actor=p.actor(), org_id=org.id, project_id=project.id, entity_type="test_run",
          entity_id=run.id, details={"run_key": run.run_key, "tests": len(tests), "trigger": trigger,
                                     "parent": parent.run_key if parent else None})
    jobsvc.enqueue(db, job)
    from app.services.webhooks import emit

    emit(db, org.id, project.id, "run.started", {"run_id": run.id, "run_key": run.run_key, "tests": len(tests)})
    return run


def _env_target(db: Session, project: Project, env_id: str | None) -> tuple[Environment, Target]:
    env = db.get(Environment, env_id) if env_id else db.scalars(
        select(Environment).where(Environment.project_id == project.id).order_by(Environment.is_default.desc(),
                                                                                 Environment.created_at)).first()
    if not env or env.project_id != project.id:
        raise HTTPException(422, "Configure an environment first")
    target = db.scalars(select(Target).where(Target.project_id == project.id, Target.environment_id == env.id)
                        .order_by(Target.created_at)).first() or db.scalars(
        select(Target).where(Target.project_id == project.id).order_by(Target.created_at)).first()
    if not target:
        raise HTTPException(422, "Configure a target URL and scope first")
    return env, target


@router.post("/projects/{project_id}/runs", response_model=RunOut, status_code=202)
def start_run(project_id: str, body: RunIn, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    project = load_project(db, project_id, p, Role.EDITOR)
    env, target = _env_target(db, project, body.environment_id)
    q = select(TestCase).where(TestCase.project_id == project.id, TestCase.deleted_at.is_(None),
                               TestCase.status.in_(RUNNABLE_STATUSES))
    if body.test_case_ids:
        q = q.where(TestCase.id.in_(body.test_case_ids))
    tests = [t for t in db.scalars(q.order_by(TestCase.priority, TestCase.test_key))
             if t.is_enabled or (body.include_destructive and t.is_destructive)]
    if body.include_destructive and any(t.is_destructive for t in tests):
        load_project(db, project_id, p, Role.ADMIN)  # destructive execution requires admin
    overrides = body.model_dump(exclude={"environment_id", "test_case_ids", "include_destructive"})
    if body.include_destructive:
        overrides["allow_destructive"] = True
    return _create_run(db, project, p, tests, env=env, target=target, trigger="api" if p.api_key_id else "manual",
                       overrides=overrides)


@router.get("/projects/{project_id}/runs", response_model=list[RunOut])
def run_history(project_id: str, limit: int = Query(50, le=500), offset: int = 0, p: Principal = Depends(get_principal),
                db: Session = Depends(get_db)):
    project = load_project(db, project_id, p)
    return db.scalars(select(TestRun).where(TestRun.project_id == project.id).order_by(TestRun.created_at.desc())
                      .offset(offset).limit(limit)).all()


@router.get("/projects/{project_id}/runs/trend")
def trend(project_id: str, limit: int = Query(20, le=100), p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    project = load_project(db, project_id, p)
    return run_trend(db, project.id, limit)


def _run(db: Session, run_id: str, p: Principal, role: Role = Role.VIEWER) -> TestRun:
    run = db.get(TestRun, run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    load_project(db, run.project_id, p, role)
    return run


@router.get("/runs/{run_id}", response_model=RunOut)
def get_run(run_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    return _run(db, run_id, p)


@router.get("/runs/{run_id}/progress")
def run_progress(run_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Lightweight live-progress endpoint for long-running jobs (polled by the dashboard)."""
    run = _run(db, run_id, p)
    jobs = db.scalars(select(Job).where(Job.run_id == run.id).order_by(Job.created_at)).all()
    return {"run": RunOut.model_validate(run).model_dump(),
            "pct": int(100 * run.completed / max(1, run.total)),
            "jobs": [{"id": j.id, "type": j.job_type, "status": j.status, "progress": j.progress,
                      "message": j.progress_message, "attempts": j.attempts, "error": j.error[:300]} for j in jobs]}


@router.get("/runs/{run_id}/insights")
def run_insights(run_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Quality score, release verdict, results by quality area, plain-language key findings and audit metrics."""
    from app.services.reports.builder import build_report_data

    run = _run(db, run_id, p)
    if run.status in ("queued", "running"):
        return {"available": False, "reason": "Insights are available once execution finishes"}
    data = build_report_data(db, run)
    return {"available": True, **data["overview"], "quality_metrics": data["quality_metrics"],
            "result_summary": data["result_summary"]}


@router.post("/runs/{run_id}/cancel", response_model=RunOut)
def cancel_run(run_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    run = _run(db, run_id, p, Role.EDITOR)
    if run.status in ("completed", "partial", "failed", "cancelled"):
        raise HTTPException(409, f"Run already {run.status}")
    run.cancel_requested = True
    if run.status not in ("normalizing", "analyzing", "reporting"):
        run.status = "cancelling"
    for job in db.scalars(select(Job).where(Job.run_id == run.id, Job.job_type == JobType.TEST_EXECUTION.value)):
        jobsvc.request_cancel(db, job)
    audit(db, action="run.cancel_requested", actor=p.actor(), org_id=p.org_id, project_id=run.project_id,
          entity_type="test_run", entity_id=run.id)
    db.commit()
    # If execution had not started, close out the run via normalization (safe, idempotent).
    exec_jobs = db.scalars(select(Job).where(Job.run_id == run.id, Job.job_type == JobType.TEST_EXECUTION.value)).all()
    if exec_jobs and all(j.status == "CANCELLED" for j in exec_jobs) and not db.scalars(
            select(Job).where(Job.run_id == run.id, Job.job_type == JobType.RESULT_NORMALIZATION.value)).first():
        jobsvc.create_and_enqueue(db, JobType.RESULT_NORMALIZATION, org_id=p.org_id, project_id=run.project_id,
                                  run_id=run.id, input={"run_id": run.id}, correlation_id=run.correlation_id,
                                  idempotency_key=f"{run.id}:cancel-normalize")
    return run


@router.post("/runs/{run_id}/resume", response_model=RunOut, status_code=202)
def resume_run(run_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Resume/retry a run: executes only tests without a final result; completed results are untouched.
    Tests skipped because of cancellation are re-executed as new attempts (the skipped record is kept)."""
    run = _run(db, run_id, p, Role.EDITOR)
    active = db.scalars(select(Job).where(Job.run_id == run.id, Job.status.in_(["PENDING", "QUEUED", "RUNNING", "RETRYING",
                                                                               "CANCELLING"]))).first()
    if active:
        raise HTTPException(409, "Run still has active jobs")
    cancelled_skips = db.scalars(select(TestResult).where(TestResult.run_id == run.id, TestResult.is_final.is_(True),
                                                          TestResult.status == "SKIPPED",
                                                          TestResult.error_message.like("Run cancelled%"))).all()
    for r in cancelled_skips:
        r.is_final = False  # superseded (permitted by the immutability trigger: only is_final may change)
    run.cancel_requested = False
    run.status = "queued"
    run.error = ""
    run.finished_at = None
    run.config = {k: v for k, v in run.config.items() if k != "final_status"}
    run.completed = run.completed - len(cancelled_skips)
    run.skipped = max(0, run.skipped - len(cancelled_skips))
    job = jobsvc.create_job(db, JobType.TEST_EXECUTION, org_id=p.org_id, project_id=run.project_id, run_id=run.id,
                            correlation_id=run.correlation_id, created_by=p.user_id, input={"run_id": run.id, "resume": True})
    audit(db, action="run.resumed", actor=p.actor(), org_id=p.org_id, project_id=run.project_id, entity_type="test_run",
          entity_id=run.id, details={"requeued_cancelled": len(cancelled_skips)})
    jobsvc.enqueue(db, job)
    return run


@router.post("/runs/{run_id}/rerun", response_model=RunOut, status_code=202)
def rerun(run_id: str, body: RerunIn, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Re-run the suite after fixes: failed tests only, a selection (e.g. a single failed test), or everything."""
    parent = _run(db, run_id, p, Role.EDITOR)
    project = db.get(Project, parent.project_id)
    finals = db.scalars(select(TestResult).where(TestResult.run_id == parent.id, TestResult.is_final.is_(True))).all()
    if body.mode == "failed":
        ids = [r.test_case_id for r in finals if r.status in ("FAILED", "BLOCKED", "ENVIRONMENT")]
    elif body.mode == "selected":
        if not body.test_case_ids:
            raise HTTPException(422, "test_case_ids required for mode=selected")
        ids = body.test_case_ids
    else:
        ids = [r.test_case_id for r in finals]
    tests = db.scalars(select(TestCase).where(TestCase.project_id == project.id, TestCase.id.in_(ids),
                                              TestCase.deleted_at.is_(None))).all()
    pinned = None
    if not body.use_latest_versions:
        pinned = {r.test_case_id: r.test_case_version_id for r in finals}
    env = db.get(Environment, parent.environment_id)
    target = db.get(Target, parent.target_id)
    overrides = {"allow_destructive": parent.config.get("allow_destructive", False)}
    return _create_run(db, project, p, list(tests), env=env, target=target, trigger="rerun", parent=parent,
                       overrides=overrides, pinned_versions=pinned)


@router.get("/runs/{run_id}/compare")
def compare(run_id: str, base_run_id: str | None = None, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    head = _run(db, run_id, p)
    base = _run(db, base_run_id, p) if base_run_id else (db.get(TestRun, head.parent_run_id) if head.parent_run_id
                                                        else previous_run(db, head))
    if not base:
        raise HTTPException(404, "No run to compare with")
    if base.project_id != head.project_id:
        raise HTTPException(422, "Runs belong to different projects")
    return compare_runs(db, base, head)


@router.get("/runs/{run_id}/results", response_model=list[ResultOut])
def run_results(run_id: str, include_attempts: bool = False, status: str | None = None,
                p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    run = _run(db, run_id, p)
    q = select(TestResult).where(TestResult.run_id == run.id)
    if not include_attempts:
        q = q.where(TestResult.is_final.is_(True))
    if status:
        q = q.where(TestResult.status == status.upper())
    return db.scalars(q.order_by(TestResult.test_key, TestResult.attempt)).all()


class ReviewIn(BaseModel):
    decision: Literal["defect", "test_issue"]
    note: str = Field(default="", max_length=2000)


@router.get("/runs/{run_id}/outcomes")
def run_outcomes(run_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Final results in the report's outcome categories (passed, confirmed defect, needs review, test issue, ...),
    with the platform's reason and any decision a person recorded."""
    from app.models import ResultReview, TestCase, User
    from app.services.reports.summary import outcome_bucket

    run = _run(db, run_id, p)
    finals = list(db.scalars(select(TestResult).where(TestResult.run_id == run.id, TestResult.is_final.is_(True))
                             .order_by(TestResult.test_key, TestResult.profile)))
    analyses = {a.test_result_id: a for a in db.scalars(select(AIAnalysis).where(AIAnalysis.run_id == run.id,
                                                                                 AIAnalysis.scope == "failure"))}
    reviews = {r.test_result_id: r for r in db.scalars(select(ResultReview).where(ResultReview.run_id == run.id))}
    titles = dict(db.execute(select(TestCase.id, TestCase.title).where(
        TestCase.id.in_({r.test_case_id for r in finals} or {""}))).all())
    users = dict(db.execute(select(User.id, User.email).where(
        User.id.in_({r.decided_by for r in reviews.values() if r.decided_by} or {""}))).all())
    out = []
    for r in finals:
        a, rv = analyses.get(r.id), reviews.get(r.id)
        review = {"decision": rv.decision, "note": rv.note, "by": users.get(rv.decided_by, ""),
                  "at": rv.created_at.isoformat()} if rv else None
        verification = (r.environment or {}).get("verification")  # the same rule as the report: verified or not
        platform_bucket = outcome_bucket({"status": r.status, "error_type": r.error_type, "verification": verification,
                                          "ai": {"bucket": (a.details or {}).get("bucket", "")} if a else None})
        out.append({"result_id": r.id, "test_key": r.test_key, "profile": r.profile, "title": titles.get(r.test_case_id, ""),
                    "status": r.status, "platform_bucket": platform_bucket,
                    "bucket": outcome_bucket({"status": r.status, "error_type": r.error_type, "review": review,
                                              "verification": verification,
                                              "ai": {"bucket": (a.details or {}).get("bucket", "")} if a else None}),
                    "reason": (a.root_cause_hypothesis if a else r.error_message)[:600], "review": review})
    return out


@router.post("/results/{result_id}/review")
def review_result(result_id: str, body: ReviewIn, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Record a person's decision on a result the platform marked "needs review". Regenerate the report to include it."""
    from app.models import ResultReview
    from app.services.reports.summary import NEEDS_REVIEW, outcome_bucket

    r = db.get(TestResult, result_id)
    if not r:
        raise HTTPException(404, "Result not found")
    run = _run(db, r.run_id, p, Role.EDITOR)
    a = db.scalars(select(AIAnalysis).where(AIAnalysis.test_result_id == r.id, AIAnalysis.scope == "failure")
                   .order_by(AIAnalysis.created_at.desc())).first()
    bucket = outcome_bucket({"status": r.status, "error_type": r.error_type,
                             "ai": {"bucket": (a.details or {}).get("bucket", "")} if a else None})
    if bucket != NEEDS_REVIEW:
        raise HTTPException(409, f"Only results that need review take a decision (this one is: {bucket.replace('_', ' ')})")
    rv = db.scalars(select(ResultReview).where(ResultReview.test_result_id == r.id)).first()
    if rv is None:
        rv = ResultReview(run_id=run.id, test_result_id=r.id, decision=body.decision)
        db.add(rv)
    rv.decision, rv.note, rv.decided_by = body.decision, body.note, p.user_id
    audit(db, action="result.reviewed", actor=p.actor(), org_id=p.org_id, project_id=run.project_id,
          entity_type="test_result", entity_id=r.id, details={"decision": body.decision, "test": r.test_key})
    db.commit()
    return {"result_id": r.id, "decision": rv.decision, "note": rv.note}


@router.delete("/results/{result_id}/review", status_code=204)
def undo_review(result_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    from app.models import ResultReview

    r = db.get(TestResult, result_id)
    if not r:
        raise HTTPException(404, "Result not found")
    run = _run(db, r.run_id, p, Role.EDITOR)
    rv = db.scalars(select(ResultReview).where(ResultReview.test_result_id == r.id)).first()
    if rv:
        db.delete(rv)
        audit(db, action="result.review_undone", actor=p.actor(), org_id=p.org_id, project_id=run.project_id,
              entity_type="test_result", entity_id=r.id, details={"test": r.test_key})
        db.commit()
    return Response(status_code=204)


@router.get("/results/{result_id}")
def result_detail(result_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    r = db.get(TestResult, result_id)
    if not r:
        raise HTTPException(404, "Result not found")
    _run(db, r.run_id, p)
    tc = db.get(TestCase, r.test_case_id)
    steps = db.scalars(select(StepResult).where(StepResult.test_result_id == r.id).order_by(StepResult.step_index)).all()
    ev = db.scalars(select(EvidenceArtifact).where(EvidenceArtifact.test_result_id == r.id).order_by(EvidenceArtifact.created_at)).all()
    analyses = db.scalars(select(AIAnalysis).where(AIAnalysis.test_result_id == r.id).order_by(AIAnalysis.created_at.desc())).all()
    attempts = db.scalars(select(TestResult).where(TestResult.run_id == r.run_id, TestResult.test_case_id == r.test_case_id)
                          .order_by(TestResult.attempt)).all()
    from app.models import TestCaseVersion

    v = db.get(TestCaseVersion, r.test_case_version_id)
    return {
        "observed": ResultOut.model_validate(r).model_dump(),
        "steps": [StepResultOut.model_validate(s).model_dump() for s in steps],
        "evidence": [EvidenceOut.model_validate(e).model_dump() for e in ev],
        "test_case": {"id": tc.id, "test_key": tc.test_key, "title": tc.title, "test_condition": tc.test_condition, "category": tc.category, "priority": tc.priority,
                      "origin": tc.origin, "current_version": tc.current_version},
        "executed_version": {"id": v.id, "version": v.version, "snapshot": v.snapshot} if v else None,
        "attempts": [{"id": a.id, "attempt": a.attempt, "status": a.status, "is_final": a.is_final, "error_type": a.error_type,
                      "error_message": a.error_message[:300]} for a in attempts],
        "ai_analysis": [AnalysisOut.model_validate(a).model_dump() for a in analyses],
    }


def _evidence(db: Session, evidence_id: str, p: Principal) -> EvidenceArtifact:
    e = db.get(EvidenceArtifact, evidence_id)
    if not e:
        raise HTTPException(404, "Evidence not found")
    load_project(db, e.project_id, p)
    return e


@router.get("/evidence/{evidence_id}", response_model=EvidenceOut)
def evidence_meta(evidence_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    return _evidence(db, evidence_id, p)


@router.get("/evidence/{evidence_id}/download")
def evidence_download(evidence_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    e = _evidence(db, evidence_id, p)
    try:
        data = get_storage().get(e.object_key)
    except Exception:
        raise HTTPException(410, "Evidence object is no longer available (retention policy or storage error)")
    ext = e.object_key.rsplit(".", 1)[-1]
    inline = e.content_type.startswith("image/") or e.content_type == "application/json"
    return Response(content=data, media_type=e.content_type, headers={
        "Content-Disposition": f'{"inline" if inline else "attachment"}; filename="{e.kind}-{e.id[:8]}.{ext}"',
        "Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"})


@router.get("/runs/{run_id}/evidence", response_model=list[EvidenceOut])
def run_evidence(run_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    run = _run(db, run_id, p)
    return db.scalars(select(EvidenceArtifact).where(EvidenceArtifact.run_id == run.id).order_by(EvidenceArtifact.created_at)).all()


# ------------------------------------------------------------------ AI analysis
@router.post("/runs/{run_id}/analyze", response_model=JobOut, status_code=202)
def analyze_run_ep(run_id: str, force: bool = False, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    run = _run(db, run_id, p, Role.EDITOR)
    job = jobsvc.create_job(db, JobType.FAILURE_ANALYSIS, org_id=p.org_id, project_id=run.project_id, run_id=run.id,
                            correlation_id=run.correlation_id, created_by=p.user_id,
                            input={"run_id": run.id, "force": force, "chain_report": False})
    audit(db, action="analysis.requested", actor=p.actor(), org_id=p.org_id, project_id=run.project_id,
          entity_type="test_run", entity_id=run.id)
    jobsvc.enqueue(db, job)
    return job


@router.post("/results/{result_id}/analyze", response_model=JobOut, status_code=202)
def analyze_failure_ep(result_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    r = db.get(TestResult, result_id)
    if not r:
        raise HTTPException(404, "Result not found")
    run = _run(db, r.run_id, p, Role.EDITOR)
    if r.status not in ("FAILED", "BLOCKED", "ENVIRONMENT"):
        raise HTTPException(422, "Only failed or blocked results can be analyzed")
    job = jobsvc.create_job(db, JobType.FAILURE_ANALYSIS, org_id=p.org_id, project_id=run.project_id, run_id=run.id,
                            correlation_id=run.correlation_id, created_by=p.user_id,
                            input={"run_id": run.id, "test_result_ids": [r.id], "force": True, "chain_report": False})
    audit(db, action="analysis.requested", actor=p.actor(), org_id=p.org_id, project_id=run.project_id,
          entity_type="test_result", entity_id=r.id)
    jobsvc.enqueue(db, job)
    return job


@router.get("/runs/{run_id}/analysis", response_model=list[AnalysisOut])
def get_analysis(run_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    run = _run(db, run_id, p)
    return db.scalars(select(AIAnalysis).where(AIAnalysis.run_id == run.id).order_by(AIAnalysis.created_at.desc())).all()


@router.get("/runs/{run_id}/recommendations", response_model=list[RecommendationOut])
def get_recommendations(run_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    run = _run(db, run_id, p)
    return db.scalars(select(Recommendation).where(Recommendation.run_id == run.id).order_by(Recommendation.created_at)).all()


# ------------------------------------------------------------------ reports
def _report_out(r: Report) -> dict:
    return ReportOut.model_validate(r).model_dump() | {"has_pdf": bool(r.pdf_key), "has_client_pdf": bool((r.summary or {}).get("client_pdf_key")), "has_json": bool(r.json_key)}


@router.post("/runs/{run_id}/reports", response_model=JobOut, status_code=202)
def generate_report(run_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    run = _run(db, run_id, p, Role.EDITOR)
    job = jobsvc.create_job(db, JobType.REPORT_GENERATION, org_id=p.org_id, project_id=run.project_id, run_id=run.id,
                            correlation_id=run.correlation_id, created_by=p.user_id, input={"run_id": run.id})
    audit(db, action="report.requested", actor=p.actor(), org_id=p.org_id, project_id=run.project_id,
          entity_type="test_run", entity_id=run.id)
    jobsvc.enqueue(db, job)
    return job


@router.get("/runs/{run_id}/reports")
def run_reports(run_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    run = _run(db, run_id, p)
    return [_report_out(r) for r in db.scalars(select(Report).where(Report.run_id == run.id).order_by(Report.version.desc()))]


@router.get("/projects/{project_id}/reports")
def project_reports(project_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    project = load_project(db, project_id, p)
    rows = db.execute(select(Report, TestRun.run_key).join(TestRun, TestRun.id == Report.run_id)
                      .where(Report.project_id == project.id).order_by(Report.created_at.desc()).limit(200)).all()
    return [_report_out(r) | {"run_key": k} for r, k in rows]


@router.get("/reports/{report_id}")
def get_report(report_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    r = db.get(Report, report_id)
    if not r:
        raise HTTPException(404, "Report not found")
    load_project(db, r.project_id, p)
    out = _report_out(r)
    if r.json_key:
        out["content"] = json.loads(get_storage().get(r.json_key))
    return out


@router.get("/reports/{report_id}/download")
def download_report(report_id: str, format: str = Query("pdf", pattern="^(pdf|json)$"),
                    audience: str = Query("full", pattern="^(full|client)$"), p: Principal = Depends(get_principal),
                    db: Session = Depends(get_db)):
    r = db.get(Report, report_id)
    if not r:
        raise HTTPException(404, "Report not found")
    load_project(db, r.project_id, p)
    key = r.pdf_key if format == "pdf" else r.json_key
    if format == "pdf" and audience == "client":
        key = (r.summary or {}).get("client_pdf_key", "")
    elif format == "json" and audience == "client":
        raise HTTPException(400, "The client version is available as PDF only")
    if not key:
        raise HTTPException(404, f"{format.upper()} not available for this report" + (f": {r.error}" if r.error else ""))
    run = db.get(TestRun, r.run_id)
    audit(db, action="report.exported", actor=p.actor(), org_id=p.org_id, project_id=r.project_id, entity_type="report",
          entity_id=r.id, details={"format": format, "audience": audience})
    db.commit()
    return Response(content=get_storage().get(key), media_type="application/pdf" if format == "pdf" else "application/json",
                    headers={"Content-Disposition": f'attachment; filename="qa-report-{run.run_key}-v{r.version}'
                                                        f'{"-client" if audience == "client" else ""}.{format}"'})


# ------------------------------------------------------------------ jobs
@router.get("/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    job = db.get(Job, job_id)
    if not job or job.org_id != p.org_id:
        raise HTTPException(404, "Job not found")
    if job.project_id:
        load_project(db, job.project_id, p)
    return job


@router.get("/projects/{project_id}/jobs", response_model=list[JobOut])
def project_jobs(project_id: str, limit: int = Query(50, le=500), p: Principal = Depends(get_principal),
                 db: Session = Depends(get_db)):
    project = load_project(db, project_id, p)
    return db.scalars(select(Job).where(Job.project_id == project.id).order_by(Job.created_at.desc()).limit(limit)).all()


@router.post("/jobs/{job_id}/cancel", response_model=JobOut)
def cancel_job(job_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    job = get_job(job_id, p, db)
    if job.project_id:
        load_project(db, job.project_id, p, Role.EDITOR)
    jobsvc.request_cancel(db, job)
    audit(db, action="job.cancel_requested", actor=p.actor(), org_id=p.org_id, project_id=job.project_id,
          entity_type="job", entity_id=job.id)
    db.commit()
    return job


@router.post("/jobs/{job_id}/retry", response_model=JobOut)
def retry_job(job_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    job = get_job(job_id, p, db)
    if job.project_id:
        load_project(db, job.project_id, p, Role.EDITOR)
    if job.status not in ("FAILED", "CANCELLED"):
        raise HTTPException(409, "Only failed or cancelled jobs can be retried")
    job.cancel_requested = False
    job.attempts = 0
    job.error = ""
    audit(db, action="job.retried", actor=p.actor(), org_id=p.org_id, project_id=job.project_id, entity_type="job",
          entity_id=job.id)
    jobsvc.enqueue(db, job)
    return job
