"""Auth module: signup, login, refresh (rotating), logout, me."""
from __future__ import annotations

import re
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import Principal, client_ip, get_principal, hit_rate_limit
from app.core.config import settings
from app.core.security import create_access_token, hash_password, new_opaque_token, sha256_hex, verify_password
from app.db.session import get_db
from app.models import Membership, Organization, RefreshToken, User
from app.models.enums import Role
from app.schemas.api import LoginIn, MeOut, RefreshIn, SignupIn, TokenOut, UserOut
from app.services.audit import Actor, audit

router = APIRouter(prefix="/auth", tags=["auth"])
REFRESH_COOKIE = "qa_refresh"


def _set_refresh_cookie(response: Response, token: str) -> None:
    """Browser clients get the refresh token as an httpOnly cookie (not readable by JavaScript)."""
    response.set_cookie(REFRESH_COOKIE, token, max_age=settings.refresh_token_ttl_days * 86400, httponly=True,
                        secure=settings.environment == "production", samesite="strict", path=f"{settings.api_prefix}/auth")


def _refresh_value(body: RefreshIn | None, request: Request) -> str:
    token = (body.refresh_token if body else None) or request.cookies.get(REFRESH_COOKIE)
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing refresh token")
    return token
LOCK_AFTER = 8
LOCK_MINUTES = 15


def _slug(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "org"
    return f"{base}-{secrets.token_hex(3)}"


def _issue(db: Session, user: User, org_id: str, role: str, request: Request) -> TokenOut:
    access, exp = create_access_token(user.id, org_id)
    raw = new_opaque_token("rt_")
    db.add(RefreshToken(user_id=user.id, org_id=org_id, token_hash=sha256_hex(raw),
                        expires_at=datetime.now(timezone.utc) + timedelta(days=settings.refresh_token_ttl_days),
                        user_agent=request.headers.get("user-agent", "")[:300], ip=client_ip(request)))
    return TokenOut(access_token=access, refresh_token=raw, expires_at=exp, org_id=org_id, role=role)


def _limit(request: Request, bucket: str) -> None:
    if hit_rate_limit(f"auth:{bucket}:{client_ip(request)}", settings.rate_limit_auth_per_minute):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many attempts, try again in a minute")


@router.post("/signup", response_model=TokenOut, status_code=201)
def signup(body: SignupIn, request: Request, response: Response, db: Session = Depends(get_db)):
    _limit(request, "signup")
    email = body.email.lower()
    if db.scalars(select(User).where(User.email == email)).first():
        raise HTTPException(status.HTTP_409_CONFLICT, "An account with this email already exists")
    user = User(email=email, password_hash=hash_password(body.password), full_name=body.full_name)
    org = Organization(name=body.organization_name, slug=_slug(body.organization_name), plan="free",
                       retention_days=settings.default_retention_days)
    db.add_all([user, org])
    db.flush()
    db.add(Membership(org_id=org.id, user_id=user.id, role=Role.OWNER.value))
    tok = _issue(db, user, org.id, Role.OWNER.value, request)
    audit(db, action="auth.signup", org_id=org.id, actor=Actor(user_id=user.id, label=email, ip=client_ip(request)),
          entity_type="user", entity_id=user.id)
    db.commit()
    _set_refresh_cookie(response, tok.refresh_token)
    return tok


@router.post("/login", response_model=TokenOut)
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    _limit(request, "login")
    email = body.email.lower()
    user = db.scalars(select(User).where(User.email == email)).first()
    now = datetime.now(timezone.utc)
    if user and user.locked_until and user.locked_until > now:
        raise HTTPException(status.HTTP_423_LOCKED, "Account temporarily locked after repeated failed logins")
    if not user or not user.is_active or not verify_password(body.password, user.password_hash):
        if user:
            user.failed_login_attempts += 1
            if user.failed_login_attempts >= LOCK_AFTER:
                user.locked_until = now + timedelta(minutes=LOCK_MINUTES)
                user.failed_login_attempts = 0
            audit(db, action="auth.login_failed", actor=Actor(user_id=user.id, label=email, ip=client_ip(request)),
                  entity_type="user", entity_id=user.id)
            db.commit()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")
    q = select(Membership).where(Membership.user_id == user.id)
    if body.org_id:
        q = q.where(Membership.org_id == body.org_id)
    m = db.scalars(q.order_by(Membership.created_at)).first()
    if not m:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "No organization membership")
    user.failed_login_attempts, user.locked_until, user.last_login_at = 0, None, now
    tok = _issue(db, user, m.org_id, m.role, request)
    audit(db, action="auth.login", org_id=m.org_id, actor=Actor(user_id=user.id, label=email, ip=client_ip(request)),
          entity_type="user", entity_id=user.id)
    db.commit()
    _set_refresh_cookie(response, tok.refresh_token)
    return tok


@router.post("/refresh", response_model=TokenOut)
def refresh(request: Request, response: Response, body: RefreshIn | None = None, db: Session = Depends(get_db)):
    _limit(request, "refresh")
    row = db.scalars(select(RefreshToken).where(RefreshToken.token_hash == sha256_hex(_refresh_value(body, request)))).first()
    now = datetime.now(timezone.utc)
    if not row or row.expires_at < now:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid refresh token")
    if row.revoked_at:
        # Reuse of a rotated token: revoke the whole family for this user (token theft protection).
        for t in db.scalars(select(RefreshToken).where(RefreshToken.user_id == row.user_id, RefreshToken.revoked_at.is_(None))):
            t.revoked_at = now
        db.commit()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Refresh token reuse detected; please sign in again")
    user = db.get(User, row.user_id)
    m = db.scalars(select(Membership).where(Membership.user_id == row.user_id, Membership.org_id == row.org_id)).first()
    if not user or not user.is_active or not m:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Access revoked")
    tok = _issue(db, user, m.org_id, m.role, request)
    row.revoked_at = now
    db.flush()
    row.replaced_by_id = db.scalars(select(RefreshToken.id).where(RefreshToken.token_hash == sha256_hex(tok.refresh_token))).first()
    db.commit()
    _set_refresh_cookie(response, tok.refresh_token)
    return tok


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, body: RefreshIn | None = None, db: Session = Depends(get_db)):
    response.delete_cookie(REFRESH_COOKIE, path=f"{settings.api_prefix}/auth")
    token = (body.refresh_token if body else None) or request.cookies.get(REFRESH_COOKIE)
    if not token:
        return
    row = db.scalars(select(RefreshToken).where(RefreshToken.token_hash == sha256_hex(token))).first()
    if row and not row.revoked_at:
        row.revoked_at = datetime.now(timezone.utc)
        audit(db, action="auth.logout", org_id=row.org_id, actor=Actor(user_id=row.user_id, ip=client_ip(request)),
              entity_type="user", entity_id=row.user_id)
        db.commit()


@router.get("/me", response_model=MeOut)
def me(p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    org = db.get(Organization, p.org_id)
    user = db.get(User, p.user_id) if p.user_id else None
    memberships = []
    if user:
        for m in db.scalars(select(Membership).where(Membership.user_id == user.id)):
            o = db.get(Organization, m.org_id)
            memberships.append({"org_id": o.id, "org_name": o.name, "role": m.role})
    return MeOut(user=UserOut.model_validate(user) if user else None,
                 org={"id": org.id, "name": org.name, "plan": org.plan, "retention_days": org.retention_days},
                 role=p.role.value, memberships=memberships)
