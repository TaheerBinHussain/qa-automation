"""Shared Playwright plumbing: isolated contexts, scope enforcement, auth, and telemetry collectors."""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from playwright.async_api import Browser, BrowserContext, Page, Playwright, Request, Route

from app.core.config import settings
from app.core.redaction import redact_text
from app.services.execution.origin import FIRST_PARTY, UNKNOWN, OriginClassifier
from app.services.scope import Scope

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
    recorded: dict | None = None  # Record login: start_url, steps (with typed values), check

    def secret_values(self) -> list[str]:
        vals = [self.password, self.token]
        vals += [c.get("value", "") for c in self.cookies]
        vals += [st.get("value", "") for st in (self.recorded or {}).get("steps", []) if st.get("secret")]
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
    user_agent_suffix: str = "",
    locale: str = "en-US",
) -> BrowserContext:
    """Every test / crawl gets a brand-new context: no shared cookies, storage or cache.

    The profile matches a regular desktop browser (no "HeadlessChrome" token, a real locale), because sites and
    platforms throttle or degrade obvious automation, which produces failures that real visitors never see.
    """
    kwargs: dict[str, Any] = {
        "viewport": {"width": viewport[0], "height": viewport[1]},
        "ignore_https_errors": False,
        "accept_downloads": False,
        # Kept blocked: requests made by a service worker bypass context.route, i.e. the scope allowlist.
        "service_workers": "block",
        "java_script_enabled": True,
        "locale": locale or "en-US",
    }
    ua = realistic_user_agent(await _default_user_agent(browser))
    if ua:
        kwargs["user_agent"] = f"{ua} {user_agent_suffix}".strip()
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
            kwargs["storage_state"] = {k: v for k, v in auth.storage_state.items() if k in ("cookies", "origins")}
    context = await browser.new_context(**kwargs)
    session_storage = (auth.storage_state or {}).get("session_storage") if auth else None
    if session_storage:
        # Apps that keep the sign-in in sessionStorage (release proof: Toolshop): a browser session cannot carry it, so
        # it is put back before the page's own scripts run, on the same origin only.
        await context.add_init_script(
            "(d => { try { const s = d[location.origin]; if (s && !sessionStorage.length) "
            "for (const [k, v] of Object.entries(s)) sessionStorage.setItem(k, v); } catch (e) {} })("
            + json.dumps(session_storage) + ")")
    context.set_default_timeout(settings.step_timeout_ms_default)
    context.set_default_navigation_timeout(settings.navigation_timeout_ms_default)
    if auth and auth.auth_type == "cookies" and auth.cookies:
        await context.add_cookies([_normalize_cookie(c, scope) for c in auth.cookies])

    async def _guard(route: Route, request: Request) -> None:
        url = request.url
        if scope.is_request_allowed(url, request.resource_type, request.method):
            await route.continue_()
        else:
            scope.record_block(url, request.resource_type)
            await route.abort("blockedbyclient")

    await context.route("**/*", _guard)
    return context


_UA_CACHE: dict[str, str] = {}


def realistic_user_agent(default_ua: str) -> str:
    """The browser's own user agent without the headless marker (same engine, same version)."""
    return (default_ua or "").replace("HeadlessChrome/", "Chrome/")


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


# A bare "Failed to fetch" rejection with no failed first-party fetch/XHR came from a beacon or a request we blocked.
FETCH_FAILED = re.compile(r"^(Uncaught \(in promise\) )?(TypeError: )?Failed to fetch\b", re.I)
# Requests the browser cancelled (navigation away, keepalive beacons on unload). Not a failure of the resource.
ABORTED = re.compile(r"ERR_ABORTED|NS_BINDING_ABORTED|\bcancell?ed\b", re.I)
# First-party resources a page needs to work. Images, fonts and media are covered by the image/link audits instead.
REQUIRED_RESOURCE_TYPES = {"script", "stylesheet"}
_MAX_ENTRIES = 1000


def rate_limit_reason(status: int | None, headers: dict[str, str] | None) -> str:
    """Why a response looks like rate limiting / bot protection rather than an application error ('' if it does not)."""
    h = {k.lower(): v for k, v in (headers or {}).items()}
    if status == 429:
        return "HTTP 429 Too Many Requests (rate limited)"
    if h.get("cf-mitigated"):
        return f"HTTP {status} bot challenge (cf-mitigated: {h['cf-mitigated']})"
    if status in (403, 503) and "retry-after" in h:
        return f"HTTP {status} with Retry-After: {h['retry-after']} (temporarily refused)"
    return ""


