from __future__ import annotations

from celery import Celery
from celery.schedules import crontab

from app.core.config import settings
from app.core.logging import configure_logging

configure_logging(settings.log_level)

from celery.signals import worker_ready  # noqa: E402

celery_app = Celery("qa_platform", broker=settings.redis_url, backend=settings.redis_url, include=["app.workers.tasks"])
celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    result_expires=24 * 3600,
    timezone="UTC",
    enable_utc=True,
    # Reliability: a task is acknowledged only after it finishes, and re-queued if the worker dies.
    # Handlers are idempotent (execution skips already-recorded results), so redelivery is safe.
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    broker_transport_options={"visibility_timeout": 6 * 3600},
    task_default_queue="default",
    task_always_eager=settings.celery_always_eager,
    worker_max_tasks_per_child=50,  # recycle processes that host browsers
    beat_schedule={
        "retention-cleanup": {"task": "app.workers.tasks.retention_cleanup", "schedule": crontab(hour=3, minute=15)},
        "expire-auth-sessions": {"task": "app.workers.tasks.expire_auth_sessions", "schedule": crontab(minute="*/15")},
        "watchdog-stuck-jobs": {"task": "app.workers.tasks.watchdog", "schedule": crontab(minute="*/5")},
    },
)


@worker_ready.connect
def _recover_on_start(**_kwargs) -> None:
    """When a worker (re)starts, resume jobs that a previous worker was running when it stopped."""
    from app.workers.tasks import recover_interrupted_jobs

    try:
        recover_interrupted_jobs()
    except Exception:  # never block worker start-up
        import logging

        logging.getLogger(__name__).exception("job recovery on start failed")
