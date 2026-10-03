"""Integrations: outgoing webhooks now; Jira/GitHub/Slack listed as planned (spec §15: "later")."""
from __future__ import annotations

import secrets

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import Principal, get_principal, load_project, require_role
from app.db.session import get_db
from app.models import Webhook, WebhookDelivery
from app.models.enums import Role, WebhookEvent
from app.schemas.api import WebhookIn, WebhookOut
from app.services.audit import audit
from app.services.scope import ScopeViolation
from app.services.secrets import secret_store
from app.services.webhooks import validate_webhook_url

router = APIRouter(tags=["integrations"])


@router.get("/integrations")
def integrations(p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    hooks = db.scalars(select(Webhook).where(Webhook.org_id == p.org_id)).all()
    return {
        "webhooks": {"available": True, "configured": len(hooks), "events": WebhookEvent.values()},
        "rest_api": {"available": True, "auth": "X-API-Key header or Bearer token", "docs": "/docs"},
        "jira": {"available": False, "status": "planned"},
        "github": {"available": False, "status": "planned"},
        "slack": {"available": False, "status": "planned", "workaround": "Use a Slack incoming-webhook URL as a webhook"},
    }


@router.get("/webhooks", response_model=list[WebhookOut])
def list_webhooks(p: Principal = Depends(require_role(Role.ADMIN)), db: Session = Depends(get_db)):
    return db.scalars(select(Webhook).where(Webhook.org_id == p.org_id).order_by(Webhook.created_at.desc())).all()


@router.post("/webhooks", status_code=201)
def create_webhook(body: WebhookIn, p: Principal = Depends(require_role(Role.ADMIN)), db: Session = Depends(get_db)):
    if body.project_id:
        load_project(db, body.project_id, p, Role.ADMIN)
    bad = [e for e in body.events if e not in WebhookEvent.values()]
    if bad:
        raise HTTPException(422, f"Unknown events: {bad}")
    try:
        validate_webhook_url(str(body.url))
    except ScopeViolation as exc:
        raise HTTPException(422, str(exc))
    signing_secret = body.secret or secrets.token_urlsafe(32)
    ref = secret_store.put(db, p.org_id, {"secret": signing_secret})
    hook = Webhook(org_id=p.org_id, project_id=body.project_id, name=body.name, url=str(body.url), secret_ref=ref,
                   events=body.events, created_by=p.user_id)
    db.add(hook)
    db.flush()
    audit(db, action="webhook.created", actor=p.actor(), org_id=p.org_id, project_id=body.project_id,
          entity_type="webhook", entity_id=hook.id, details={"url": str(body.url), "events": body.events})
    db.commit()
    return WebhookOut.model_validate(hook).model_dump() | {
        "signing_secret": signing_secret, "note": "Verify X-QA-Signature (HMAC-SHA256 of the body). Shown once."}


@router.patch("/webhooks/{hook_id}", response_model=WebhookOut)
def toggle_webhook(hook_id: str, is_active: bool, p: Principal = Depends(require_role(Role.ADMIN)),
                   db: Session = Depends(get_db)):
    hook = db.get(Webhook, hook_id)
    if not hook or hook.org_id != p.org_id:
        raise HTTPException(404, "Webhook not found")
    hook.is_active = is_active
    audit(db, action="webhook.toggled", actor=p.actor(), org_id=p.org_id, entity_type="webhook", entity_id=hook.id,
          details={"is_active": is_active})
    db.commit()
    return hook


@router.delete("/webhooks/{hook_id}", status_code=204)
def delete_webhook(hook_id: str, p: Principal = Depends(require_role(Role.ADMIN)), db: Session = Depends(get_db)):
    hook = db.get(Webhook, hook_id)
    if not hook or hook.org_id != p.org_id:
        raise HTTPException(404, "Webhook not found")
    secret_store.delete(db, hook.secret_ref)
    audit(db, action="webhook.deleted", actor=p.actor(), org_id=p.org_id, entity_type="webhook", entity_id=hook.id)
    db.delete(hook)
    db.commit()


@router.post("/webhooks/{hook_id}/test")
def test_webhook(hook_id: str, p: Principal = Depends(require_role(Role.ADMIN)), db: Session = Depends(get_db)):
    hook = db.get(Webhook, hook_id)
    if not hook or hook.org_id != p.org_id:
        raise HTTPException(404, "Webhook not found")
    from app.workers.tasks import deliver_webhook

    deliver_webhook.delay(hook.id, "webhook.test", {"event": "webhook.test", "data": {"message": "Test delivery"}})
    return {"queued": True}


@router.get("/webhooks/{hook_id}/deliveries")
def deliveries(hook_id: str, limit: int = Query(50, le=500), p: Principal = Depends(require_role(Role.ADMIN)),
               db: Session = Depends(get_db)):
    hook = db.get(Webhook, hook_id)
    if not hook or hook.org_id != p.org_id:
        raise HTTPException(404, "Webhook not found")
    rows = db.scalars(select(WebhookDelivery).where(WebhookDelivery.webhook_id == hook.id)
                      .order_by(WebhookDelivery.created_at.desc()).limit(limit)).all()
    return [{"id": d.id, "event": d.event, "status_code": d.status_code, "success": d.success, "attempt": d.attempt,
             "error": d.error, "created_at": d.created_at} for d in rows]
