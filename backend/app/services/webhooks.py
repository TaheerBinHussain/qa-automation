"""Outgoing webhooks (Integrations module). Payloads are HMAC-SHA256 signed and never contain secrets."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.redaction import redact_obj
from app.core.security import hmac_signature
from app.models import Webhook, WebhookDelivery
from app.services.scope import ScopeViolation, resolve_and_check
from app.services.secrets import secret_store

logger = logging.getLogger(__name__)


def validate_webhook_url(url: str) -> None:
    p = urlparse(url)
    if p.scheme not in ("https", "http"):
        raise ScopeViolation("Webhook URL must be http(s)")
    if settings.environment == "production" and p.scheme != "https":
        raise ScopeViolation("Webhook URL must use https")
    if not p.hostname:
        raise ScopeViolation("Webhook URL must include a host")
    resolve_and_check(p.hostname, allow_private=settings.environment != "production")


def emit(db: Session, org_id: str, project_id: str | None, event: str, payload: dict) -> int:
    """Queue deliveries for all matching webhooks; returns the number queued."""
    hooks = db.scalars(select(Webhook).where(Webhook.org_id == org_id, Webhook.is_active.is_(True),
                                             or_(Webhook.project_id.is_(None), Webhook.project_id == project_id))).all()
    count = 0
    for h in hooks:
        if h.events and event not in h.events:
            continue
        from app.workers.tasks import deliver_webhook

        body = {"event": event, "occurred_at": datetime.now(timezone.utc).isoformat(), "org_id": org_id,
                "project_id": project_id, "data": redact_obj(payload)}
        try:
            deliver_webhook.delay(h.id, event, body)
            count += 1
        except Exception as exc:
            logger.warning("webhook enqueue failed: %s", exc)
    return count


def deliver(db: Session, webhook_id: str, event: str, body: dict, attempt: int) -> bool:
    hook = db.get(Webhook, webhook_id)
    if hook is None or not hook.is_active:
        return True
    raw = json.dumps(body, default=str).encode()
    secret = secret_store.get(db, hook.secret_ref).get("secret", "")
    headers = {"Content-Type": "application/json", "User-Agent": "QAPlatform-Webhooks/1.0", "X-QA-Event": event,
               "X-QA-Signature": "sha256=" + hmac_signature(secret, raw)}
    status, err, ok = None, "", False
    try:
        validate_webhook_url(hook.url)
        r = httpx.post(hook.url, content=raw, headers=headers, timeout=10, follow_redirects=False)
        status, ok = r.status_code, 200 <= r.status_code < 300
        if not ok:
            err = f"HTTP {r.status_code}"
    except Exception as exc:
        err = str(exc)[:500]
    db.add(WebhookDelivery(webhook_id=hook.id, event=event, payload=body, status_code=status, success=ok,
                           attempt=attempt, error=err))
    hook.last_status = "ok" if ok else f"failed: {err[:30]}"
    db.commit()
    return ok
