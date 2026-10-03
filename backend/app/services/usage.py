"""Usage metering and plan limits (runs, AI usage, execution minutes)."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Organization, UsageRecord

PLAN_LIMITS: dict[str, dict[str, int]] = {
    # Monthly limits. -1 = unlimited.
    "free": {"runs": 100, "discovery": 50, "ai_tokens": 2_000_000, "execution_ms": 10 * 3600 * 1000,
             "projects": 5, "tests_per_run": 200, "max_workers": 3},
    "pro": {"runs": 2000, "discovery": 1000, "ai_tokens": 50_000_000, "execution_ms": 200 * 3600 * 1000,
            "projects": 100, "tests_per_run": 2000, "max_workers": 8},
    "enterprise": {"runs": -1, "discovery": -1, "ai_tokens": -1, "execution_ms": -1,
                   "projects": -1, "tests_per_run": -1, "max_workers": 8},
}

UNITS = {"run": "count", "discovery": "count", "ai_tokens": "tokens", "ai_calls": "count",
         "execution_ms": "ms", "tests_executed": "count"}


def record_usage(db: Session, org_id: str, kind: str, quantity: int, *, project_id: str | None = None,
                 run_id: str | None = None, meta: dict | None = None) -> None:
    if quantity <= 0:
        return
    db.add(UsageRecord(org_id=org_id, project_id=project_id, kind=kind, quantity=int(quantity),
                       unit=UNITS.get(kind, "count"), run_id=run_id, meta=meta or {}))


def month_start() -> datetime:
    now = datetime.now(timezone.utc)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def usage_this_month(db: Session, org_id: str) -> dict[str, int]:
    rows = db.execute(
        select(UsageRecord.kind, func.coalesce(func.sum(UsageRecord.quantity), 0))
        .where(UsageRecord.org_id == org_id, UsageRecord.created_at >= month_start())
        .group_by(UsageRecord.kind)
    ).all()
    return {k: int(v) for k, v in rows}


def plan_limits(org: Organization) -> dict[str, int]:
    return PLAN_LIMITS.get(org.plan, PLAN_LIMITS["free"])


def enforce_limit(db: Session, org: Organization, kind: str, increment: int = 1) -> None:
    limit = plan_limits(org).get(kind, -1)
    if limit < 0:
        return
    used = usage_this_month(db, org.id).get(kind, 0)
    if used + increment > limit:
        raise HTTPException(status_code=402, detail=f"Plan limit reached for '{kind}' ({used}/{limit} this month). Upgrade your plan.")
