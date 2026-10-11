"""Step executor: the only actions a test (and therefore the AI) can cause the engine to perform.

There is no generic "evaluate JavaScript", no shell, no arbitrary network access:
every navigation and request is checked against the target scope.
"""
from __future__ import annotations

import json
import re
import secrets as pysecrets
import string
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlparse

from playwright.async_api import Locator as PWLocator
from playwright.async_api import Page, expect

from app.schemas.domain import AUDIT_ACTIONS, RULE_ACTIONS, Locator, TestStep
from app.services.execution import audits
from app.services.execution.browser import AuthConfig, PageTelemetry, rate_limit_reason, wait_for_stable
from app.services.execution.access import detect_wall
from app.services.execution.overlays import OverlayPolicy, handle_overlays
from app.services.scope import Scope, ScopeViolation

TESTID_ATTRS = ["data-testid", "data-test-id", "data-test", "data-qa", "data-cy", "data-automation-id"]
PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-zA-Z_][\w.]*(?::[^}]*)?)\s*\}\}")


class StepFailure(Exception):
    """A step failed. `kind` feeds result normalization (assertion/locator/timeout/navigation/scope/auth/app)."""

    def __init__(self, message: str, kind: str = "assertion", actual: str = "", details: dict | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.actual = actual
        self.details = details or {}


@dataclass
class DataContext:
    """Per-test-execution data. Unique values keep parallel tests from colliding on shared data."""

    run_key: str
    test_key: str
    attempt: int
    base_url: str
    auth: AuthConfig | None = None
    test_data: dict[str, Any] = field(default_factory=dict)
    env_vars: dict[str, str] = field(default_factory=dict)
    used_credentials: bool = False
    test_email: str = ""
    _unique: str = field(default_factory=lambda: uuid.uuid4().hex[:10])

    def resolve(self, value: str | None) -> str | None:
        if value is None:
            return None

        def repl(m: re.Match[str]) -> str:
            key = m.group(1)
            if key.startswith("repeat:"):
                _, ch, n = (key.split(":", 2) + ["", ""])[:3]
                try:
                    count = max(0, min(int(n), 100000))
                except ValueError:
                    return m.group(0)
                return (ch or "a")[0] * count
            if key.startswith("random.string:"):
                n = int(key.split(":", 1)[1] or 8)
                return "".join(pysecrets.choice(string.ascii_letters) for _ in range(max(0, min(n, 100000))))
            if key == "credential.username":
                self.used_credentials = True
                return self.auth.username if self.auth else ""
            if key == "credential.password":
                self.used_credentials = True
                return self.auth.password if self.auth else ""
            if key == "unique.id":
                return f"{self.test_key.lower()}-{self._unique}"
            if key == "unique.email":
                if self.test_email:
                    from app.services.execution.safety import resolve_test_email

                    return resolve_test_email(self.test_email, f"{self.test_key.lower()}-{self._unique}")
                return f"qa+{self.test_key.lower()}-{self._unique}@example.com"
            if key == "unique.username":
                return f"qa_{self.test_key.lower().replace('-', '')}_{self._unique}"
            if key == "run.id":
                return self.run_key
            if key == "base_url":
                return self.base_url.rstrip("/")
            if key.startswith("test_data."):
                v = self.test_data.get(key[len("test_data."):])
                return "" if v is None else (v if isinstance(v, str) else json.dumps(v))
            if key.startswith("env."):
                return str(self.env_vars.get(key[4:], ""))
            return m.group(0)

        return PLACEHOLDER_RE.sub(repl, value)


def _css_str(v: str) -> str:
    return v.replace("\\", "\\\\").replace('"', '\\"')


def build_locator(page: Page, loc: Locator) -> PWLocator:
    v = loc.value
    s = loc.strategy
    if s == "testid":
        return page.locator(", ".join(f'[{a}="{_css_str(v)}"]' for a in TESTID_ATTRS))
    if s == "role":
        return page.get_by_role(loc.role or "button", name=v or None, exact=loc.exact)  # type: ignore[arg-type]
    if s == "label":
        return page.get_by_label(v, exact=loc.exact)
    if s == "placeholder":
        return page.get_by_placeholder(v, exact=loc.exact)
    if s == "text":
        return page.get_by_text(v, exact=loc.exact)
    if s == "alt":
        return page.get_by_alt_text(v, exact=loc.exact)
    if s == "title":
        return page.get_by_title(v, exact=loc.exact)
    if s == "xpath":
        return page.locator("xpath=" + v)
    return page.locator(v)


_NAMED = {"role", "label", "placeholder", "text", "alt", "title"}


def url_regex(expected: str) -> re.Pattern:
    """What an expected address means. '/^https?://.../' is a pattern; a path such as '/practice/' (no pattern
    characters between the slashes) is looked for in the address's path, never in its host: '/practice/' is not in
    'https://practicetestautomation.com/' (release bar round 2, site 1). Anything else: contained anywhere."""
    if len(expected) > 2 and expected.startswith("/") and expected.endswith("/") and re.search(r"[\^$\[\]()\\*+?|{}]",
                                                                                               expected[1:-1]):
        return re.compile(expected[1:-1])
    if expected.startswith("/"):
        return re.compile(r"^[a-zA-Z][\w+.-]*://[^/]*.*?" + re.escape(expected))
    return re.compile(re.escape(expected))


def describe_locator(loc: Locator) -> str:
    if loc.strategy == "role":
        return f"role={loc.role}[name={loc.value!r}]"
    return f"{loc.strategy}={loc.value!r}"


async def _first_visible(loc: PWLocator, limit: int = 10) -> tuple[PWLocator | None, int]:
    """(first visible match, number of matches). A hidden twin (e.g. a modal's copy of a field) is never chosen."""
    try:
        n = await loc.count()
    except Exception:
        return None, 0
    for i in range(min(n, limit)):
        try:
            if await loc.nth(i).is_visible():
                return loc.nth(i), n
        except Exception:
            continue
    return None, n


async def resolve_locator(page: Page, step: TestStep, timeout_ms: int, *, state: str = "attached") -> tuple[PWLocator, dict]:
    """Try the primary locator and fallbacks; return the first match plus metadata on what was used.

    With state="visible" (interactions and visibility checks) only a visible match is accepted: the first DOM
    match is often a hidden copy (a quick-view modal's form, the closed mobile menu), which would time out."""
    candidates = [step.locator] + list(step.fallback_locators)
    candidates = [c for c in candidates if c is not None]
    tries: list[tuple[Locator, PWLocator]] = []
    for c in candidates:
        if c.strategy in _NAMED and c.value and not c.exact:
            # An element named exactly so comes first: 'Practice' must not pick the logo 'Practice Test Automation'
            # (release bar round 2, site 1: Back then landed before the start page).
            tries.append((c, build_locator(page, c.model_copy(update={"exact": True}))))
        tries.append((c, build_locator(page, c)))

    def meta(c: Locator, n: int) -> dict:
        return {"used": describe_locator(c), "fallback": c is not candidates[0], "matches": n, "element_ref": c.element_ref}

    deadline = time.monotonic() + timeout_ms / 1000
    hidden_matches = 0
    while True:
        hidden_matches = 0
        for c, b in tries:
            if state == "visible":
                el, n = await _first_visible(b)
                if el is not None:
                    return el, meta(c, n)
                hidden_matches += n
            else:
                try:
                    n = await b.count()
                except Exception:
                    n = 0
                if n:
                    return b.first, meta(c, n)
        if time.monotonic() >= deadline:
            break
        await page.wait_for_timeout(200)
    tried = ", ".join(describe_locator(c) for c in candidates)
    if hidden_matches:
        raise StepFailure(f"Element not visible: {tried} matched {hidden_matches} element(s), none of them shown to users",
                          kind="locator", details={"reason": "not_visible"})
    raise StepFailure(f"Element not found: {tried}", kind="locator", details={"reason": "not_found"})


_FOLD = str.maketrans({"’": "'", "‘": "'", "–": "-", "—": "-", "“": '"', "”": '"', "\u00a0": " "})


def normalize_text(s: str) -> str:
    """Case, curly quotes, dashes and whitespace folded: the same comparison the validator uses when it decides
    whether expected text was observed (a price on its own line still matches "Regular price $55.96")."""
    return re.sub(r"\s+", " ", (s or "").translate(_FOLD).lower()).strip()


def _match_text(expected: str, actual: str) -> bool:
    if len(expected) > 2 and expected.startswith("/") and expected.endswith("/"):
        return re.search(expected[1:-1], actual, re.I | re.S) is not None
    return normalize_text(expected) in normalize_text(actual)


def same_document(here: str, there: str) -> bool:
    """Two addresses of the same loaded document (they differ at most after the #)."""
    a, b = urlparse(here), urlparse(there)
    return bool(a.netloc) and (a.scheme, a.netloc, a.path or "/", a.query) == (b.scheme, b.netloc, b.path or "/", b.query)


@dataclass
class StepContext:
    page: Page
    scope: Scope
    telemetry: PageTelemetry
    data: DataContext
    step_timeout_ms: int
    nav_timeout_ms: int
    last_api_response: dict | None = None
    overlays: OverlayPolicy | None = None
    overlays_seen: list = field(default_factory=list)
    # Page-load and regression tests report "answers HTTP 404 although the app shows the page"; other tests (layout,
    # navigation) go on to check what they are for.
    reports_hosting_status: bool = True
    # The sign-in lives only in the open page (lost on any reload): opening the address the page is already at keeps
    # the page as it is, and another #/route of the same document is reached without loading it again.
    keep_page_memory: bool = False


async def execute_step(ctx: StepContext, step: TestStep) -> dict:
    """Execute one step. Returns metadata; raises StepFailure on failure."""
    page = ctx.page
    timeout = step.timeout_ms or ctx.step_timeout_ms
    value = ctx.data.resolve(step.value)
    a = step.action
    meta: dict[str, Any] = {}

    def absolute(url: str) -> str:
        return urljoin(ctx.data.base_url if not page.url or page.url == "about:blank" else page.url, url)

    if a == "goto":
        url = absolute(value or "/")
        try:
            ctx.scope.check_navigation(url)
        except ScopeViolation as exc:
            raise StepFailure(str(exc), kind="scope") from exc
        if ctx.keep_page_memory and same_document(page.url, url):
            if urlparse(page.url).fragment != urlparse(url).fragment:
                await page.evaluate("(h) => { location.hash = h; }", urlparse(url).fragment)
            await ctx.telemetry.wait_for_quiet(page, timeout_ms=5000)
            meta["kept_page"] = True
            return meta
        try:
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=ctx.nav_timeout_ms)
        except Exception as exc:
            msg = str(exc)
            kind = "timeout" if "Timeout" in msg else "navigation"
            raise StepFailure(f"Navigation to {url} failed: {msg.splitlines()[0]}", kind=kind) from exc
        meta["status"] = resp.status if resp else None
        refused = rate_limit_reason(resp.status, resp.headers) if resp else ""
        if not refused:
            refused = await detect_wall(page, resp.status if resp else None, resp.headers if resp else None)
        if refused:
            # Rate limiting / bot protection says nothing about the page itself: the test cannot be evaluated.
            raise StepFailure(f"Site refused the automated session: {refused}", kind="environment", actual=refused)
        if step.expect_status is not None and resp is not None and resp.status != step.expect_status:
            raise StepFailure(f"Expected HTTP {step.expect_status} for {url}, got {resp.status}"
                              + (" (a 'not found' page answered as a normal page: soft 404)" if step.expect_status == 404 else ""),
                              kind="assertion", actual=f"HTTP {resp.status}")
        if step.expect_status is not None and resp is not None:
            meta["observed"] = f"HTTP {resp.status} for {url}"
        await ctx.telemetry.wait_for_quiet(page, timeout_ms=5000)
        await wait_for_stable(page, 300, 4000)  # content a single-page app renders after load
        found = await handle_overlays(page, ctx.overlays)  # same handling as discovery: consistent page state
        if found:
            meta["overlays"] = found
            ctx.overlays_seen.extend(f for f in found if f not in ctx.overlays_seen)
        return meta

    if a in ("go_back", "go_forward", "reload"):
        fn = {"go_back": page.go_back, "go_forward": page.go_forward, "reload": page.reload}[a]
        await fn(wait_until="domcontentloaded", timeout=ctx.nav_timeout_ms)
        return meta
    if a == "wait":
        ms = max(0, min(int(value or 500), 5000))
        await page.wait_for_timeout(ms)
        return meta
    if a == "wait_for_url":
        pattern = value or ""
        try:
            await page.wait_for_url(url_regex(pattern), timeout=timeout)
        except Exception as exc:
            raise StepFailure(f"URL did not match {pattern!r}", kind="assertion", actual=page.url) from exc
        return meta
    if a == "set_viewport":
        m = re.match(r"(\d{2,5})\s*[x×,]\s*(\d{2,5})", value or "")
        if not m:
            raise StepFailure("set_viewport expects WIDTHxHEIGHT", kind="test")
        await page.set_viewport_size({"width": int(m.group(1)), "height": int(m.group(2))})
        return meta
    if a == "clear_cookies":
        await page.context.clear_cookies()
        return meta
    if a == "screenshot":
        meta["screenshot"] = True
        return meta
    if a == "press" and step.locator is None:
        await page.keyboard.press(value or "Enter")
        await ctx.telemetry.wait_for_quiet(page)
        return meta
    if a == "assert_url":
        expected = value or ""
        try:
            await expect(page).to_have_url(url_regex(expected), timeout=timeout)
        except AssertionError as exc:
            raise StepFailure(f"Expected URL to contain {expected!r}", kind="assertion", actual=page.url) from exc
        return meta
    if a == "assert_title":
        try:
            await expect(page).to_have_title(re.compile(re.escape(value or ""), re.I), timeout=timeout)
        except AssertionError as exc:
            raise StepFailure(f"Expected title to contain {value!r}", kind="assertion", actual=await page.title()) from exc
        return meta
    if a in ("assert_text", "assert_not_text") and step.locator is None:
        # API-only tests assert against the last API response body; browser tests against the page text.
        use_api = ctx.last_api_response is not None and page.url in ("about:blank", "")
        deadline = time.monotonic() + timeout / 1000
        while True:
            if use_api:
                body = ctx.last_api_response.get("body_text", "")  # type: ignore[union-attr]
            else:
                try:
                    body = await page.locator("body").inner_text(timeout=min(timeout, 2000))
                except Exception:
                    body = ""
            found = _match_text(value or "", body)
            if (a == "assert_text" and found) or (a == "assert_not_text" and not found):
                return meta
            if use_api or time.monotonic() >= deadline:
                break
            await page.wait_for_timeout(250)
        verb = "to contain" if a == "assert_text" else "NOT to contain"
        raise StepFailure(f"Expected page {verb} {value!r}", kind="assertion", actual=body[:500])
    if a == "assert_no_console_errors":
        await ctx.telemetry.wait_for_quiet(page)
        # Errors caused by resources the platform itself blocked (outside the allowlist) are not the site's fault.
        blocked_hosts = {urlparse(b["url"]).hostname for b in ctx.scope.blocked if b.get("url")} - {None}
        errs = [e for e in ctx.telemetry.console_errors()
                if not any(h in e.get("text", "") or h in e.get("url", "") for h in blocked_hosts)]
        if errs:
            raise StepFailure(f"{len(errs)} uncaught first-party script error(s): {errs[0]['text'][:200]}",
                              kind="application", actual="; ".join(e["text"][:120] for e in errs[:3]))
        return meta
    if a == "assert_no_script_execution":
        # Direct evidence for injection tests: the probe payload sets window.__qa_xss when (and only when) it executes.
        await ctx.telemetry.wait_for_quiet(page)
        ran = []
        for frame in page.frames:
            try:
                if await frame.evaluate("() => typeof window.__qa_xss !== 'undefined'"):
                    ran.append(frame.url[:200])
            except Exception:
                continue
        if ran:
            raise StepFailure("Injected script executed: the test payload set window.__qa_xss", kind="security",
                              actual="script executed in: " + ", ".join(ran[:3]), details={"executed_in": ran[:5]})
        return meta
    if a == "assert_http_ok":
        await ctx.telemetry.wait_for_quiet(page)
        rate_limited, problems = ctx.telemetry.page_load_problems()
        doc = ctx.telemetry.last_document_status
        if problems and problems[0].startswith("main document returned HTTP") and await _app_shows_page(page):
            # Served with an error status, but the app shows the page (a single-page app on a static host): one site-
            # wide hosting finding, not a broken page.
            if len(problems) == 1 and not ctx.reports_hosting_status:
                return meta
            if len(problems) == 1:
                raise StepFailure(f"HTTP error observed: the page answers HTTP {doc} when opened directly, although the "
                                  "app shows it", kind="application", actual=problems[0])
            problems = problems[1:]
        if problems:
            raise StepFailure(f"HTTP error observed: {problems[0]}", kind="application", actual="; ".join(problems[:3]))
        if rate_limited:
            raise StepFailure(f"Site refused the automated session: {rate_limited}", kind="environment",
                              actual=rate_limited)
        return meta
    if a == "api_request":
        return await _api_request(ctx, step, value or "", timeout)
    if a in AUDIT_ACTIONS and a != "assert_in_viewport":
        return await _run_audit(ctx, a, value)
    if a in RULE_ACTIONS:
        return await _run_rule(ctx, step, a, value, timeout)

    if a == "assert_validation_message" and step.locator is None:
        # Page-level: any visible validation / error message (or an invalid form field) counts.
        deadline = time.monotonic() + timeout / 1000
        while True:
            msg = await page.evaluate("""() => {
                const inv = Array.from(document.querySelectorAll('input,textarea,select')).find(e => e.validationMessage);
                if (inv) return inv.validationMessage;
                const sel = '[role=alert], .error, .invalid-feedback, .field-error, [aria-live=assertive], [aria-invalid=true]';
                return Array.from(document.querySelectorAll(sel)).filter(e => e.offsetParent !== null)
                    .map(e => (e.innerText || '').trim() || 'invalid field').join(' | ');
            }""")
            if msg and (not value or _match_text(value, msg)):
                meta["observed"] = f"validation message: '{str(msg)[:120]}'"
                return meta
            if time.monotonic() >= deadline:
                raise StepFailure(f"Expected a validation message{f' containing {value!r}' if value else ''} on the page",
                                  kind="assertion", actual=msg or "(no validation message shown)")
            await page.wait_for_timeout(250)

    # ---- element actions ----
    state = "attached"
    if a == "assert_hidden":
        # Hidden = not rendered, OR moved completely off-screen (off-canvas drawers/menus slide out instead of hiding).
        target = build_locator(page, step.locator).first  # type: ignore[arg-type]
        deadline = time.monotonic() + timeout / 1000
        while True:
            try:
                if not await target.is_visible():
                    meta["observed"] = f"{describe_locator(step.locator)} is not shown"
                    return meta
                box = await target.bounding_box()
                vw = await page.evaluate("() => innerWidth")
                if box is None or box["x"] >= vw or box["x"] + box["width"] <= 0:
                    meta["observed"] = f"{describe_locator(step.locator)} is off screen"
                    return meta
            except Exception:
                meta["observed"] = f"{describe_locator(step.locator)} is not on the page"
                return meta
            if time.monotonic() >= deadline:
                raise StepFailure(f"Expected {describe_locator(step.locator)} to be hidden", kind="assertion", actual="visible")
            await page.wait_for_timeout(200)
    if a == "assert_count":
        # Visible elements only, as discovery counted them (hidden dialogs' "Close" buttons are not on screen).
        target = build_locator(page, step.locator).locator("visible=true")  # type: ignore[arg-type]
        try:
            await expect(target).to_have_count(int(value or 0), timeout=timeout)
        except AssertionError as exc:
            raise StepFailure(f"Expected {value} visible matching elements", kind="assertion",
                              actual=str(await target.count())) from exc
        return meta

    if a in INTERACTIONS or a in ("assert_visible", "assert_in_viewport", "assert_validation_message"):
        state = "visible"
    el, used = await resolve_locator(page, step, timeout, state=state)
    meta["locator"] = used
    if a == "assert_in_viewport":
        ok, msg, details = await audits.assert_in_viewport(page, el)
        meta["audit"] = details | {"message": msg}
        if not ok:
            raise StepFailure(msg, kind="assertion", actual=msg, details=details)
        return meta
    try:
        if a in INTERACTIONS:
            await _actionable(page, el, a, timeout)
        if a == "click":
            await el.click(timeout=timeout)
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=ctx.nav_timeout_ms)
            except Exception:
                pass
            await ctx.telemetry.wait_for_quiet(page)
        elif a == "dblclick":
            await el.dblclick(timeout=timeout)
        elif a == "fill":
            await el.fill(value or "", timeout=timeout)
        elif a == "clear":
            await el.fill("", timeout=timeout)
        elif a == "type":
            await el.press_sequentially(value or "", timeout=timeout, delay=10)
        elif a == "select_option":
            try:
                await el.select_option(value=value, timeout=timeout)
            except Exception:
                await el.select_option(label=value, timeout=timeout)
        elif a == "check":
            await el.check(timeout=timeout)
        elif a == "uncheck":
            await el.uncheck(timeout=timeout)
        elif a == "press":
            await el.press(value or "Enter", timeout=timeout)
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=ctx.nav_timeout_ms)
            except Exception:
                pass
            await ctx.telemetry.wait_for_quiet(page)
        elif a == "hover":
            await el.hover(timeout=timeout)
        elif a == "scroll_into_view":
            await el.scroll_into_view_if_needed(timeout=timeout)
        elif a == "wait_for":
            await el.wait_for(state="visible", timeout=timeout)
        elif a == "upload_file":
            # Only synthetic, in-memory files are ever uploaded (no host filesystem access).
            name = (value or "sample.txt").split("/")[-1][:100]
            await el.set_input_files({"name": name, "mimeType": "text/plain", "buffer": b"QA platform sample upload\n"},
                                     timeout=timeout)
        elif a == "assert_visible":
            await expect(el).to_be_visible(timeout=timeout)
        elif a == "assert_text":
            try:
                await expect(el).to_contain_text(re.compile(re.escape(value or ""), re.I), timeout=timeout)
            except AssertionError:
                # An icon-only control shows its label, not text: what it "shows" is its aria-label, title, alt or value
                # (release bar round 2, Swagger's "Collapse operation" → "Expand operation" toggle had no text at all).
                label = await el.evaluate("""e => (e.innerText || '').trim() ? null :
                    [e.getAttribute('aria-label'), e.getAttribute('title'), e.getAttribute('alt'), e.value]
                    .filter(Boolean).join(' ')""")
                if not label or (value or "").lower() not in label.lower():
                    raise
        elif a == "assert_not_text":
            await expect(el).not_to_contain_text(re.compile(re.escape(value or ""), re.I), timeout=timeout)
        elif a == "assert_value":
            await expect(el).to_have_value(value or "", timeout=timeout)
        elif a == "assert_enabled":
            await expect(el).to_be_enabled(timeout=timeout)
        elif a == "assert_disabled":
            await expect(el).to_be_disabled(timeout=timeout)
        elif a == "assert_checked":
            await expect(el).to_be_checked(timeout=timeout)
        elif a == "assert_unchecked":
            await expect(el).not_to_be_checked(timeout=timeout)
        elif a == "assert_attribute":
            name, _, expected = (value or "").partition("=")
            expected = expected.strip()
            if not expected:
                # "name" alone: the attribute must be present and non-empty (never an empty pattern that matches anything).
                await expect(el).to_have_attribute(name.strip(), re.compile(r"\S"), timeout=timeout)
            elif len(expected) > 2 and expected.startswith("/") and expected.endswith("/"):
                await expect(el).to_have_attribute(name.strip(), re.compile(expected[1:-1]), timeout=timeout)
            else:
                await expect(el).to_have_attribute(name.strip(), re.compile(re.escape(expected)), timeout=timeout)
        elif a == "assert_validation_message":
            meta["observed"] = f"validation message: '{(await _assert_validation(page, el, value, timeout))[:120]}'"
        else:  # pragma: no cover - guarded by schema
            raise StepFailure(f"Unsupported action {a}", kind="test")
    except StepFailure:
        raise
    except AssertionError as exc:
        actual = ""
        try:
            actual = (await el.inner_text(timeout=1000))[:300] if a != "assert_value" else await el.input_value(timeout=1000)
        except Exception:
            pass
        readable = {"assert_text": f"Expected element to contain text {value!r}",
                    "assert_not_text": f"Expected element NOT to contain text {value!r}"}.get(a)
        raise StepFailure(readable or _first_line(exc) or f"Assertion failed: {a}", kind="assertion", actual=actual) from exc
    except Exception as exc:
        msg = _first_line(exc)
        if a in INTERACTIONS:
            # The element was found but could not be operated: a test (or overlay) problem, not a site defect.
            reason, why = diagnose_action_failure(str(exc))
            raise StepFailure(f"{a} failed: {why}", kind="locator", details={"reason": reason, "log": _call_log(exc)}) from exc
        kind = "timeout" if "Timeout" in msg else "action"
        raise StepFailure(f"{a} failed: {msg}", kind=kind) from exc
    if a.startswith("assert_") and not meta.get("observed"):
        meta["observed"] = await _what_was_seen(el, a, value)
    return meta


