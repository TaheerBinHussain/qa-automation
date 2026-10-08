"""Credential resolution and short-lived authenticated sessions.

Decrypted credential material only ever exists in worker memory for the duration of a job.
Form-login sessions are cached as encrypted, expiring storage states (short-lived tokens).
"""
from __future__ import annotations

import asyncio
import re
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import AuthSession, Credential, Project
from app.services.execution.browser import (AuthConfig, full_storage_state, launch_browser, new_isolated_context,
                                           perform_form_login, wait_for_stable)
from app.services.scope import Scope
from app.services.secrets import secret_store

logger = logging.getLogger(__name__)


def build_auth_config(db: Session, cred: Credential | None) -> AuthConfig | None:
    if cred is None or cred.auth_type == "none":
        return None
    secret = secret_store.get(db, cred.secret_ref)
    cfg = cred.config or {}
    user, pw = secret.get("username", ""), secret.get("password", "")
    if cred.auth_type == "recorded" and not (user or pw):
        # {{credential.username}} / {{credential.password}} in login tests: what was typed when the login was recorded
        # (proof: saucedemo's "Login with valid credentials" typed empty values and became a false Critical defect).
        steps = (secret.get("recorded") or {}).get("steps") or []
        user = next((s.get("value", "") for s in steps if s.get("action") == "fill" and not s.get("secret")), "")
        pw = next((s.get("value", "") for s in steps if s.get("action") == "fill" and s.get("secret")), "")
    return AuthConfig(
        auth_type=cred.auth_type, username=user, password=pw,
        token=secret.get("token", ""), header_name=cfg.get("header_name") or "Authorization",
        cookies=secret.get("cookies", []) or [], storage_state=secret.get("storage_state"),
        login_url=cfg.get("login_url", ""), username_selector=cfg.get("username_selector", ""),
        password_selector=cfg.get("password_selector", ""), submit_selector=cfg.get("submit_selector", ""),
        success_url_contains=cfg.get("success_url_contains", ""), success_selector=cfg.get("success_selector", ""),
        recorded=secret.get("recorded"),
    )


async def _login_storage_state(auth: AuthConfig, scope: Scope, browser_name: str = "chromium") -> tuple[dict | None, str]:
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await launch_browser(pw, browser_name)
        try:
            ctx = await new_isolated_context(browser, scope)
            page = await ctx.new_page()
            ok, msg = await perform_form_login(page, auth)
            state = await full_storage_state(ctx) if ok else None
            await ctx.close()
            return state, msg
        finally:
            await browser.close()


def saved_session_problem(state: dict | None, now: datetime | None = None) -> str:
    """Why a saved signed-in session cannot work ('' if it may): empty, or every cookie already expired."""
    if not state or not (state.get("cookies") or state.get("origins")):
        return "The saved signed-in session is empty"
    now = now or datetime.now(timezone.utc)
    cookies = state.get("cookies") or []
    expiring = [c.get("expires", -1) for c in cookies if (c.get("expires") or -1) > 0]
    if cookies and len(expiring) == len(cookies) and max(expiring) < now.timestamp():
        when = datetime.fromtimestamp(max(expiring), timezone.utc).strftime("%Y-%m-%d")
        return f"The saved signed-in session expired on {when}; export a fresh one"
    return ""


def session_cookie_expired(state: dict | None, now: datetime | None = None) -> bool:
    """A cached session one of whose cookies has already expired (or will within a minute): sign in again."""
    now = now or datetime.now(timezone.utc)
    return any(0 < (c.get("expires") or -1) < now.timestamp() + 60 for c in (state or {}).get("cookies") or [])


async def _check_saved_session(state: dict, check_url: str, scope: Scope) -> str:
    """Open a signed-in-only page with the saved session: a login form there means it no longer works."""
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await launch_browser(pw, "chromium")
        try:
            ctx = await new_isolated_context(browser, scope, auth=AuthConfig(auth_type="storage_state", storage_state=state))
            page = await ctx.new_page()
            await page.goto(check_url, wait_until="domcontentloaded", timeout=30000)
            await wait_for_stable(page, 300, 4000)  # a single-page app draws its login form after load
            if await page.locator("input[type=password]").count() or re.search(r"log[-_]?in|sign[-_]?in|auth", page.url, re.I):
                return "The saved signed-in session no longer works (the check page shows a login form); export a fresh one"
            return ""
        finally:
            await browser.close()


