"""Credential resolution and short-lived authenticated sessions.

Decrypted credential material only ever exists in worker memory for the duration of a job.
Form-login sessions are cached as encrypted, expiring storage states (short-lived tokens).
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import AuthSession, Credential, Project
from app.services.execution.browser import AuthConfig, launch_browser, new_isolated_context, perform_form_login
from app.services.scope import Scope
from app.services.secrets import secret_store

logger = logging.getLogger(__name__)


def build_auth_config(db: Session, cred: Credential | None) -> AuthConfig | None:
    if cred is None or cred.auth_type == "none":
        return None
    secret = secret_store.get(db, cred.secret_ref)
    cfg = cred.config or {}
    return AuthConfig(
        auth_type=cred.auth_type, username=secret.get("username", ""), password=secret.get("password", ""),
        token=secret.get("token", ""), header_name=cfg.get("header_name") or "Authorization",
        cookies=secret.get("cookies", []) or [], storage_state=secret.get("storage_state"),
        login_url=cfg.get("login_url", ""), username_selector=cfg.get("username_selector", ""),
        password_selector=cfg.get("password_selector", ""), submit_selector=cfg.get("submit_selector", ""),
        success_url_contains=cfg.get("success_url_contains", ""), success_selector=cfg.get("success_selector", ""),
    )


async def _login_storage_state(auth: AuthConfig, scope: Scope, browser_name: str = "chromium") -> tuple[dict | None, str]:
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await launch_browser(pw, browser_name)
        try:
            ctx = await new_isolated_context(browser, scope)
            page = await ctx.new_page()
            ok, msg = await perform_form_login(page, auth)
            state = await ctx.storage_state() if ok else None
            await ctx.close()
            return state, msg
        finally:
            await browser.close()


def get_session_state(db: Session, cred: Credential, auth: AuthConfig, scope: Scope, environment_id: str | None,
                      *, force_refresh: bool = False) -> tuple[dict | None, str]:
    """Return (storage_state, message) for session-based auth, reusing a non-expired cached session."""
    if auth.auth_type == "storage_state":
        return auth.storage_state, "Using supplied storage state"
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
                return secret_store.get(db, cached.secret_ref).get("storage_state"), "Reused cached session"
            except KeyError:
                pass
    state, msg = asyncio.run(_login_storage_state(auth, scope))
    cred.last_verified_at = now
    cred.last_verification_status = "ok" if state else f"failed: {msg[:30]}"
    if state:
        project = db.get(Project, cred.project_id)
        ttl = timedelta(minutes=settings.auth_session_ttl_minutes)
        ref = secret_store.put(db, project.org_id, {"storage_state": state}, ttl=ttl)
        db.add(AuthSession(credential_id=cred.id, environment_id=environment_id, secret_ref=ref, expires_at=now + ttl))
    db.flush()
    return state, msg