async def _what_was_seen(el: PWLocator, a: str, value: str | None) -> str:
    """What a passed element assertion read from the element itself (the value, the state, the attribute), so the
    evidence of a pass says what was there and not only that the element was found (final round 1)."""
    try:
        if a == "assert_value":
            return f"value '{(await el.input_value(timeout=1000))[:120]}'"
        if a in ("assert_checked", "assert_unchecked"):
            return "checked" if await el.is_checked(timeout=1000) else "not checked"
        if a in ("assert_enabled", "assert_disabled"):
            return "enabled" if await el.is_enabled(timeout=1000) else "disabled"
        if a == "assert_attribute":
            name = (value or "").partition("=")[0].strip()
            return f"{name}='{str(await el.get_attribute(name, timeout=1000) or '')[:120]}'"
    except Exception:
        return ""
    return ""


async def _assert_validation(page: Page, el: PWLocator, expected: str | None, timeout: int) -> str:
    """Waits for the field's validation message; returns the message that was shown."""
    deadline = time.monotonic() + timeout / 1000
    while True:
        msg = await el.evaluate(
            "e => e.validationMessage || (e.getAttribute('aria-invalid') === 'true' ? 'aria-invalid' : '')")
        if not msg:
            alerts = page.locator("[role=alert], .error, .invalid-feedback, .field-error, [aria-live=assertive], [role=status].error")
            texts = []
            for i in range(min(await alerts.count(), 10)):
                if await alerts.nth(i).is_visible():
                    texts.append(await alerts.nth(i).inner_text())
            msg = " | ".join(t for t in texts if t.strip())
        if msg and (not expected or _match_text(expected, msg)):
            return str(msg)
        if time.monotonic() >= deadline:
            raise StepFailure(f"Expected a validation message{f' containing {expected!r}' if expected else ''}",
                              kind="assertion", actual=msg or "(no validation message shown)")
        await page.wait_for_timeout(250)


