"""Celery tasks: generic job runner (state machine + retry policy), webhooks, retention, maintenance."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select

from app.core.logging import correlation_id_var
from app.core.redaction import redact_text
from app.db.session import SessionLocal
from app.models import (
    AIGeneration,
    AuthSession,
    DiscoveryRun,
    Job,
    Organization,
    Project,
    Secret,
    TestRun,
)
from app.models.enums import TERMINAL_JOB_STATUSES, JobStatus, JobType
from app.services import jobs as jobsvc
from app.services.audit import audit
from app.services.storage import get_storage
from app.workers.celery_app import celery_app
from app.workers.handlers import HANDLERS, NonRetryableError, on_final_failure

logger = logging.getLogger(__name__)


@celery_app.task(name="app.workers.tasks.run_job", bind=True)
def run_job(self, job_id: str) -> dict:
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None:
            logger.warning("job %s not found", job_id)
            return {"status": "missing"}
        correlation_id_var.set(job.correlation_id)
        if JobStatus(job.status) in TERMINAL_JOB_STATUSES:
            return {"status": job.status}
        if job.cancel_requested and job.job_type not in (JobType.RESULT_NORMALIZATION.value, JobType.REPORT_GENERATION.value):
            jobsvc.transition(job, JobStatus.CANCELLED, "cancelled before execution", force=True)
            db.commit()
            if job.job_type == JobType.TEST_EXECUTION.value:
                # Still normalize/report so the run is closed out cleanly.
                on_final_failure(db, job, "cancelled")
            return {"status": "cancelled"}
        job.attempts += 1
        jobsvc.transition(job, JobStatus.RUNNING, f"attempt {job.attempts}", force=True)
        db.commit()
        logger.info("job start type=%s id=%s attempt=%s", job.job_type, job.id, job.attempts,
                    extra={"job_id": job.id, "job_type": job.job_type})
        handler = HANDLERS[job.job_type]
        try:
            output = handler(db, job)
            db.commit()
            db.refresh(job)
            job.output = output or {}
            final = JobStatus.CANCELLED if (job.cancel_requested and (output or {}).get("cancelled")) else JobStatus.SUCCEEDED
            jobsvc.transition(job, final, force=True)
            db.commit()
            logger.info("job done type=%s id=%s status=%s", job.job_type, job.id, final.value)
            return {"status": final.value}
        except NonRetryableError as exc:
            db.rollback()
            job = db.get(Job, job_id)
            job.error = redact_text(str(exc))[:4000]
            jobsvc.transition(job, JobStatus.FAILED, "non-retryable", force=True)
            audit(db, action="job.failed", org_id=job.org_id, project_id=job.project_id, entity_type="job", entity_id=job.id,
                  details={"type": job.job_type, "error": job.error[:300], "retryable": False})
            db.commit()
            on_final_failure(db, job, job.error)
            return {"status": "failed"}
        except Exception as exc:  # transient or unexpected: retry with exponential backoff
            logger.exception("job error type=%s id=%s", job_id, job_id)
            db.rollback()
            job = db.get(Job, job_id)
            job.error = redact_text(f"{type(exc).__name__}: {exc}")[:4000]
            if job.attempts < job.max_attempts and not job.cancel_requested:
                jobsvc.transition(job, JobStatus.RETRYING, job.error[:200], force=True)
                db.commit()
                delay = min(15 * (2 ** (job.attempts - 1)), 600)
                jobsvc.enqueue(db, job, countdown=delay)
                return {"status": "retrying", "in": delay}
            jobsvc.transition(job, JobStatus.FAILED, "max attempts reached", force=True)
            audit(db, action="job.failed", org_id=job.org_id, project_id=job.project_id, entity_type="job", entity_id=job.id,
                  details={"type": job.job_type, "error": job.error[:300], "attempts": job.attempts})
            db.commit()
            try:
                on_final_failure(db, job, job.error)
            except Exception:
                logger.exception("on_final_failure failed")
            return {"status": "failed"}


@celery_app.task(name="app.workers.tasks.deliver_webhook", bind=True, max_retries=4)
def deliver_webhook(self, webhook_id: str, event: str, body: dict) -> bool:
    from app.services.webhooks import deliver

    with SessionLocal() as db:
        ok = deliver(db, webhook_id, event, body, attempt=self.request.retries + 1)
    if not ok:
        raise self.retry(countdown=30 * (2 ** self.request.retries))
    return ok


@celery_app.task(name="app.workers.tasks.expire_auth_sessions")
def expire_auth_sessions() -> int:
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        expired = db.scalars(select(AuthSession).where(AuthSession.expires_at < now)).all()
        for s in expired:
            if s.secret_ref.startswith("local:"):
                db.execute(delete(Secret).where(Secret.id == s.secret_ref[6:]))
            db.delete(s)
        db.execute(delete(Secret).where(Secret.expires_at.is_not(None), Secret.expires_at < now))
        db.commit()
        return len(expired)


@celery_app.task(name="app.workers.tasks.retention_cleanup")
def retention_cleanup() -> dict:
    """Configurable data retention: delete runs/evidence/discovery data older than the retention window."""
    storage = get_storage()
    removed = {"runs": 0, "discovery_runs": 0, "objects": 0, "ai_generations": 0}
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        for org in db.scalars(select(Organization)).all():
            for project in db.scalars(select(Project).where(Project.org_id == org.id)).all():
                days = project.retention_days or org.retention_days
                cutoff = now - timedelta(days=days)
                for run in db.scalars(select(TestRun).where(TestRun.project_id == project.id, TestRun.created_at < cutoff,
                                                            TestRun.status.in_(["completed", "partial", "failed", "cancelled"]))).all():
                    removed["objects"] += storage.delete_prefix(f"projects/{project.id}/runs/{run.id}/")
                    db.delete(run)
                    removed["runs"] += 1
                latest = db.scalars(select(DiscoveryRun.id).where(DiscoveryRun.project_id == project.id)
                                    .order_by(DiscoveryRun.created_at.desc()).limit(1)).first()
                for dr in db.scalars(select(DiscoveryRun).where(DiscoveryRun.project_id == project.id,
                                                                DiscoveryRun.created_at < cutoff, DiscoveryRun.id != latest)).all():
                    removed["objects"] += storage.delete_prefix(f"projects/{project.id}/discovery/{dr.id}/")
                    db.delete(dr)
                    removed["discovery_runs"] += 1
                for g in db.scalars(select(AIGeneration).where(AIGeneration.project_id == project.id,
                                                               AIGeneration.created_at < cutoff)).all():
                    removed["objects"] += storage.delete_prefix(f"projects/{project.id}/ai/{g.id}/")
                    removed["ai_generations"] += 1
                db.commit()
            audit(db, action="retention.cleanup", org_id=org.id, details=removed)
            db.commit()
    return removed


def recover_interrupted_jobs(stale_seconds: int = 180) -> int:
    """Re-queue jobs left RUNNING by a worker that was stopped/restarted mid-job (runs when a worker starts)."""
    now = datetime.now(timezone.utc)
    n = 0
    with SessionLocal() as db:
        for job in db.scalars(select(Job).where(Job.status == JobStatus.RUNNING.value,
                                                Job.updated_at < now - timedelta(seconds=stale_seconds))).all():
            n += 1
            jobsvc.transition(job, JobStatus.RETRYING, "recovered after worker restart", force=True)
            db.commit()
            jobsvc.enqueue(db, job)
    if n:
        logger.warning("recovered %s interrupted job(s)", n)
    return n


@celery_app.task(name="app.workers.tasks.watchdog")
def watchdog() -> int:
    """Recover jobs whose worker vanished (no heartbeat): re-queue or fail them."""
    stale_after = timedelta(minutes=10)
    now = datetime.now(timezone.utc)
    n = 0
    with SessionLocal() as db:
        stuck = db.scalars(select(Job).where(Job.status.in_([JobStatus.RUNNING.value, JobStatus.CANCELLING.value]),
                                             Job.updated_at < now - stale_after)).all()
        for job in stuck:
            n += 1
            if job.attempts < job.max_attempts and not job.cancel_requested:
                jobsvc.transition(job, JobStatus.RETRYING, "watchdog: no heartbeat", force=True)
                db.commit()
                jobsvc.enqueue(db, job)
            else:
                jobsvc.transition(job, JobStatus.FAILED if not job.cancel_requested else JobStatus.CANCELLED,
                                  "watchdog: no heartbeat", force=True)
                db.commit()
                on_final_failure(db, job, "Job lost (no heartbeat)")
    return n
