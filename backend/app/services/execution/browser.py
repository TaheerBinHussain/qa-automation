"""Shared Playwright plumbing: isolated contexts, scope enforcement, auth, and telemetry collectors."""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from playwright.async_api import Browser, BrowserContext, Page, Playwright, Request, Route

from app.core.config import settings
from app.core.redaction import redact_text
from app.services.scope import TRACKING_HOST, Scope

logger = logging.getLogger(__name__)

BROWSER_LAUNCH_ARGS = ["--disable-dev-shm-usage", "--no-first-run", "--disable-background-networking",
                       "--disable-extensions", "--disable-sync", "--metrics-recording-only"]


@dataclass
class AuthConfig:
    """Resolved (decrypted) auth material. Lives only in worker memory; never serialized or sent to the LLM."""

    auth_type: str = "none"
    username: str = ""
    password: str = ""
    token: str = ""
    header_name: str = "Authorization"
    cookies: list[dict] = field(default_factory=list)
    storage_state: dict | None = None
    login_url: str = ""
    username_selector: str = ""
    password_selector: str = ""
    submit_selector: str = ""
    success_url_contains: str = ""
    success_selector: str = ""

    def secret_values(self) -> list[str]:
        vals = [self.password, self.token]
        vals += [c.get("value", "") for c in self.cookies]
        return [v for v in vals if v]


async def launch_browser(pw: Playwright, browser_name: str = "chromium") -> Browser:
    engine = {"chromium": pw.chromium, "firefox": pw.firefox, "webkit": pw.webkit}.get(browser_name, pw.chromium)
    kwargs: dict[str, Any] = {"headless": settings.browser_headless}
    if engine is pw.chromium:
        kwargs["args"] = BROWSER_LAUNCH_ARGS
    return await engine.launch(**kwargs)