async def _api_request(ctx: StepContext, step: TestStep, url: str, timeout: int) -> dict:
    """API Test Runner action. Shares the browser context's cookies; scope-checked, no automatic redirects."""
    page = ctx.page
    target = urljoin(ctx.data.base_url, url)
    method = step.method or "GET"
    body = step.body
    if isinstance(body, str):
        body = ctx.data.resolve(body)
    elif body is not None:
        body = json.loads(ctx.data.resolve(json.dumps(body)) or "null")
    headers = {k: ctx.data.resolve(v) or "" for k, v in (step.headers or {}).items()}
    for _ in range(5):
        try:
            ctx.scope.check_navigation(target)
        except ScopeViolation as exc:
            raise StepFailure(str(exc), kind="scope") from exc
        kwargs: dict[str, Any] = {"method": method, "headers": headers, "timeout": timeout, "max_redirects": 0}
        if body is not None:
            kwargs["data"] = body if isinstance(body, str) else json.dumps(body)
            headers.setdefault("Content-Type", "application/json")
        try:
            resp = await page.context.request.fetch(target, **kwargs)
        except Exception as exc:
            raise StepFailure(f"API request failed: {_first_line(exc)}", kind="navigation") from exc
        if resp.status in (301, 302, 303, 307, 308) and resp.headers.get("location"):
            target = urljoin(target, resp.headers["location"])
            if resp.status == 303:
                method, body = "GET", None
            continue
        break
    text = (await resp.text())[:20000]
    ctx.last_api_response = {"status": resp.status, "body_text": text, "url": target, "method": method}
    entry = {"method": method, "url": target, "status": resp.status, "resource_type": "api_test"}
    ctx.telemetry.api_calls.append(entry)
    if resp.status >= 400:
        ctx.telemetry.record_api_failure(entry)
    meta = {"api": {"method": method, "url": target, "status": resp.status}}
    if step.expect_status is not None and resp.status != step.expect_status:
        kind = "application" if resp.status >= 500 else ("auth" if resp.status in (401, 403) else "assertion")
        raise StepFailure(f"Expected HTTP {step.expect_status} from {method} {target}, got {resp.status}",
                          kind=kind, actual=f"HTTP {resp.status}: {text[:300]}")
    return meta


