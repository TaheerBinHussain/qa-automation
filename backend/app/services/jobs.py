"""Job / workflow manager (spec §17).

Each job has a status state machine, a retry policy, a correlation ID shared across the
pipeline, and an optional idempotency key so duplicate submissions do not create duplicate work.
Nothing heavy runs inside HTTP requests: the API only creates and enqueues jobs.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.logging import correlation_id_var
from app.db.session import SessionLocal
from app.models import Job
from app.models.enums import JOB_TRANSITIONS, TERMINAL_JOB_STATUSES, JobStatus, JobType

logger = logging.getLogger(__name__)

DEFAULT_MAX_ATTEMPTS = {
    JobType.DISCOVERY: 2, JobType.TEST_GENERATION: 3, JobType.TEST_VALIDATION: 3, JobType.TEST_EXECUTION: 3,
    JobType.RESULT_NORMALIZATION: 5, JobType.FAILURE_ANALYSIS: 3, JobType.REPORT_GENERATION: 5,
    JobType.REQUIREMENT_PROCESSING: 3, JobType.RETENTION_CLEANUP: 3,
}
QUEUE_FOR = {JobType.TEST_EXECUTION: "execution", JobType.DISCOVERY: "execution"}


class InvalidTransition(Exception):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def create_job(
    db: Session,
    job_type: JobType,
    *,
    org_id: str | None,
    project_id: str | None,
    input: dict[str, Any] | None = None,
    correlation_id: str | None = None,
    idempotency_key: str | None = None,
    parent_job_id: str | None = None,
    run_id: str | None = None,
    discovery_run_id: str | None = None,
    created_by: str | None = None,
) -> Job:
    if idempotency_key:
        existing = db.scalars(select(Job).where(Job.idempotency_key == idempotency_key)).first()
        if existing:
            return existing
    job = Job(
        org_id=org_id, project_id=project_id, job_type=job_type.value, status=JobStatus.PENDING.value,
        correlation_id=correlation_id or correlation_id_var.get() or uuid.uuid4().hex,
        idempotency_key=idempotency_key, max_attempts=DEFAULT_MAX_ATTEMPTS.get(job_type, 3), input=input or {},
        parent_job_id=parent_job_id, run_id=run_id, discovery_run_id=discovery_run_id, created_by=created_by,
        history=[{"status": JobStatus.PENDING.value, "at": _now().isoformat()}],
    )
    db.add(job)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        existing = db.scalars(select(Job).where(Job.idempotency_key == idempotency_key)).first()
        if existing:
            return existing
        raise
    return job


def transition(job: Job, new: JobStatus, message: str = "", *, force: bool = False) -> None:
    cur = JobStatus(job.status)
    if cur == new:
        return
    if not force and new not in JOB_TRANSITIONS[cur]:
        raise InvalidTransition(f"{job.job_type} {job.id}: {cur.value} -> {new.value} not allowed")
    job.status = new.value
    job.history = list(job.history or []) + [{"status": new.value, "at": _now().isoformat(), "message": message[:300]}]
    if new == JobStatus.QUEUED:
        job.queued_at = _now()
    elif new == JobStatus.RUNNING:
        job.started_at = job.started_at or _now()
    elif new in TERMINAL_JOB_STATUSES:
        job.finished_at = _now()
        if new == JobStatus.SUCCEEDED:
            job.progress = 100


def enqueue(db: Session, job: Job, *, countdown: int = 0) -> Job:
    """Mark QUEUED and dispatch after the surrounding transaction commits."""
    from app.workers.tasks import run_job

    transition(job, JobStatus.QUEUED)
    db.commit()
    queue = QUEUE_FOR.get(JobType(job.job_type), "default")
    result = run_job.apply_async(args=[job.id], queue=queue, countdown=countdown,
                                 headers={"correlation_id": job.correlation_id})
    job.celery_task_id = result.id or ""
    db.commit()
    return job


def create_and_enqueue(db: Session, job_type: JobType, **kwargs) -> Job:
    job = create_job(db, job_type, **kwargs)
    if job.status == JobStatus.PENDING.value:
        enqueue(db, job)
    return job


def update_progress(job_id: str, pct: int, message: str) -> None:
    """Heartbeat + progress; uses its own short transaction so long jobs report live."""
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None:
            return
        job.progress = max(0, min(100, int(pct)))
        job.progress_message = message[:500]
        job.updated_at = _now()
        db.commit()


def heartbeat(job_id: str | None) -> None:
    """Mark a long-running job as alive without changing its progress (used around slow AI calls)."""
    if not job_id:
        return
    try:
        with SessionLocal() as db:
            job = db.get(Job, job_id)
            if job is not None:
                job.updated_at = _now()
                db.commit()
    except Exception:  # a heartbeat must never break the job itself
        pass


def is_cancel_requested(job_id: str) -> bool:
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        return bool(job and job.cancel_requested)


def request_cancel(db: Session, job: Job) -> Job:
    if JobStatus(job.status) in TERMINAL_JOB_STATUSES:
        return job
    job.cancel_requested = True
    if job.status in (JobStatus.PENDING.value, JobStatus.QUEUED.value):
        if job.celery_task_id:
            try:
                from app.workers.celery_app import celery_app

                celery_app.control.revoke(job.celery_task_id)
            except Exception as exc:  # broker down: the worker still honours cancel_requested
                logger.warning("revoke failed: %s", exc)
        transition(job, JobStatus.CANCELLED, "cancelled before start", force=True)
    else:
        transition(job, JobStatus.CANCELLING, "cancel requested", force=True)
    return job