async def new_isolated_context(
    browser: Browser,
    scope: Scope,
    *,
    auth: AuthConfig | None = None,
    viewport: tuple[int, int] = (1366, 768),
    record_video_dir: str | None = None,
    user_agent_suffix: str = "QAPlatformBot/1.0",
) -> BrowserContext:
    """Every test / crawl gets a brand-new context: no shared cookies, storage or cache."""
    kwargs: dict[str, Any] = {
        "viewport": {"width": viewport[0], "height": viewport[1]},
        "ignore_https_errors": False,
        "accept_downloads": False,
        "service_workers": "block",  # service workers could bypass request routing
        "java_script_enabled": True,
    }
    ua = None
    if user_agent_suffix:
        default_ua = await _default_user_agent(browser)
        ua = f"{default_ua} {user_agent_suffix}" if default_ua else None
    if ua:
        kwargs["user_agent"] = ua
    if record_video_dir:
        kwargs["record_video_dir"] = record_video_dir
        # Keep the viewport's aspect ratio (scaling only down, never stretching) so recordings are not distorted.
        scale = min(1.0, 1280 / viewport[0], 800 / viewport[1])
        kwargs["record_video_size"] = {"width": int(viewport[0] * scale) // 2 * 2, "height": int(viewport[1] * scale) // 2 * 2}
    if auth:
        if auth.auth_type == "http_basic" and auth.username:
            kwargs["http_credentials"] = {"username": auth.username, "password": auth.password}
        if auth.auth_type == "bearer_token" and auth.token:
            value = auth.token if auth.header_name.lower() != "authorization" or auth.token.lower().startswith(("bearer ", "basic ", "token ")) \
                else f"Bearer {auth.token}"
            kwargs["extra_http_headers"] = {auth.header_name: value}
        if auth.storage_state:
            kwargs["storage_state"] = auth.storage_state
    context = await browser.new_context(**kwargs)
    context.set_default_timeout(settings.step_timeout_ms_default)
    context.set_default_navigation_timeout(settings.navigation_timeout_ms_default)
    if auth and auth.auth_type == "cookies" and auth.cookies:
        await context.add_cookies([_normalize_cookie(c, scope) for c in auth.cookies])

    async def _guard(route: Route, request: Request) -> None:
        url = request.url
        if scope.is_url_allowed(url):
            await route.continue_()
        else:
            scope.record_block(url, request.resource_type)
            await route.abort("blockedbyclient")

    await context.route("**/*", _guard)
    return context


_UA_CACHE: dict[str, str] = {}


async def _default_user_agent(browser: Browser) -> str:
    key = browser.browser_type.name
    if key not in _UA_CACHE:
        ctx = await browser.new_context()
        page = await ctx.new_page()
        try:
            _UA_CACHE[key] = await page.evaluate("navigator.userAgent")
        finally:
            await ctx.close()
    return _UA_CACHE[key]


def _normalize_cookie(c: dict, scope: Scope) -> dict:
    cookie = {"name": c["name"], "value": c["value"], "path": c.get("path", "/")}
    if c.get("url"):
        cookie["url"] = c["url"]
    else:
        cookie["domain"] = c.get("domain") or (scope.allowed_domains[0].lstrip("*.") if scope.allowed_domains else "")
    for k in ("httpOnly", "secure", "sameSite", "expires"):
        if k in c:
            cookie[k] = c[k]
    return cookie


# Analytics / telemetry beacons: their failures are invisible to users (often they reject automated browsers),
# so they are kept out of the site's HTTP-error and console-error checks.
TELEMETRY_URL = re.compile(r"/monorail/|/\.well-known/shopify/|/(g|j|api)/collect\b|/collect\?|/v1/(traces|metrics|logs)\b|/otlp|"
                           r"/web-pixels|/wpm/|/_vercel/(insights|speed-insights)|/cdn-cgi/rum|/beacon\b|/api/ingest|/rum\?", re.I)
CONSOLE_NOISE = re.compile(r"Suppressed error while exporting metrics|Provider's accounts list is empty|\bFedCM\b|\[GSI_LOGGER\]", re.I)
FETCH_FAILED = re.compile(r"^(Uncaught \(in promise\) )?(TypeError: )?Failed to fetch\b", re.I)


def is_telemetry(url: str, resource_type: str = "") -> bool:
    if resource_type in ("beacon", "ping"):
        return True
    host = urlparse(url).hostname or ""
    return bool(TELEMETRY_URL.search(url) or TRACKING_HOST.search(host))


@dataclass
class PageTelemetry:
    """Collects console errors/warnings, page errors, failed requests and API calls for one page/context."""

    console: list[dict] = field(default_factory=list)
    network_failures: list[dict] = field(default_factory=list)
    api_calls: list[dict] = field(default_factory=list)
    last_document_status: int | None = None
    secrets: list[str] = field(default_factory=list)
    _t0: float = field(default_factory=time.monotonic)

    def _ts(self) -> int:
        return int((time.monotonic() - self._t0) * 1000)

    def attach(self, page: Page) -> None:
        page.on("console", self._on_console)
        page.on("pageerror", self._on_pageerror)
        page.on("response", self._on_response)
        page.on("requestfailed", self._on_requestfailed)
        page.on("request", self._on_request)
        page.on("requestfinished", self._on_request_done)

    # --- in-flight tracking so assertions never run before async XHR/fetch responses arrive ---
    _inflight: set = field(default_factory=set)
    _last_activity: float = field(default_factory=time.monotonic)

    def _on_request(self, req) -> None:
        if req.resource_type in ("xhr", "fetch", "document", "script", "eventsource") or req.method != "GET":
            self._inflight.add(req)
            self._last_activity = time.monotonic()

    def _on_request_done(self, req) -> None:
        self._inflight.discard(req)
        self._last_activity = time.monotonic()

    async def wait_for_quiet(self, page: Page, idle_ms: int = 400, timeout_ms: int = 6000) -> bool:
        """Wait until no tracked request has been in flight for `idle_ms` (bounded by `timeout_ms`)."""
        deadline = time.monotonic() + timeout_ms / 1000
        # Give event handlers triggered by the last action a moment to start their requests.
        await page.wait_for_timeout(120)
        while time.monotonic() < deadline:
            if not self._inflight and (time.monotonic() - self._last_activity) * 1000 >= idle_ms:
                return True
            await page.wait_for_timeout(50)
        return False

    def _clean(self, text: str) -> str:
        return redact_text(text, extra_secrets=self.secrets)[:2000]

    def _on_console(self, msg) -> None:
        # Resources we blocked ourselves (outside the testing scope) are not application errors.
        if "ERR_BLOCKED_BY_CLIENT" in (msg.text or ""):
            return
        if msg.type in ("error", "warning") and len(self.console) < 300:
            loc = msg.location or {}
            self.console.append({"type": msg.type, "text": self._clean(msg.text), "url": self._clean(loc.get("url", "")),
                                 "t_ms": self._ts()})

    def _on_pageerror(self, err) -> None:
        if len(self.console) < 300:
            self.console.append({"type": "pageerror", "text": self._clean(str(err)), "t_ms": self._ts()})

    def _on_response(self, response) -> None:
        req = response.request
        status = response.status
        try:
            if req.is_navigation_request() and req.frame.parent_frame is None:
                self.last_document_status = status
        except Exception:
            pass
        entry = {"method": req.method, "url": self._clean(_strip_query_secrets(response.url)), "status": status,
                 "resource_type": req.resource_type, "t_ms": self._ts()}
        if req.resource_type in ("xhr", "fetch") and len(self.api_calls) < 300:
            self.api_calls.append(entry)
        if status >= 400 and len(self.network_failures) < 300 and not is_telemetry(response.url, req.resource_type):
            self.network_failures.append(entry)

    def _on_requestfailed(self, req) -> None:
        self._on_request_done(req)
        failure = req.failure or ""
        if "blockedbyclient" in str(failure).lower() or "ERR_BLOCKED_BY_CLIENT" in str(failure):
            return  # recorded separately as scope blocks
        if len(self.network_failures) < 300 and not is_telemetry(req.url, req.resource_type):
            self.network_failures.append({"method": req.method, "url": self._clean(_strip_query_secrets(req.url)),
                                          "status": None, "error": self._clean(str(failure)),
                                          "resource_type": req.resource_type, "t_ms": self._ts()})

    def console_errors(self) -> list[dict]:
        """Script errors only. 'Failed to load resource' messages are network failures (missing image, favicon...),
        reported once by the image/link audits and network logs instead of failing every test on the page."""
        # A bare "Failed to fetch" with no failed first-party fetch/XHR was a request we blocked or an analytics beacon.
        real_fetch_failure = any(n.get("resource_type") in ("fetch", "xhr") for n in self.network_failures)
        return [c for c in self.console if c["type"] in ("error", "pageerror")
                and not c.get("text", "").startswith("Failed to load resource")
                and not CONSOLE_NOISE.search(c.get("text", ""))
                and (real_fetch_failure or not FETCH_FAILED.search(c.get("text", "")))
                # The platform blocks service workers (they could bypass scope routing); the resulting error is ours.
                and not ("serviceWorker" in c.get("text", "") and "sandboxed" in c.get("text", ""))]


def _strip_query_secrets(url: str) -> str:
    p = urlparse(url)
    return url if not p.query else redact_text(url)


async def perform_form_login(page: Page, auth: AuthConfig, timeout_ms: int = 20000) -> tuple[bool, str]:
    """Log in through the application's own login form. Returns (success, message). Credentials never logged."""
    if not auth.login_url:
        return False, "Form login requires a login URL"
    await page.goto(auth.login_url, wait_until="domcontentloaded", timeout=timeout_ms)
    user_sel = auth.username_selector or (
        "input[type=email], input[name*=user i], input[name*=email i], input[id*=user i], input[id*=email i], "
        "input[autocomplete=username], input[type=text]")
    pass_sel = auth.password_selector or "input[type=password]"
    try:
        await page.locator(user_sel).first.fill(auth.username, timeout=timeout_ms)
        await page.locator(pass_sel).first.fill(auth.password, timeout=timeout_ms)
        if auth.submit_selector:
            await page.locator(auth.submit_selector).first.click(timeout=timeout_ms)
        else:
            submit = page.locator("button[type=submit], input[type=submit]")
            if await submit.count():
                await submit.first.click(timeout=timeout_ms)
            else:
                await page.locator(pass_sel).first.press("Enter")
        try:
            await page.wait_for_load_state("networkidle", timeout=min(timeout_ms, 10000))
        except Exception:
            pass
        if auth.success_selector:
            await page.locator(auth.success_selector).first.wait_for(state="visible", timeout=timeout_ms)
        elif auth.success_url_contains:
            await page.wait_for_url(f"**{auth.success_url_contains}**", timeout=timeout_ms)
        else:
            # Heuristic: still showing a password field on the login URL => failed
            if await page.locator(pass_sel).count() and page.url.rstrip("/") == auth.login_url.rstrip("/"):
                return False, "Login form still displayed after submit (credentials may be invalid)"
        return True, "Authenticated"
    except Exception as exc:
        return False, f"Login failed: {redact_text(str(exc), extra_secrets=auth.secret_values())[:300]}"