async def _run_audit(ctx: StepContext, action: str, value: str | None) -> dict:
    page = ctx.page
    await ctx.telemetry.wait_for_quiet(page, timeout_ms=4000)
    doc = ctx.telemetry.last_document_status
    if doc and (doc >= 500 or doc == 429):
        # An overloaded host's error page ("Application error", no lang, an untitled frame) is not the site's page.
        raise StepFailure(f"Site not answering normally: the page answered HTTP {doc}, so {action} was not judged",
                          kind="environment", actual=f"HTTP {doc}")
    try:
        if action == "audit_accessibility":
            ok, msg, details = await audits.audit_accessibility(page, value)
        elif action == "audit_performance":
            ok, msg, details = await audits.audit_performance(page, value, ctx.telemetry.classifier)
        elif action == "audit_seo":
            ok, msg, details = await audits.audit_seo(page, value)
        elif action == "audit_security":
            ok, msg, details = await audits.audit_security(page, ctx.scope, value)
        elif action == "audit_links":
            ok, msg, details = await audits.audit_links(page, ctx.scope, value)
        elif action == "audit_images":
            ok, msg, details = await audits.audit_images(page, ctx.telemetry.classifier)
        elif action == "audit_keyboard":
            ok, msg, details = await audits.audit_keyboard(page, value)
        else:
            ok, msg, details = await audits.assert_no_horizontal_scroll(page)
    except StepFailure:
        raise
    except audits.SiteNotAnswering as exc:
        raise StepFailure(f"Site not answering normally: {exc}", kind="environment") from exc
    except Exception as exc:
        raise StepFailure(f"{action} could not run: {_first_line(exc)}", kind="action") from exc
    if ok and details.get("checks", {}).get("failed"):
        # The audit passed its threshold: remaining items are advisory, reported as warnings not failures.
        c = details["checks"]
        for item in c.get("items", []):
            if item["status"] == "failed":
                item["status"] = "warning"
        c["warnings"] = c.get("warnings", 0) + c["failed"]
        c["passed"] = c["total"]
        c["failed"] = 0
    details = details | {"message": msg}
    if not ok:
        raise StepFailure(msg, kind="quality", actual=msg, details=details)
    return {"audit": details}