def get_session_state(db: Session, cred: Credential, auth: AuthConfig, scope: Scope, environment_id: str | None,
                      *, force_refresh: bool = False) -> tuple[dict | None, str]:
    """Return (storage_state, message) for session-based auth, reusing a non-expired cached session."""
    if auth.auth_type == "storage_state":
        problem = saved_session_problem(auth.storage_state)
        check_url = (cred.config or {}).get("check_url")
        if not problem and check_url:
            problem = asyncio.run(_check_saved_session(auth.storage_state, check_url, scope))
        cred.last_verified_at = datetime.now(timezone.utc)
        cred.last_verification_status = "ok" if not problem else "failed: session expired"
        return (None, problem) if problem else (auth.storage_state, "Using supplied storage state")
    if auth.auth_type == "recorded":
        return _recorded_session(db, cred, auth, scope, environment_id)
    if auth.auth_type != "form_login":
        return None, ""
    now = datetime.now(timezone.utc)
    if not force_refresh:
        cached = db.scalars(select(AuthSession).where(AuthSession.credential_id == cred.id,
                                                      AuthSession.environment_id == environment_id,
                                                      AuthSession.expires_at > now)
                            .order_by(AuthSession.created_at.desc())).first()
        if cached:
            try:
                state = secret_store.get(db, cached.secret_ref).get("storage_state")
                # The site may end a session long before the platform's cache does (saucedemo: 10 minutes).
                # The site may also end it with no expiry date on the cookie (a server-side token: release bar round
                # 2, site 3, automationintesting.online). Reused only if the login page no longer asks for a login.
                if not session_cookie_expired(state, now) and auth.login_url and not asyncio.run(
                        _check_saved_session(state, auth.login_url, scope)):
                    return state, "Reused cached session"
            except KeyError:
                pass
    state, msg = asyncio.run(_login_storage_state(auth, scope))
    cred.last_verified_at = now
    cred.last_verification_status = "ok" if state else f"failed: {msg[:30]}"
    if state:
        project = db.get(Project, cred.project_id)
        ttl = timedelta(minutes=settings.auth_session_ttl_minutes)
        expires = now + ttl
        soonest = [c["expires"] for c in (state.get("cookies") or []) if (c.get("expires") or -1) > 0]
        if soonest:  # never cached past the moment the site itself ends the session
            expires = min(expires, datetime.fromtimestamp(min(soonest), timezone.utc) - timedelta(seconds=60))
        ref = secret_store.put(db, project.org_id, {"storage_state": state}, ttl=ttl)
        db.add(AuthSession(credential_id=cred.id, environment_id=environment_id, secret_ref=ref, expires_at=expires))
    db.flush()
    return state, msg


def _cache_session(db: Session, cred: Credential, state: dict, environment_id: str | None, now: datetime) -> None:
    project = db.get(Project, cred.project_id)
    ttl = timedelta(minutes=settings.auth_session_ttl_minutes)
    ref = secret_store.put(db, project.org_id, {"storage_state": state}, ttl=ttl)
    db.add(AuthSession(credential_id=cred.id, environment_id=environment_id, secret_ref=ref, expires_at=now + ttl))


def _recorded_session(db: Session, cred: Credential, auth: AuthConfig, scope: Scope,
                      environment_id: str | None) -> tuple[dict | None, str]:
    """Record login: the newest session (renewed or as recorded) if its health check passes, else a replay of the
    recorded steps. No AI and no guessing: when both fail the user is asked to record again."""
    from app.services.login_recording import ensure_session

    now = datetime.now(timezone.utc)
    cached = db.scalars(select(AuthSession).where(AuthSession.credential_id == cred.id,
                                                  AuthSession.environment_id == environment_id,
                                                  AuthSession.expires_at > now)
                        .order_by(AuthSession.created_at.desc())).first()
    state = None
    if cached:
        try:
            state = secret_store.get(db, cached.secret_ref).get("storage_state")
        except KeyError:
            state = None
    state = state or (auth.recorded or {}).get("storage_state")
    if not auth.recorded:
        return None, "The recorded login is missing; record the login again in Setup → Credentials"
    new, how, problem = asyncio.run(ensure_session(auth.recorded, state, scope))
    cred.last_verified_at = now
    if not new:
        cred.last_verification_status = "needs re-recording"
        return None, problem
    cred.last_verification_status = "ok" if how == "saved" else "ok (renewed by replaying the recording)"
    if how == "renewed" or not cached:
        _cache_session(db, cred, new, environment_id, now)
    db.flush()
    return new, ("Recorded session works" if how == "saved" else "Recorded login replayed: session renewed")
