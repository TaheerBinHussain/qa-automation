"""Audit trail for all critical actions (generation, approvals, execution, reports, credentials, access)."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.core.logging import correlation_id_var
from app.core.redaction import redact_obj
from app.models import AuditLog

logger = logging.getLogger("audit")


@dataclass
class Actor:
    user_id: str | None = None
    api_key_id: str | None = None
    label: str = "system"
    ip: str = ""
    user_agent: str = ""

    @classmethod
    def system(cls, label: str = "system") -> "Actor":
        return cls(label=label)


def audit(
    db: Session,
    *,
    action: str,
    actor: Actor | None = None,
    org_id: str | None = None,
    project_id: str | None = None,
    entity_type: str = "",
    entity_id: str = "",
    details: dict[str, Any] | None = None,
) -> AuditLog:
    actor = actor or Actor.system()
    row = AuditLog(
        org_id=org_id,
        project_id=project_id,
        actor_user_id=actor.user_id,
        actor_api_key_id=actor.api_key_id,
        actor_label=actor.label,
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id or ""),
        details=redact_obj(details or {}),
        ip=actor.ip,
        user_agent=actor.user_agent[:300],
        correlation_id=correlation_id_var.get() or "",
    )
    db.add(row)
    logger.info("audit action=%s entity=%s:%s actor=%s", action, entity_type, entity_id, actor.label)
    return row