async def _run_rule(ctx: StepContext, step: TestStep, action: str, value: str | None, timeout: int) -> dict:
    """A rule-based functional check: it acts and judges itself (services/execution/functional_rules.py)."""
    from app.services.execution import functional_rules as fr

    page = ctx.page
    await ctx.telemetry.wait_for_quiet(page, timeout_ms=4000)
    doc = ctx.telemetry.last_document_status
    if doc and (doc >= 500 or doc == 429):
        raise StepFailure(f"Site not answering normally: the page answered HTTP {doc}, so {action} was not judged",
                          kind="environment", actual=f"HTTP {doc}")
    el = None
    if step.locator is not None:
        el, used = await resolve_locator(page, step, timeout, state="visible")
    try:
        if action == "audit_sort":
            ok, msg, details = await fr.check_sort(page, el, value or "")
        elif action == "audit_price_filter":
            ok, msg, details = await fr.check_price_filter(page, el)
        elif action == "audit_add_to_cart":
            ok, msg, details = await fr.check_add_to_cart(page, el)
        elif action == "audit_cart_totals":
            ok, msg, details = await fr.check_cart_totals(page)
        elif action == "audit_field_integrity":
            ok, msg, details = await fr.check_field_integrity(page, el)
        elif action == "audit_search":
            ok, msg, details = await fr.check_search(page, el, value or "")
        elif action == "audit_home_links":
            ok, msg, details = await fr.check_home_links(page, ctx.data.base_url)
        elif action == "audit_listing_images":
            ok, msg, details = await fr.check_listing_images(page)
        elif action == "audit_not_stuck":
            ok, msg, details = await fr.check_not_stuck(page)
        else:
            ok, msg, details = await fr.check_form_response(page, el)
    except StepFailure:
        raise
    except Exception as exc:
        raise StepFailure(f"{action} could not run: {_first_line(exc)}", kind="action") from exc
    details = details | {"message": msg}
    if not ok:
        raise StepFailure(msg, kind="quality", actual=msg, details=details)
    return {"audit": details}


