"""Projects, environments, targets (scope / allowlist / authorization) and credentials."""
from __future__ import annotations

import secrets
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import Principal, client_ip, get_principal, load_project, require_role
from app.db.session import get_db
from app.models import AuthSession, Credential, Environment, Organization, Project, ProjectMember, Target, TestRun, User
from app.models.enums import Role
from app.models.project import DEFAULT_PROJECT_SETTINGS
from app.schemas.api import (
    AuthorizeIn,
    CredentialIn,
    CredentialOut,
    EnvironmentIn,
    EnvironmentOut,
    EnvironmentUpdate,
    ProjectIn,
    ProjectMemberIn,
    ProjectOut,
    ProjectUpdate,
    TargetIn,
    TargetOut,
    TargetUpdate,
)
from app.services.audit import audit
from app.services.credentials import build_auth_config, get_session_state
from app.services.scope import Scope, ScopeViolation, default_allowlist_for, normalize_host, validate_target_url
from app.services.secrets import secret_store
from app.services.storage import get_storage
from app.services.usage import plan_limits

router = APIRouter(tags=["projects"])
VERIFY_PATH = "/.well-known/qa-platform-verification.txt"


def _validate_target(url: str, allowed: list[str]) -> list[str]:
    allowed = [normalize_host(a) for a in allowed if a.strip()] or default_allowlist_for(url)
    try:
        validate_target_url(url, allowed)
    except ScopeViolation as exc:
        raise HTTPException(422, str(exc))
    return allowed


