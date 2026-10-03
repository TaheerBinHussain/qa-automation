"""Organization settings, members (RBAC), API keys, usage/billing, audit log."""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import Principal, get_principal, require_role
from app.core.security import hash_password, sha256_hex
from app.db.session import get_db
from app.models import ApiKey, AuditLog, Membership, Organization, Project, UsageRecord, User
from app.models.enums import ROLE_RANK, Role
from app.schemas.api import ApiKeyIn, MemberIn, MemberUpdate, OrgUpdate
from app.services.audit import audit
from app.services.usage import month_start, plan_limits, usage_this_month

router = APIRouter(tags=["organization"])


@router.get("/org")
def get_org(p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    org = db.get(Organization, p.org_id)
    return {"id": org.id, "name": org.name, "slug": org.slug, "plan": org.plan, "retention_days": org.retention_days,
            "created_at": org.created_at}


@router.patch("/org")
def update_org(body: OrgUpdate, p: Principal = Depends(require_role(Role.ADMIN)), db: Session = Depends(get_db)):
    org = db.get(Organization, p.org_id)
    changes = body.model_dump(exclude_none=True)
    for k, v in changes.items():
        setattr(org, k, v)
    audit(db, action="org.updated", actor=p.actor(), org_id=org.id, entity_type="organization", entity_id=org.id, details=changes)
    db.commit()
    return get_org(p, db)


@router.get("/org/members")
def list_members(p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    rows = db.execute(select(Membership, User).join(User, User.id == Membership.user_id)
                      .where(Membership.org_id == p.org_id).order_by(Membership.created_at)).all()
    return [{"membership_id": m.id, "user_id": u.id, "email": u.email, "full_name": u.full_name, "role": m.role,
             "created_at": m.created_at} for m, u in rows]


@router.post("/org/members", status_code=201)
def add_member(body: MemberIn, p: Principal = Depends(require_role(Role.ADMIN)), db: Session = Depends(get_db)):
    if body.role == Role.OWNER and p.role != Role.OWNER:
        raise HTTPException(403, "Only owners can add owners")
    email = body.email.lower()
    user = db.scalars(select(User).where(User.email == email)).first()
    temp_password = None
    if not user:
        temp_password = secrets.token_urlsafe(14) + "!A1"
        user = User(email=email, password_hash=hash_password(temp_password), full_name=body.full_name)
        db.add(user)
        db.flush()
    if db.scalars(select(Membership).where(Membership.org_id == p.org_id, Membership.user_id == user.id)).first():
        raise HTTPException(409, "User is already a member")
    db.add(Membership(org_id=p.org_id, user_id=user.id, role=body.role.value))
    audit(db, action="org.member_added", actor=p.actor(), org_id=p.org_id, entity_type="user", entity_id=user.id,
          details={"email": email, "role": body.role.value})
    db.commit()
    # A one-time temporary password is returned once for new users (no email service configured).
    return {"user_id": user.id, "email": email, "role": body.role.value, "temporary_password": temp_password}


@router.patch("/org/members/{user_id}")
def update_member(user_id: str, body: MemberUpdate, p: Principal = Depends(require_role(Role.ADMIN)),
                  db: Session = Depends(get_db)):
    m = db.scalars(select(Membership).where(Membership.org_id == p.org_id, Membership.user_id == user_id)).first()
    if not m:
        raise HTTPException(404, "Member not found")
    if (Role(m.role) == Role.OWNER or body.role == Role.OWNER) and p.role != Role.OWNER:
        raise HTTPException(403, "Only owners can change owner roles")
    if Role(m.role) == Role.OWNER and body.role != Role.OWNER:
        owners = db.scalar(select(func.count()).select_from(Membership).where(Membership.org_id == p.org_id,
                                                                               Membership.role == Role.OWNER.value))
        if owners <= 1:
            raise HTTPException(400, "An organization must keep at least one owner")
    old = m.role
    m.role = body.role.value
    audit(db, action="org.member_role_changed", actor=p.actor(), org_id=p.org_id, entity_type="user", entity_id=user_id,
          details={"from": old, "to": m.role})
    db.commit()
    return {"user_id": user_id, "role": m.role}


@router.delete("/org/members/{user_id}", status_code=204)
def remove_member(user_id: str, p: Principal = Depends(require_role(Role.ADMIN)), db: Session = Depends(get_db)):
    m = db.scalars(select(Membership).where(Membership.org_id == p.org_id, Membership.user_id == user_id)).first()
    if not m:
        raise HTTPException(404, "Member not found")
    if Role(m.role) == Role.OWNER:
        raise HTTPException(400, "Transfer ownership before removing an owner")
    db.delete(m)
    audit(db, action="org.member_removed", actor=p.actor(), org_id=p.org_id, entity_type="user", entity_id=user_id)
    db.commit()


@router.get("/api-keys")
def list_keys(p: Principal = Depends(require_role(Role.ADMIN)), db: Session = Depends(get_db)):
    keys = db.scalars(select(ApiKey).where(ApiKey.org_id == p.org_id).order_by(ApiKey.created_at.desc())).all()
    return [{"id": k.id, "name": k.name, "prefix": k.prefix, "role": k.role, "created_at": k.created_at,
             "last_used_at": k.last_used_at, "expires_at": k.expires_at, "revoked_at": k.revoked_at} for k in keys]


@router.post("/api-keys", status_code=201)
def create_key(body: ApiKeyIn, p: Principal = Depends(require_role(Role.ADMIN)), db: Session = Depends(get_db)):
    if ROLE_RANK[body.role] > ROLE_RANK[p.role] or body.role == Role.OWNER:
        raise HTTPException(403, "Cannot create a key with more privileges than your own (or owner)")
    raw = "qak_" + secrets.token_urlsafe(32)
    key = ApiKey(org_id=p.org_id, name=body.name, prefix=raw[:12], key_hash=sha256_hex(raw), role=body.role.value,
                 created_by=p.user_id,
                 expires_at=datetime.now(timezone.utc) + timedelta(days=body.expires_in_days) if body.expires_in_days else None)
    db.add(key)
    db.flush()
    audit(db, action="api_key.created", actor=p.actor(), org_id=p.org_id, entity_type="api_key", entity_id=key.id,
          details={"name": body.name, "role": body.role.value})
    db.commit()
    return {"id": key.id, "name": key.name, "prefix": key.prefix, "role": key.role, "key": raw,
            "note": "Store this key now; it will not be shown again."}


@router.delete("/api-keys/{key_id}", status_code=204)
def revoke_key(key_id: str, p: Principal = Depends(require_role(Role.ADMIN)), db: Session = Depends(get_db)):
    key = db.get(ApiKey, key_id)
    if not key or key.org_id != p.org_id:
        raise HTTPException(404, "API key not found")
    key.revoked_at = datetime.now(timezone.utc)
    audit(db, action="api_key.revoked", actor=p.actor(), org_id=p.org_id, entity_type="api_key", entity_id=key.id)
    db.commit()


@router.get("/usage")
def usage(p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    org = db.get(Organization, p.org_id)
    used = usage_this_month(db, org.id)
    projects = db.scalar(select(func.count()).select_from(Project).where(Project.org_id == org.id, Project.archived.is_(False)))
    by_project = db.execute(select(UsageRecord.project_id, UsageRecord.kind, func.sum(UsageRecord.quantity))
                            .where(UsageRecord.org_id == org.id, UsageRecord.created_at >= month_start())
                            .group_by(UsageRecord.project_id, UsageRecord.kind)).all()
    per_project: dict = {}
    for pid, kind, qty in by_project:
        per_project.setdefault(pid or "none", {})[kind] = int(qty)
    return {"plan": org.plan, "period_start": month_start(), "limits": plan_limits(org),
            "usage": {**used, "projects": projects, "execution_minutes": round(used.get("execution_ms", 0) / 60000, 1)},
            "by_project": per_project}


@router.get("/usage/records")
def usage_records(limit: int = Query(100, le=1000), p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    rows = db.scalars(select(UsageRecord).where(UsageRecord.org_id == p.org_id).order_by(UsageRecord.created_at.desc())
                      .limit(limit)).all()
    return [{"id": r.id, "kind": r.kind, "quantity": r.quantity, "unit": r.unit, "project_id": r.project_id,
             "run_id": r.run_id, "meta": r.meta, "created_at": r.created_at} for r in rows]


@router.get("/audit-logs")
def audit_logs(project_id: str | None = None, action: str | None = None, limit: int = Query(100, le=1000),
               offset: int = 0, p: Principal = Depends(require_role(Role.ADMIN)), db: Session = Depends(get_db)):
    q = select(AuditLog).where(AuditLog.org_id == p.org_id)
    if project_id:
        q = q.where(AuditLog.project_id == project_id)
    if action:
        q = q.where(AuditLog.action.like(f"{action}%"))
    rows = db.scalars(q.order_by(AuditLog.created_at.desc()).offset(offset).limit(limit)).all()
    return [{"id": r.id, "action": r.action, "actor": r.actor_label, "actor_user_id": r.actor_user_id,
             "actor_api_key_id": r.actor_api_key_id, "project_id": r.project_id, "entity_type": r.entity_type,
             "entity_id": r.entity_id, "details": r.details, "ip": r.ip, "correlation_id": r.correlation_id,
             "created_at": r.created_at} for r in rows]