def _first_line(exc: BaseException) -> str:
    msg = str(exc).strip()
    lines = [l for l in msg.splitlines() if l.strip() and not l.strip().startswith("=")]
    return (lines[0] if lines else msg)[:500]


async def _app_shows_page(page) -> bool:
    """At least five visible controls and no not-found / error wording in the title or main heading."""
    try:
        return await page.evaluate("""() => {
          const shown = e => e.offsetParent !== null || getComputedStyle(e).position === 'fixed';
          const controls = Array.from(document.querySelectorAll('a, button, input, select, textarea, [role=button]')).filter(shown);
          const head = document.title + ' ' + Array.from(document.querySelectorAll('h1, h2')).slice(0, 3).map(h => h.innerText).join(' ');
          return controls.length >= 5 && !/\\b(404|not found|does not exist|no longer available|error)\\b/i.test(head);
        }""")
    except Exception:
        return False


INTERACTIONS = {"click", "dblclick", "fill", "clear", "type", "select_option", "check", "uncheck", "press", "hover"}
_INTERCEPT = re.compile(r"<([a-z0-9-]+)([^>]*)>.*?(?:from <[^>]+>.*?)?(?:subtree )?intercepts pointer events", re.I | re.S)

# Overlays that block clicks: dialogs, popups, drawers. Only their close controls are clicked (never "accept" or "buy").
_DISMISS_JS = r"""() => {
  const vis = (e) => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0'; };
  const blocking = Array.from(document.querySelectorAll('dialog[open], [role=dialog], [aria-modal=true], body *')).filter(e => {
    const s = getComputedStyle(e); if (!['fixed', 'sticky'].includes(s.position) && !e.matches('dialog[open], [role=dialog], [aria-modal=true]')) return false;
    const r = e.getBoundingClientRect(); return vis(e) && r.width * r.height > innerWidth * innerHeight * 0.25 && s.pointerEvents !== 'none';
  }).slice(0, 5);
  let closed = 0;
  for (const o of blocking) {
    const btn = Array.from(o.querySelectorAll('button, [role=button], a')).find(b => vis(b) &&
      /^(close|dismiss|no,? thanks|not now|x|×|✕|skip)$|\bclose\b/i.test((b.getAttribute('aria-label') || b.textContent || '').trim()));
    if (btn) { btn.click(); closed++; }
  }
  return closed;
}"""


