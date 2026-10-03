"""Request dependencies: authentication (JWT or API key), RBAC, project access, rate limiting."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import jwt
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import decode_access_token, sha256_hex
from app.db.session import get_db
from app.models import ApiKey, Membership, Organization, Project, ProjectMember, User
from app.models.enums import ROLE_RANK, Role
from app.services.audit import Actor

logger = logging.getLogger(__name__)


@dataclass
class Principal:
    user_id: str | None
    org_id: str
    role: Role
    api_key_id: str | None
    label: str
    ip: str
    user_agent: str

    def actor(self) -> Actor:
        return Actor(user_id=self.user_id, api_key_id=self.api_key_id, label=self.label, ip=self.ip,
                     user_agent=self.user_agent)

    def has(self, role: Role) -> bool:
        return ROLE_RANK[self.role] >= ROLE_RANK[role]


def client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


def get_principal(request: Request, db: Session = Depends(get_db)) -> Principal:
    ip, ua = client_ip(request), request.headers.get("user-agent", "")[:300]
    api_key = request.headers.get("x-api-key")
    if api_key:
        row = db.scalars(select(ApiKey).where(ApiKey.key_hash == sha256_hex(api_key))).first()
        now = datetime.now(timezone.utc)
        if not row or row.revoked_at or (row.expires_at and row.expires_at < now):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid API key")
        if not row.last_used_at or (now - row.last_used_at).total_seconds() > 60:
            row.last_used_at = now
            db.commit()
        return Principal(user_id=None, org_id=row.org_id, role=Role(row.role), api_key_id=row.id,
                         label=f"api-key:{row.prefix}", ip=ip, user_agent=ua)
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated", headers={"WWW-Authenticate": "Bearer"})
    try:
        payload = decode_access_token(auth[7:].strip())
    except jwt.ExpiredSignatureError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Token expired", headers={"WWW-Authenticate": "Bearer"})
    except jwt.InvalidTokenError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid token", headers={"WWW-Authenticate": "Bearer"})
    user = db.get(User, payload["sub"])
    if not user or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "User inactive")
    m = db.scalars(select(Membership).where(Membership.user_id == user.id, Membership.org_id == payload.get("org"))).first()
    if not m:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "No access to this organization")
    return Principal(user_id=user.id, org_id=m.org_id, role=Role(m.role), api_key_id=None, label=user.email, ip=ip,
                     user_agent=ua)


def require_role(role: Role):
    def dep(p: Principal = Depends(get_principal)) -> Principal:
        if not p.has(role):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"Requires {role.value} role")
        return p
    return dep


def get_org(db: Session, p: Principal) -> Organization:
    return db.get(Organization, p.org_id)


def effective_project_role(db: Session, project: Project, p: Principal) -> Role:
    role = p.role
    if p.user_id:
        pm = db.scalars(select(ProjectMember).where(ProjectMember.project_id == project.id,
                                                    ProjectMember.user_id == p.user_id)).first()
        if pm and ROLE_RANK[Role(pm.role)] > ROLE_RANK[role]:
            role = Role(pm.role)
    return role


def load_project(db: Session, project_id: str, p: Principal, min_role: Role = Role.VIEWER) -> Project:
    project = db.get(Project, project_id)
    if not project or project.org_id != p.org_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    if ROLE_RANK[effective_project_role(db, project, p)] < ROLE_RANK[min_role]:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"Requires {min_role.value} access to this project")
    return project


# --------------------------------------------------------------------------------------------------
# Rate limiting (Redis fixed window, in-memory fallback)
# --------------------------------------------------------------------------------------------------
_redis = None
_mem: dict[str, tuple[int, float]] = {}


def _get_redis():
    global _redis
    if _redis is None:
        try:
            import redis

            _redis = redis.Redis.from_url(settings.redis_url, socket_timeout=0.5, socket_connect_timeout=0.5)
            _redis.ping()
        except Exception:
            _redis = False
    return _redis or None


def hit_rate_limit(key: str, limit: int, window: int = 60) -> bool:
    """Return True when the limit is exceeded."""
    bucket = f"rl:{key}:{int(time.time() // window)}"
    r = _get_redis()
    if r is not None:
        try:
            n = r.incr(bucket)
            if n == 1:
                r.expire(bucket, window + 5)
            return n > limit
        except Exception:
            pass
    count, exp = _mem.get(bucket, (0, time.time() + window))
    _mem[bucket] = (count + 1, exp)
    if len(_mem) > 10000:
        now = time.time()
        for k in [k for k, (_, e) in _mem.items() if e < now]:
            _mem.pop(k, None)
    return count + 1 > limit