# ------------------------------------------------------------------ projects
@router.get("/projects", response_model=list[ProjectOut])
def list_projects(include_archived: bool = False, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    q = select(Project).where(Project.org_id == p.org_id)
    if not include_archived:
        q = q.where(Project.archived.is_(False))
    return db.scalars(q.order_by(Project.created_at.desc())).all()


@router.post("/projects", response_model=ProjectOut, status_code=201)
def create_project(body: ProjectIn, p: Principal = Depends(require_role(Role.EDITOR)), db: Session = Depends(get_db)):
    org = db.get(Organization, p.org_id)
    limit = plan_limits(org)["projects"]
    count = db.scalar(select(func.count()).select_from(Project).where(Project.org_id == org.id, Project.archived.is_(False)))
    if limit >= 0 and count >= limit:
        raise HTTPException(402, f"Plan limit reached: {limit} active projects")
    project = Project(org_id=p.org_id, name=body.name, description=body.description, mode=body.mode.value,
                      settings=dict(DEFAULT_PROJECT_SETTINGS), created_by=p.user_id)
    db.add(project)
    db.flush()
    if body.url:
        url = str(body.url)
        allowed = _validate_target(url, [])
        parsed = urlparse(url)
        env = Environment(project_id=project.id, name=body.environment_name, base_url=f"{parsed.scheme}://{parsed.netloc}",
                          is_default=True)
        db.add(env)
        db.flush()
        db.add(Target(project_id=project.id, environment_id=env.id, url=url, allowed_domains=allowed,
                      verification_token=secrets.token_urlsafe(24)))
    audit(db, action="project.created", actor=p.actor(), org_id=p.org_id, project_id=project.id, entity_type="project",
          entity_id=project.id, details={"name": body.name, "mode": body.mode.value, "url": str(body.url or "")})
    db.commit()
    return project


@router.get("/projects/{project_id}", response_model=ProjectOut)
def get_project(project_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    return load_project(db, project_id, p)


@router.get("/projects/{project_id}/overview")
def project_overview(project_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    from app.models import DiscoveryRun, Requirement, TestCase

    project = load_project(db, project_id, p)
    tc = db.execute(select(TestCase.status, func.count()).where(TestCase.project_id == project.id,
                                                                TestCase.deleted_at.is_(None)).group_by(TestCase.status)).all()
    last_run = db.scalars(select(TestRun).where(TestRun.project_id == project.id).order_by(TestRun.created_at.desc())).first()
    last_dr = db.scalars(select(DiscoveryRun).where(DiscoveryRun.project_id == project.id)
                         .order_by(DiscoveryRun.created_at.desc())).first()
    targets = db.scalars(select(Target).where(Target.project_id == project.id)).all()
    return {
        "project": ProjectOut.model_validate(project).model_dump(),
        "test_cases": {s: n for s, n in tc},
        "requirements": db.scalar(select(func.count()).select_from(Requirement).where(Requirement.project_id == project.id)),
        "environments": db.scalar(select(func.count()).select_from(Environment).where(Environment.project_id == project.id)),
        "targets": len(targets),
        "authorized": any(t.authorization_confirmed for t in targets),
        "last_run": {"id": last_run.id, "run_key": last_run.run_key, "status": last_run.status, "passed": last_run.passed,
                     "failed": last_run.failed, "blocked": last_run.blocked, "skipped": last_run.skipped,
                     "total": last_run.total, "created_at": last_run.created_at} if last_run else None,
        "last_discovery": {"id": last_dr.id, "status": last_dr.status, "pages": last_dr.pages_found,
                           "created_at": last_dr.created_at} if last_dr else None,
    }


def _loosens_safety(current: dict, new: dict) -> bool:
    """Treating a target as non-production, raising the submission limit or opting in to logins, probes or data
    creation on a live site is an admin decision (audit item 32)."""
    if "environment_type" in new and new["environment_type"] != "production" and \
            current.get("environment_type", "production") == "production":
        return True
    old_sm, new_sm = current.get("safe_mode") or {}, new.get("safe_mode") or {}
    if any(new_sm.get(k) and not old_sm.get(k) for k in ("allow_login_attempts", "allow_security_probes", "allow_data_creation",
                                                         "allow_validation_submits", "allow_purchases")):
        return True
    return "max_form_submissions" in new_sm and new_sm["max_form_submissions"] > old_sm.get("max_form_submissions", 5)


@router.patch("/projects/{project_id}", response_model=ProjectOut)
def update_project(project_id: str, body: ProjectUpdate, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    project = load_project(db, project_id, p, Role.EDITOR)
    changes = body.model_dump(exclude_none=True, exclude={"settings"})
    for k, v in changes.items():
        setattr(project, k, v.value if hasattr(v, "value") else v)
    if body.settings:
        s = body.settings.model_dump(exclude_none=True)
        if s.get("allow_destructive") and not load_project(db, project_id, p, Role.ADMIN):
            raise HTTPException(403, "Only admins can allow destructive tests")
        if _loosens_safety(project.settings or {}, s):
            load_project(db, project_id, p, Role.ADMIN)  # raises 403 for non-admins; the audit log records who
        if "workers" in s:
            org = db.get(Organization, p.org_id)
            s["workers"] = min(s["workers"], plan_limits(org)["max_workers"])
        project.settings = {**project.settings, **s}
        changes["settings"] = s
    audit(db, action="project.updated", actor=p.actor(), org_id=p.org_id, project_id=project.id, entity_type="project",
          entity_id=project.id, details=changes)
    db.commit()
    return project


@router.delete("/projects/{project_id}", status_code=204)
def delete_project(project_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Permanent deletion of the project and ALL its data, evidence and stored secrets."""
    project = load_project(db, project_id, p, Role.ADMIN)
    for c in db.scalars(select(Credential).where(Credential.project_id == project.id)):
        for s in db.scalars(select(AuthSession).where(AuthSession.credential_id == c.id)):
            secret_store.delete(db, s.secret_ref)
        secret_store.delete(db, c.secret_ref)
    from app.services.sandbox import remove_site

    for env in db.scalars(select(Environment).where(Environment.project_id == project.id)):
        if (env.variables or {}).get("hosted_site_id"):
            remove_site(env.variables["hosted_site_id"])
    removed = get_storage().delete_prefix(f"projects/{project.id}/")
    audit(db, action="project.deleted", actor=p.actor(), org_id=p.org_id, project_id=project.id, entity_type="project",
          entity_id=project.id, details={"name": project.name, "objects_removed": removed})
    db.delete(project)
    db.commit()


@router.get("/projects/{project_id}/members")
def project_members(project_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    project = load_project(db, project_id, p)
    rows = db.execute(select(ProjectMember, User).join(User, User.id == ProjectMember.user_id)
                      .where(ProjectMember.project_id == project.id)).all()
    return [{"user_id": u.id, "email": u.email, "role": m.role} for m, u in rows]


@router.post("/projects/{project_id}/members", status_code=201)
def add_project_member(project_id: str, body: ProjectMemberIn, p: Principal = Depends(get_principal),
                       db: Session = Depends(get_db)):
    project = load_project(db, project_id, p, Role.ADMIN)
    from app.models import Membership

    if not db.scalars(select(Membership).where(Membership.org_id == p.org_id, Membership.user_id == body.user_id)).first():
        raise HTTPException(400, "User must be an organization member first")
    pm = db.scalars(select(ProjectMember).where(ProjectMember.project_id == project.id,
                                                ProjectMember.user_id == body.user_id)).first()
    if pm:
        pm.role = body.role.value
    else:
        db.add(ProjectMember(project_id=project.id, user_id=body.user_id, role=body.role.value))
    audit(db, action="project.member_set", actor=p.actor(), org_id=p.org_id, project_id=project.id, entity_type="user",
          entity_id=body.user_id, details={"role": body.role.value})
    db.commit()
    return {"user_id": body.user_id, "role": body.role.value}


@router.delete("/projects/{project_id}/members/{user_id}", status_code=204)
def remove_project_member(project_id: str, user_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    project = load_project(db, project_id, p, Role.ADMIN)
    pm = db.scalars(select(ProjectMember).where(ProjectMember.project_id == project.id, ProjectMember.user_id == user_id)).first()
    if pm:
        db.delete(pm)
        audit(db, action="project.member_removed", actor=p.actor(), org_id=p.org_id, project_id=project.id,
              entity_type="user", entity_id=user_id)
        db.commit()


# ------------------------------------------------------------------ environments
@router.get("/projects/{project_id}/environments", response_model=list[EnvironmentOut])
def list_envs(project_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    project = load_project(db, project_id, p)
    return db.scalars(select(Environment).where(Environment.project_id == project.id).order_by(Environment.created_at)).all()


def _check_cred(db: Session, project_id: str, cred_id: str | None) -> None:
    if cred_id:
        c = db.get(Credential, cred_id)
        if not c or c.project_id != project_id:
            raise HTTPException(422, "Credential not found in this project")


@router.post("/projects/{project_id}/environments", response_model=EnvironmentOut, status_code=201)
def create_env(project_id: str, body: EnvironmentIn, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    project = load_project(db, project_id, p, Role.EDITOR)
    _check_cred(db, project.id, body.credential_id)
    if body.is_default:
        for e in db.scalars(select(Environment).where(Environment.project_id == project.id)):
            e.is_default = False
    env = Environment(project_id=project.id, **body.model_dump(exclude={"base_url"}), base_url=str(body.base_url).rstrip("/"))
    db.add(env)
    db.flush()
    audit(db, action="environment.created", actor=p.actor(), org_id=p.org_id, project_id=project.id,
          entity_type="environment", entity_id=env.id, details={"name": env.name, "base_url": env.base_url})
    db.commit()
    return env


@router.patch("/environments/{env_id}", response_model=EnvironmentOut)
def update_env(env_id: str, body: EnvironmentUpdate, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    env = db.get(Environment, env_id)
    if not env:
        raise HTTPException(404, "Environment not found")
    load_project(db, env.project_id, p, Role.EDITOR)
    changes = body.model_dump(exclude_unset=True)
    if "credential_id" in changes:
        _check_cred(db, env.project_id, changes["credential_id"])
    if changes.get("is_default"):
        for e in db.scalars(select(Environment).where(Environment.project_id == env.project_id)):
            e.is_default = False
    for k, v in changes.items():
        setattr(env, k, str(v).rstrip("/") if k == "base_url" else v)
    audit(db, action="environment.updated", actor=p.actor(), org_id=p.org_id, project_id=env.project_id,
          entity_type="environment", entity_id=env.id, details={k: str(v) for k, v in changes.items()})
    db.commit()
    return env


@router.delete("/environments/{env_id}", status_code=204)
def delete_env(env_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    env = db.get(Environment, env_id)
    if not env:
        raise HTTPException(404, "Environment not found")
    load_project(db, env.project_id, p, Role.ADMIN)
    audit(db, action="environment.deleted", actor=p.actor(), org_id=p.org_id, project_id=env.project_id,
          entity_type="environment", entity_id=env.id)
    db.delete(env)
    db.commit()


# ------------------------------------------------------------------ targets / scope / authorization
@router.get("/projects/{project_id}/targets", response_model=list[TargetOut])
def list_targets(project_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    project = load_project(db, project_id, p)
    return db.scalars(select(Target).where(Target.project_id == project.id).order_by(Target.created_at)).all()


@router.post("/projects/{project_id}/targets", response_model=TargetOut, status_code=201)
def create_target(project_id: str, body: TargetIn, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    project = load_project(db, project_id, p, Role.EDITOR)
    env = db.get(Environment, body.environment_id)
    if not env or env.project_id != project.id:
        raise HTTPException(422, "Environment not found in this project")
    url = str(body.url)
    allowed = _validate_target(url, body.allowed_domains)
    if not Scope(allowed_domains=allowed).is_url_allowed(env.base_url):
        raise HTTPException(422, "The environment base URL must also be inside the allowed domains")
    t = Target(project_id=project.id, **body.model_dump(exclude={"url", "allowed_domains"}), url=url, allowed_domains=allowed,
               verification_token=secrets.token_urlsafe(24))
    db.add(t)
    db.flush()
    audit(db, action="target.created", actor=p.actor(), org_id=p.org_id, project_id=project.id, entity_type="target",
          entity_id=t.id, details={"url": url, "allowed_domains": allowed})
    db.commit()
    return t


@router.patch("/targets/{target_id}", response_model=TargetOut)
def update_target(target_id: str, body: TargetUpdate, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    t = db.get(Target, target_id)
    if not t:
        raise HTTPException(404, "Target not found")
    load_project(db, t.project_id, p, Role.EDITOR)
    changes = body.model_dump(exclude_unset=True)
    url = str(changes.get("url") or t.url)
    if "url" in changes or "allowed_domains" in changes:
        changes["allowed_domains"] = _validate_target(url, changes.get("allowed_domains", t.allowed_domains))
        changes["url"] = url
        # Scope changed: previous authorization no longer covers it.
        if set(changes["allowed_domains"]) != set(t.allowed_domains) or url != t.url:
            t.authorization_confirmed = False
            t.authorization_confirmed_at = None
            t.verified_at = None
    for k, v in changes.items():
        setattr(t, k, v)
    audit(db, action="target.updated", actor=p.actor(), org_id=p.org_id, project_id=t.project_id, entity_type="target",
          entity_id=t.id, details=changes)
    db.commit()
    return t


@router.delete("/targets/{target_id}", status_code=204)
def delete_target(target_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    t = db.get(Target, target_id)
    if not t:
        raise HTTPException(404, "Target not found")
    load_project(db, t.project_id, p, Role.ADMIN)
    audit(db, action="target.deleted", actor=p.actor(), org_id=p.org_id, project_id=t.project_id, entity_type="target",
          entity_id=t.id)
    db.delete(t)
    db.commit()


@router.post("/targets/{target_id}/authorize", response_model=TargetOut)
def authorize_target(target_id: str, body: AuthorizeIn, request: Request, p: Principal = Depends(get_principal),
                     db: Session = Depends(get_db)):
    """Explicit client authorization is required before any discovery or execution."""
    t = db.get(Target, target_id)
    if not t:
        raise HTTPException(404, "Target not found")
    load_project(db, t.project_id, p, Role.ADMIN)
    if not p.user_id:
        raise HTTPException(403, "Authorization must be confirmed by a signed-in person, not an API key")
    if not body.confirm:
        raise HTTPException(422, "Authorization must be explicitly confirmed")
    t.authorization_confirmed = True
    t.authorization_statement = body.statement
    t.authorization_confirmed_by = p.user_id
    t.authorization_confirmed_at = datetime.now(timezone.utc)
    t.authorization_ip = client_ip(request)
    audit(db, action="target.authorized", actor=p.actor(), org_id=p.org_id, project_id=t.project_id, entity_type="target",
          entity_id=t.id, details={"url": t.url, "allowed_domains": t.allowed_domains, "statement": body.statement})
    db.commit()
    return t


@router.post("/targets/{target_id}/revoke-authorization", response_model=TargetOut)
def revoke_authorization(target_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    t = db.get(Target, target_id)
    if not t:
        raise HTTPException(404, "Target not found")
    load_project(db, t.project_id, p, Role.ADMIN)
    t.authorization_confirmed = False
    audit(db, action="target.authorization_revoked", actor=p.actor(), org_id=p.org_id, project_id=t.project_id,
          entity_type="target", entity_id=t.id)
    db.commit()
    return t


@router.post("/targets/{target_id}/verify")
def verify_ownership(target_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Optional domain-ownership check: the site must serve the token at /.well-known/qa-platform-verification.txt."""
    t = db.get(Target, target_id)
    if not t:
        raise HTTPException(404, "Target not found")
    load_project(db, t.project_id, p, Role.EDITOR)
    parsed = urlparse(t.url)
    url = f"{parsed.scheme}://{parsed.netloc}{VERIFY_PATH}"
    try:
        validate_target_url(url, t.allowed_domains)
        r = httpx.get(url, timeout=10, follow_redirects=False)
        ok = r.status_code == 200 and t.verification_token in r.text
    except Exception as exc:
        return {"verified": False, "url": url, "error": str(exc)[:200]}
    if ok:
        t.verified_at = datetime.now(timezone.utc)
        audit(db, action="target.ownership_verified", actor=p.actor(), org_id=p.org_id, project_id=t.project_id,
              entity_type="target", entity_id=t.id)
        db.commit()
    return {"verified": ok, "url": url, "expected_token": t.verification_token}


# ------------------------------------------------------------------ credentials
def _secret_payload(body: CredentialIn) -> dict:
    t = body.auth_type.value
    if t in ("form_login", "http_basic"):
        if not body.username or not body.password:
            raise HTTPException(422, "username and password are required for this auth type")
        if t == "form_login" and not body.login_url:
            raise HTTPException(422, "login_url is required for form login")
        return {"username": body.username, "password": body.password}
    if t == "bearer_token":
        if not body.token:
            raise HTTPException(422, "token is required")
        return {"token": body.token}
    if t == "cookies":
        if not body.cookies:
            raise HTTPException(422, "cookies are required")
        for c in body.cookies:
            if "name" not in c or "value" not in c:
                raise HTTPException(422, "each cookie needs name and value")
        return {"cookies": body.cookies}
    if t == "storage_state":
        if not body.storage_state:
            raise HTTPException(422, "storage_state is required")
        return {"storage_state": body.storage_state}
    return {}


def _config(body: CredentialIn) -> dict:
    keys = ("login_url", "username_selector", "password_selector", "submit_selector", "success_url_contains", "check_url",
            "success_selector", "header_name")
    return {k: getattr(body, k) for k in keys if getattr(body, k)}


@router.get("/projects/{project_id}/credentials", response_model=list[CredentialOut])
def list_creds(project_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    project = load_project(db, project_id, p)
    return db.scalars(select(Credential).where(Credential.project_id == project.id).order_by(Credential.created_at)).all()


@router.post("/projects/{project_id}/credentials", response_model=CredentialOut, status_code=201)
def create_cred(project_id: str, body: CredentialIn, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    project = load_project(db, project_id, p, Role.EDITOR)
    if body.login_url:
        target = db.scalars(select(Target).where(Target.project_id == project.id)).first()
        if target and not Scope(allowed_domains=target.allowed_domains).is_url_allowed(body.login_url):
            raise HTTPException(422, "login_url must be inside the project's allowed domains")
    ref = secret_store.put(db, project.org_id, _secret_payload(body))
    cred = Credential(project_id=project.id, name=body.name, auth_type=body.auth_type.value, secret_ref=ref,
                      config=_config(body), created_by=p.user_id)
    db.add(cred)
    db.flush()
    if body.environment_id:
        env = db.get(Environment, body.environment_id)
        if not env or env.project_id != project.id:
            raise HTTPException(422, "Environment not found")
        env.credential_id = cred.id
    audit(db, action="credential.created", actor=p.actor(), org_id=p.org_id, project_id=project.id,
          entity_type="credential", entity_id=cred.id, details={"name": body.name, "auth_type": body.auth_type.value})
    db.commit()
    return cred


@router.put("/credentials/{cred_id}", response_model=CredentialOut)
def rotate_cred(cred_id: str, body: CredentialIn, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    cred = db.get(Credential, cred_id)
    if not cred:
        raise HTTPException(404, "Credential not found")
    project = load_project(db, cred.project_id, p, Role.EDITOR)
    old_ref = cred.secret_ref
    cred.secret_ref = secret_store.put(db, project.org_id, _secret_payload(body))
    cred.name, cred.auth_type, cred.config = body.name, body.auth_type.value, _config(body)
    cred.rotated_at = datetime.now(timezone.utc)
    secret_store.delete(db, old_ref)
    for s in db.scalars(select(AuthSession).where(AuthSession.credential_id == cred.id)):
        secret_store.delete(db, s.secret_ref)
        db.delete(s)
    audit(db, action="credential.rotated", actor=p.actor(), org_id=p.org_id, project_id=project.id,
          entity_type="credential", entity_id=cred.id)
    db.commit()
    return cred


@router.delete("/credentials/{cred_id}", status_code=204)
def delete_cred(cred_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    cred = db.get(Credential, cred_id)
    if not cred:
        raise HTTPException(404, "Credential not found")
    load_project(db, cred.project_id, p, Role.EDITOR)
    for s in db.scalars(select(AuthSession).where(AuthSession.credential_id == cred.id)):
        secret_store.delete(db, s.secret_ref)
    secret_store.delete(db, cred.secret_ref)
    audit(db, action="credential.deleted", actor=p.actor(), org_id=p.org_id, project_id=cred.project_id,
          entity_type="credential", entity_id=cred.id)
    db.delete(cred)
    db.commit()


@router.post("/credentials/{cred_id}/test")
def test_cred(cred_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Auth session setup: performs the configured login in an isolated browser and caches a short-lived session."""
    cred = db.get(Credential, cred_id)
    if not cred:
        raise HTTPException(404, "Credential not found")
    project = load_project(db, cred.project_id, p, Role.EDITOR)
    target = db.scalars(select(Target).where(Target.project_id == project.id)).first()
    if not target or not target.authorization_confirmed:
        raise HTTPException(409, "Confirm testing authorization for the target before using credentials against it")
    auth = build_auth_config(db, cred)
    if cred.auth_type not in ("form_login", "storage_state", "recorded"):
        return {"ok": True, "message": "Credential stored; it is applied to every request at execution time"}
    scope = Scope(allowed_domains=target.allowed_domains, excluded_paths=target.excluded_paths)
    env = db.scalars(select(Environment).where(Environment.credential_id == cred.id)).first()
    state, msg = get_session_state(db, cred, auth, scope, env.id if env else None, force_refresh=True)
    audit(db, action="credential.tested", actor=p.actor(), org_id=p.org_id, project_id=project.id, entity_type="credential",
          entity_id=cred.id, details={"ok": bool(state)})
    db.commit()
    return {"ok": bool(state), "message": msg, "cookies_captured": len((state or {}).get("cookies", []))}