@dataclass
class PageTelemetry:
    """Records every console message, uncaught exception and failed request of one page/context, labelled by origin.

    Only first-party problems are exposed as failures (`network_failures`, `console_errors()`); everything else is
    available as `observations()` so noisy third parties and platform telemetry are visible but never fail a test.
    """

    console: list[dict] = field(default_factory=list)
    requests_failed: list[dict] = field(default_factory=list)
    api_calls: list[dict] = field(default_factory=list)
    last_document_status: int | None = None
    last_document_url: str = ""
    last_document_headers: dict[str, str] = field(default_factory=dict)
    secrets: list[str] = field(default_factory=list)
    classifier: OriginClassifier | None = None
    # Errors the page already had before any test acted (see execution/baseline.py). Flaky ones never count;
    # stable ones count only when `report_baseline` (page-load and regression-guard tests).
    baseline: Any = None
    report_baseline: bool = False
    # Scripts the platform itself blocked; a page error on that page may be their consequence, not the site's fault.
    blocked_scripts: list[dict] = field(default_factory=list)
    _page: Any = None
    _t0: float = field(default_factory=time.monotonic)

    def _ts(self) -> int:
        return int((time.monotonic() - self._t0) * 1000)

    def _where(self) -> str:
        try:
            return self._page.url if self._page is not None else ""
        except Exception:
            return ""

    def _baseline_status(self, e: dict, kind: str) -> str:
        if not self.baseline:
            return ""
        from app.services.execution.baseline import console_signature, request_signature

        sig = request_signature(e) if kind == "request" else console_signature(e)
        return self.baseline.status(sig, e.get("page") or self.last_document_url)

    def _counts(self, e: dict, kind: str) -> bool:
        st = self._baseline_status(e, kind)
        return st == "" or (st == "stable" and self.report_baseline)

    def attach(self, page: Page) -> None:
        self._page = page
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
        if self.classifier is not None:
            self.classifier.observe_url(req.url)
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
        # Resources we blocked ourselves (outside the testing scope) are recorded as scope blocks instead.
        if "ERR_BLOCKED_BY_CLIENT" in (msg.text or ""):
            return
        if msg.type in ("error", "warning") and len(self.console) < _MAX_ENTRIES:
            loc = msg.location or {}
            self.console.append({"type": msg.type, "text": self._clean(msg.text), "url": self._clean(loc.get("url", "")),
                                 "t_ms": self._ts(), "page": self._where()})

    def _on_pageerror(self, err) -> None:
        if len(self.console) < _MAX_ENTRIES:
            stack = getattr(err, "stack", "") or ""
            self.console.append({"type": "pageerror", "text": self._clean(str(err)), "stack": self._clean(stack)[:1500],
                                 "t_ms": self._ts(), "page": self._where()})

    def _on_response(self, response) -> None:
        req = response.request
        status = response.status
        try:
            if req.is_navigation_request() and req.frame.parent_frame is None:
                self.last_document_status = status
                self.last_document_url = response.url
                self.last_document_headers = {k.lower(): v for k, v in (response.headers or {}).items()}
                if self.classifier is None:
                    self.classifier = OriginClassifier(response.url)
                self.classifier.observe_headers(self.last_document_headers)
        except Exception:
            pass
        entry = {"method": req.method, "url": self._clean(_strip_query_secrets(response.url)), "status": status,
                 "resource_type": req.resource_type, "t_ms": self._ts(), "page": self._where()}
        if req.resource_type in ("xhr", "fetch") and len(self.api_calls) < 300:
            self.api_calls.append(entry)
        if status >= 400 and len(self.requests_failed) < _MAX_ENTRIES:
            if status in (429, 503) and response.headers.get("retry-after"):
                entry["retry_after"] = response.headers.get("retry-after")
            self.requests_failed.append(entry)

    def _on_requestfailed(self, req) -> None:
        self._on_request_done(req)
        failure = req.failure or ""
        if "blockedbyclient" in str(failure).lower() or "ERR_BLOCKED_BY_CLIENT" in str(failure):
            if req.resource_type == "script":
                self.blocked_scripts.append({"url": self._clean(req.url)[:300], "page": self._where()})
            return  # recorded separately as scope blocks
        if len(self.requests_failed) < _MAX_ENTRIES:
            self.requests_failed.append({"method": req.method, "url": self._clean(_strip_query_secrets(req.url)),
                                         "status": None, "error": self._clean(str(failure)),
                                         "resource_type": req.resource_type, "t_ms": self._ts(), "page": self._where()})

    def record_api_failure(self, entry: dict) -> None:
        """A failed request the test made itself (api_request step); always first party."""
        self.requests_failed.append({**entry, "origin": FIRST_PARTY, "explicit": True})

    # ---- classification (lazy, so platform detection later in the page still applies to earlier entries) ----
    def _request_origin(self, e: dict) -> str:
        if e.get("explicit"):
            return FIRST_PARTY
        return self.classifier.classify_url(e.get("url", ""), e.get("resource_type", "")) if self.classifier else FIRST_PARTY

    def _console_origin(self, c: dict) -> str:
        return self.classifier.classify_console(c) if self.classifier else UNKNOWN

    def classified_requests(self) -> list[dict]:
        return [{**e, "origin": self._request_origin(e)} for e in self.requests_failed]

    def classified_console(self) -> list[dict]:
        return [{**c, "origin": self._console_origin(c)} for c in self.console]

    @property
    def network_failures(self) -> list[dict]:
        """First-party failed requests (excluding requests the browser cancelled). Only these can fail a test."""
        return [e for e in self.classified_requests()
                if e["origin"] == FIRST_PARTY and not ABORTED.search(e.get("error") or "") and self._counts(e, "request")]

    def console_errors(self) -> list[dict]:
        """Uncaught exceptions from first-party scripts. Console messages and other origins are observations."""
        real_fetch_failure = any(n.get("resource_type") in ("fetch", "xhr") for n in self.network_failures)
        return [c for c in self.classified_console() if c["type"] == "pageerror" and c["origin"] == FIRST_PARTY
                and (real_fetch_failure or not FETCH_FAILED.search(c.get("text", ""))) and self._counts(c, "console")
                and not self._after_blocked_script(c)]

    def _after_blocked_script(self, c: dict) -> bool:
        """The platform blocked a script on this page: the error ("tinymce is not defined") may be its consequence."""
        page = (c.get("page") or "").split("#")[0]
        return any(not b["page"] or not page or b["page"].split("#")[0] == page for b in self.blocked_scripts)

    def observations(self, limit: int = 200) -> list[dict]:
        """Everything recorded that does not count against the site, labelled with its origin."""
        counted_con = {(c["t_ms"], c["text"]) for c in self.console_errors()}
        out: list[dict] = []
        for e in self.classified_requests():
            base = self._baseline_status(e, "request")
            if e["origin"] != FIRST_PARTY or ABORTED.search(e.get("error") or "") or not self._counts(e, "request"):
                out.append({"kind": "request", "origin": e["origin"], "method": e.get("method"), "url": e.get("url", ""),
                            "status": e.get("status"), "error": e.get("error", ""), "resource_type": e.get("resource_type"),
                            **({"baseline": base} if base else {})})
        for c in self.classified_console():
            if (c["t_ms"], c["text"]) in counted_con:
                continue
            if c["type"] == "warning" and c["origin"] != FIRST_PARTY:
                continue  # third-party warnings carry no signal at all
            base = self._baseline_status(c, "console")
            out.append({"kind": "console", "origin": c["origin"], "type": c["type"], "text": c.get("text", "")[:500],
                        "url": c.get("url", ""), **({"baseline": base} if base else {}),
                        **({"cause": "the platform blocked a script on this page"}
                           if c["type"] == "pageerror" and self._after_blocked_script(c) else {})})
        return out[:limit]

    def noise_summary(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for o in self.observations(limit=10_000):
            key = f"{o['kind']}:{o['origin']}"
            counts[key] = counts.get(key, 0) + 1
        return counts

    def page_load_problems(self) -> tuple[str, list[str]]:
        """(rate-limit reason, first-party problems) for the 'page loaded / no HTTP errors' check.

        Counts: the main document's status, first-party scripts/stylesheets that failed to load, and first-party
        API calls answered with 5xx. Rate limiting (429, bot challenges) is reported separately as an environment issue.
        """
        problems: list[str] = []
        doc = self.last_document_status
        reason = rate_limit_reason(doc, self.last_document_headers) if doc else ""
        if doc and doc >= 400 and not reason:
            problems.append(f"main document returned HTTP {doc}")
        for n in self.network_failures:
            st, rt = n.get("status"), n.get("resource_type")
            if n.get("explicit"):
                continue  # api_request steps assert their own status
            if st == 429:
                reason = reason or f"HTTP 429 on {n.get('method')} {n.get('url')} (rate limited)"
                continue
            if rt in REQUIRED_RESOURCE_TYPES and (st is None or st >= 400):
                problems.append(f"required {rt} failed: {n.get('method')} {n.get('url')} -> {st or n.get('error', '')}")
            elif rt != "document" and st is not None and st >= 500:
                problems.append(f"{n.get('method')} {n.get('url')} -> {st}")
        return reason, problems


_STABLE_JS = """([quiet, limit]) => new Promise(resolve => {
    const t0 = performance.now();
    let last = performance.now();
    const obs = new MutationObserver(() => { last = performance.now(); });
    obs.observe(document.documentElement || document, {subtree: true, childList: true, attributes: true, characterData: true});
    const tick = () => {
        const now = performance.now();
        if (now - last >= quiet || now - t0 >= limit) { obs.disconnect(); resolve(now - t0 < limit); }
        else setTimeout(tick, 50);
    };
    setTimeout(tick, 50);
})"""


async def full_storage_state(context) -> dict:
    """The context's cookies and localStorage, plus each open page's sessionStorage (by origin)."""
    state = await context.storage_state()
    ss: dict[str, dict] = {}
    for page in context.pages:
        try:
            origin, items = await page.evaluate("() => [location.origin, Object.fromEntries(Object.entries(sessionStorage))]")
        except Exception:
            continue
        if items and origin.startswith("http"):
            ss[origin] = {**ss.get(origin, {}), **items}
    if ss:
        state["session_storage"] = ss
    return state


async def wait_for_stable(page: Page, quiet_ms: int = 400, timeout_ms: int = 6000) -> bool:
    """Wait until the page stops changing (no DOM mutation for `quiet_ms`), bounded by `timeout_ms`. Works for
    single-page apps that render after load and for pages whose network never goes idle (analytics, chat)."""
    try:
        return bool(await page.evaluate(_STABLE_JS, [quiet_ms, timeout_ms]))
    except Exception:
        return False


async def scroll_to_load(page: Page, max_growth: int = 3, max_steps: int = 8) -> dict:
    """Scroll down to trigger lazy loading and infinite scroll, bounded, then back to the top."""
    grew, steps = 0, 0
    try:
        height = await page.evaluate("() => document.documentElement.scrollHeight")
        while steps < max_steps:
            steps += 1
            y = await page.evaluate("() => { window.scrollBy(0, window.innerHeight); return window.scrollY + window.innerHeight; }")
            await wait_for_stable(page, 300, 2500)
            new_height = await page.evaluate("() => document.documentElement.scrollHeight")
            if new_height > height + 50:
                grew += 1
                height = new_height
                if grew >= max_growth:
                    break
            elif y >= new_height - 5:
                break
        await page.evaluate("() => window.scrollTo(0, 0)")
        await wait_for_stable(page, 200, 1500)
    except Exception:
        pass
    return {"scroll_steps": steps, "content_growth": grew, "infinite_scroll": grew >= max_growth}


def _strip_query_secrets(url: str) -> str:
    p = urlparse(url)
    return url if not p.query else redact_text(url)


async def perform_form_login(page: Page, auth: AuthConfig, timeout_ms: int = 20000) -> tuple[bool, str]:
    """Log in through the application's own login form. Returns (success, message). Credentials never logged."""
    if not auth.login_url:
        return False, "Form login requires a login URL"
    resp = await page.goto(auth.login_url, wait_until="domcontentloaded", timeout=timeout_ms)
    from app.services.execution.access import login_obstacle

    await wait_for_stable(page, 300, 4000)
    if resp is not None and resp.status >= 400 and not await page.locator("input[type=password]").count():
        # Say what is wrong in words a dashboard user can fix, not "Locator.fill: Timeout" (Pilot 3: Toolshop's login
        # lives at /#/auth/login; /auth/login is the server's 404 page).
        return False, (f"The login page {auth.login_url} answers HTTP {resp.status} and shows no password field: check the "
                       "login page address in the credential (single-page apps often use an address with #/).")

    kind, why = await login_obstacle(page, auth.login_url, after_submit=False)
    if kind:
        return False, why  # never attempted: the platform does not try to get past these
    user_sel = auth.username_selector or (
        "input[type=email], input[name*=user i], input[name*=email i], input[id*=user i], input[id*=email i], "
        "input[autocomplete=username], input[type=text]")
    pass_sel = auth.password_selector or "input[type=password]"
    try:
        password = page.locator(pass_sel).locator("visible=true").first
        await password.wait_for(state="visible", timeout=timeout_ms)
        # The login form is what holds the password field: its own form, or the nearest block that also has a button.
        # Fields and buttons are looked for there first, never in a newsletter or search form elsewhere on the page.
        box = password.locator("xpath=ancestor::form[1]")
        if not await box.count():
            box = password.locator(
                "xpath=ancestor::*[(.//button or .//input[@type='submit' or @type='button'] or .//*[@role='button']) and "
                ".//input[not(@type) or @type='text' or @type='email' or @type='tel']][1]")
        area = box if await box.count() else page
        # In order of the selector list (a field named "user" before any text box), visible and editable only: a
        # page that shows the demo login in read-only boxes above the form (release bar round 2, site 2: CURA).
        user = None
        for where in (area, page):
            for sel in [s.strip() for s in user_sel.split(",")] if not auth.username_selector else [user_sel]:
                cand = where.locator(f"{sel}:not([readonly]):not([disabled])" if not auth.username_selector else sel)
                cand = cand.locator("visible=true")
                if await cand.count():
                    user = cand.first
                    break
            if user is not None:
                break
        await (user or page.locator(user_sel).first).fill(auth.username, timeout=timeout_ms)
        await password.fill(auth.password, timeout=timeout_ms)
        if auth.submit_selector:
            await page.locator(auth.submit_selector).first.click(timeout=timeout_ms)
        else:
            # A submit button first; otherwise a plain button of the login block (release bar round 2, site 1: a
            # <button> with a script handler and no form, where Enter does nothing).
            submit = area.locator("button[type=submit], input[type=submit]").locator("visible=true")
            if not await submit.count() and area is not page:
                plain = area.locator("button:not([type=reset]), input[type=button], [role=button]").locator("visible=true")
                worded = plain.filter(has_text=re.compile(r"\w"))  # not an icon-only "show password" toggle
                submit = worded if await worded.count() else plain
            if await submit.count():
                await submit.first.click(timeout=timeout_ms)
            else:
                await password.press("Enter")
        try:
            await page.wait_for_load_state("networkidle", timeout=min(timeout_ms, 10000))
        except Exception:
            pass
        await wait_for_stable(page, 300, 4000)
        kind, why = await login_obstacle(page, auth.login_url, after_submit=True)
        if kind:
            return False, why
        if auth.success_selector:
            await page.locator(auth.success_selector).first.wait_for(state="visible", timeout=timeout_ms)
        elif auth.success_url_contains:
            # The address is enough, whether it already changed while the page settled (a script redirect: release bar
            # hotel site) or changes later; a heavy dashboard may never fire its "load" event (release bar: OrangeHRM).
            deadline = time.monotonic() + timeout_ms / 1000
            while auth.success_url_contains not in page.url:
                if time.monotonic() > deadline:
                    raise TimeoutError(f"the address never contained '{auth.success_url_contains}' (now {page.url[:120]})")
                await page.wait_for_timeout(250)
        else:
            # Heuristic: still showing a password field on the login URL => failed
            if await page.locator(pass_sel).count() and page.url.rstrip("/") == auth.login_url.rstrip("/"):
                return False, "Login form still displayed after submit (credentials may be invalid)"
        return True, "Authenticated"
    except Exception as exc:
        return False, f"Login failed: {redact_text(str(exc), extra_secrets=auth.secret_values())[:300]}"
