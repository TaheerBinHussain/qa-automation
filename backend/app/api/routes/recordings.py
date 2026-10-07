"""Record login: a live browser in the dashboard where a person signs in once (see services/login_recording.py)."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import Principal, get_principal, load_project
from app.core.config import settings
from app.db.session import get_db
from app.models import AuthSession, Credential, Environment, Target
from app.models.enums import Role
from app.services.audit import audit
from app.services.login_recording import VIEWPORT, public_steps, recordings
from app.services.scope import Scope
from app.services.secrets import secret_store

router = APIRouter(tags=["login recording"])


class RecordingIn(BaseModel):
    environment_id: str | None = None
    start_url: str | None = Field(default=None, max_length=2000)


class InputIn(BaseModel):
    type: str = Field(pattern="^(click|type|key|scroll|back|goto|select)$")
    value: str = Field(default="", max_length=500)
    x: float = 0
    y: float = 0
    dy: float = 0
    text: str = Field(default="", max_length=500)
    key: str = Field(default="", max_length=20)
    url: str = Field(default="", max_length=2000)


class SaveIn(BaseModel):
    name: str = Field(default="Recorded login", min_length=1, max_length=120)


def _rec(rec_id: str, p: Principal):
    r = recordings.get(rec_id, p.org_id)
    if not r:
        raise HTTPException(404, "This login recording has ended; start a new one")
    return r


@router.post("/projects/{project_id}/login-recordings", status_code=201)
async def start_recording(project_id: str, body: RecordingIn, p: Principal = Depends(get_principal),
                          db: Session = Depends(get_db)):
    project = load_project(db, project_id, p, Role.EDITOR)
    target = db.scalars(select(Target).where(Target.project_id == project.id)).first()
    if not target or not target.authorization_confirmed:
        raise HTTPException(409, "Confirm testing authorization for the target before recording a login")
    env = db.get(Environment, body.environment_id) if body.environment_id else db.get(Environment, target.environment_id)
    if not env or env.project_id != project.id:
        raise HTTPException(422, "Environment not found")
    scope = Scope(allowed_domains=list(target.allowed_domains or []), excluded_paths=list(target.excluded_paths or []),
                  allow_private=settings.allow_private_network_targets,
                  allow_static_assets=bool((project.settings or {}).get("auto_allow_asset_hosts", True)),
                  allow_site_family=bool((project.settings or {}).get("auto_allow_site_hosts", True)))
    start = (body.start_url or "").strip() or target.url
    if not start.lower().startswith(("http://", "https://")):
        raise HTTPException(422, "The start page must be a web address (https://…) or left empty. Type the user name "
                                 "and password in the browser window after it opens, not here.")
    if not scope.is_url_allowed(start):
        raise HTTPException(422, "The start address must be inside the project's allowed domains")
    try:
        rec = await recordings.start(org_id=p.org_id, project_id=project.id, environment_id=env.id, user_id=p.user_id,
                                     start_url=start, scope=scope)
    except RuntimeError as exc:
        raise HTTPException(429, str(exc))
    except Exception as exc:
        raise HTTPException(502, f"The page could not be opened: {str(exc).splitlines()[0][:200]}")
    audit(db, action="login_recording.started", actor=p.actor(), org_id=p.org_id, project_id=project.id,
          entity_type="environment", entity_id=env.id, details={"start_url": start})
    db.commit()
    return {"id": rec.id, "width": VIEWPORT[0], "height": VIEWPORT[1]}


@router.get("/login-recordings/{rec_id}/frame")
async def recording_frame(rec_id: str, p: Principal = Depends(get_principal)):
    r = _rec(rec_id, p)
    try:
        img = await r.frame()
    except Exception as exc:
        raise HTTPException(502, f"The browser view could not be captured: {str(exc).splitlines()[0][:120]}")
    return Response(img, media_type="image/jpeg", headers={"Cache-Control": "no-store", "X-Page-Url": r.page.url[:500],
                                                           "X-Steps": str(len(r.steps))})


@router.post("/login-recordings/{rec_id}/input")
async def recording_input(rec_id: str, body: InputIn, p: Principal = Depends(get_principal)):
    r = _rec(rec_id, p)
    try:
        out = await r.act(body.model_dump())
        if out:
            return out  # a dropdown was clicked: its options, for the dashboard to show
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    except Exception as exc:
        raise HTTPException(502, f"The browser did not accept that: {str(exc).splitlines()[0][:120]}")
    return Response(status_code=204)


@router.post("/login-recordings/{rec_id}/save")
async def save_recording(rec_id: str, body: SaveIn, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    r = _rec(rec_id, p)
    project = load_project(db, r.project_id, p, Role.EDITOR)
    try:
        recorded = await r.finish()
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    env = db.get(Environment, r.environment_id)
    now = datetime.now(timezone.utc)
    config = {"login_url": recorded["start_url"], "check_url": recorded["check"]["url"], "recorded_at": now.isoformat(),
              "steps": public_steps(recorded["steps"])}
    ref = secret_store.put(db, project.org_id, {"recorded": recorded})
    cred = db.get(Credential, env.credential_id) if env.credential_id else None
    if cred and cred.auth_type == "recorded":  # recording again replaces the old recording, sessions included
        old = cred.secret_ref
        cred.secret_ref, cred.config, cred.name, cred.rotated_at = ref, config, body.name, now
        secret_store.delete(db, old)
        for s in db.scalars(select(AuthSession).where(AuthSession.credential_id == cred.id)):
            secret_store.delete(db, s.secret_ref)
            db.delete(s)
    else:
        cred = Credential(project_id=project.id, name=body.name, auth_type="recorded", secret_ref=ref, config=config,
                          created_by=p.user_id)
        db.add(cred)
        db.flush()
        env.credential_id = cred.id
    cred.last_verified_at, cred.last_verification_status = now, "ok (just recorded)"
    audit(db, action="login_recording.saved", actor=p.actor(), org_id=p.org_id, project_id=project.id,
          entity_type="credential", entity_id=cred.id, details={"steps": len(recorded["steps"]),
                                                                "check_url": recorded["check"]["url"]})
    db.commit()
    await recordings.cancel(rec_id)
    return {"credential_id": cred.id, "steps": config["steps"], "check_url": config["check_url"]}


@router.delete("/login-recordings/{rec_id}", status_code=204)
async def cancel_recording(rec_id: str, p: Principal = Depends(get_principal)):
    _rec(rec_id, p)
    await recordings.cancel(rec_id)
    return Response(status_code=204)