async def dismiss_overlays(page: Page, policy: OverlayPolicy | None = None) -> int:
    """Close blocking popups (newsletter modals, promo dialogs) the way a visitor would. Returns how many were closed."""
    handled = await handle_overlays(page, policy)
    if any(h["action"].startswith(("closed", "reject", "accept", "continued", "clicked")) for h in handled):
        return len(handled)
    try:
        await page.keyboard.press("Escape")
        closed = await page.evaluate(_DISMISS_JS)
        if closed:
            await page.wait_for_timeout(300)
        return int(closed or 0)
    except Exception:
        return 0


async def _actionable(page: Page, el: PWLocator, action: str, timeout: int) -> None:
    """Make sure an overlay is not in the way before acting; one attempt to close it, like a visitor would."""
    if action in ("fill", "clear", "type", "select_option", "press"):
        return  # typing does not need a pointer hit
    try:
        await el.click(trial=True, timeout=min(timeout, 2500))
    except Exception as exc:
        if "intercepts pointer events" in str(exc):
            await dismiss_overlays(page)


def _call_log(exc: BaseException) -> str:
    text = str(exc)
    i = text.find("Call log:")
    return re.sub(r"\s+", " ", text[i:] if i >= 0 else text).strip()[:1500]


def diagnose_action_failure(message: str) -> tuple[str, str]:
    """Why Playwright could not act on a found element, from its call log: (reason code, readable explanation)."""
    m = _INTERCEPT.search(message)
    if m:
        what = m.group(1) + (re.search(r'(id|class)="([^"]+)"', m.group(2)).group(0) if re.search(r'(id|class)="([^"]+)"', m.group(2)) else "")
        return "covered", f"another element ({what[:80]}) covers it, so a click cannot reach it"
    if re.search(r"element is not visible|element is outside of the viewport", message):
        return "not_visible", "the element is not visible to users"
    if re.search(r"element is not enabled|element is disabled|element is not editable", message):
        return "disabled", "the element is disabled"
    if "element is not stable" in message:
        return "not_stable", "the element keeps moving (animation), so it cannot be clicked reliably"
    if re.search(r"not an <input>|not an <select>|Element is not an", message):
        return "wrong_type", "the element cannot take this action (wrong element type)"
    return "not_actionable", _first_line(Exception(message))
