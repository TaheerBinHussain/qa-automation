"""Playwright implementation of the Execution Adapter.

* Every test attempt runs in a brand-new isolated browser context.
* Independent tests run concurrently, bounded by the configured worker limit.
* Evidence: screenshot on failure (optionally every step), trace for failed tests,
  optional video, console log, network log and DOM snapshot.
* Transient failures are retried per policy; every attempt is persisted (original result preserved).
* Each attempt is handed to the result sink as soon as it finishes, so a crash mid-run never
  loses completed results.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import tempfile
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urljoin, urlparse

from playwright.async_api import Browser, async_playwright
from pydantic import ValidationError

from app.core.redaction import redact_text
from app.models.enums import ErrorType, ResultStatus, StepStatus
from app.schemas.domain import TestStep
from app.services.execution.verification import (AGREED, DISAGREED, NOT_POSSIBLE, check_document, check_resource, check_status,
                                                 check_resources, describe, failure_kind, observe_step, pass_evidence,
                                                 unchecked_pass_reason)
from app.services.execution.actions import (INTERACTIONS, DataContext, StepContext, StepFailure, execute_step,
                                           same_document,
                                            resolve_locator)
from app.services.execution.adapter import ExecutableTest, ExecutionAdapter, ExecutionContext
from app.services.execution.baseline import Baseline
from app.services.execution.overlays import OverlayPolicy
from app.services.execution.browser import (
    AuthConfig,
    PageTelemetry,
    launch_browser,
    new_isolated_context,
    perform_form_login,
    wait_for_stable,
)
from app.services.execution.normalizer import is_environment_error, normalize
from app.services.execution.origin import OriginClassifier, OriginRules
from app.services.scope import Scope

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _at_recorded_login(here: str, ctx: ExecutionContext, test: ExecutableTest) -> bool:
    """A test for a signed-in page that ended at the recorded login's own address (also a login with no password
    field, such as choosing a name), when that address is not the page it was written for."""
    rec = (ctx.auth.recorded or {}) if ctx.auth else {}
    spots = {_spot(u) for u in ((rec.get("check") or {}).get("login_url"), rec.get("start_url")) if u}
    spots.discard(_spot((rec.get("check") or {}).get("url") or ""))  # the shop appears at the login's own address
    target = _spot(urljoin(ctx.base_url + "/", test.target_url or ""))
    return _spot(here) in spots and _spot(here) != target


def _spot(url: str) -> str:
    u = urlparse(url or "")
    return f"{u.netloc}{u.path.rstrip('/')}#{u.fragment}" if u.fragment.startswith("/") else f"{u.netloc}{u.path.rstrip('/')}"


class PlaywrightAdapter(ExecutionAdapter):
    name = "playwright"

    def __init__(self) -> None:
        self._browser: Browser | None = None
        self._browser_lock = asyncio.Lock()
        self._pw = None
        self._origins: OriginClassifier | None = None
        self._pace_lock = asyncio.Lock()
        self._last_session_start = 0.0
        self._session_lock = asyncio.Lock()
        self._session_checked = 0.0

    async def _pace(self, spacing_ms: int) -> None:
        """Space out session starts across all workers (with +/-20% jitter), keeping one fresh context per test."""
        if spacing_ms <= 0:
            return
        async with self._pace_lock:
            gap = spacing_ms / 1000 * random.uniform(0.8, 1.2)
            wait = self._last_session_start + gap - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_session_start = time.monotonic()

    async def _get_browser(self, browser_name: str) -> Browser:
        async with self._browser_lock:
            if self._browser is None or not self._browser.is_connected():
                if self._browser is not None:
                    logger.warning("browser disconnected; relaunching")
                self._browser = await launch_browser(self._pw, browser_name)
            return self._browser

    async def execute(self, tests: list[ExecutableTest], ctx: ExecutionContext) -> None:
        async with async_playwright() as pw:
            self._pw = pw
            # One classifier per run: once a test reveals the platform (e.g. Shopify), every test uses its profile.
            self._origins = OriginClassifier(ctx.base_url, OriginRules.from_settings(ctx.settings.origin_rules))
            self._baseline = Baseline.from_dict(ctx.settings.baseline) or None
            sem = asyncio.Semaphore(max(1, ctx.settings.workers))
            done = 0
            total = len(tests)

            async def run_one(test: ExecutableTest) -> None:
                nonlocal done
                async with sem:
                    try:
                        await self._run_with_retries(test, ctx)
                    except Exception as exc:  # engine crash for this test: record BLOCKED, keep going
                        logger.exception("engine error for %s", test.test_key)
                        raw = _base_raw(test, test.start_attempt, ctx)
                        raw.update(status=ResultStatus.BLOCKED.value, failure_kind="environment",
                                   error_message=f"Execution engine error: {redact_text(str(exc))[:400]}",
                                   evidence_unavailable_reason="Engine error before evidence could be captured",
                                   is_final=True)
                        normalize(raw, priority=test.priority, category=test.category, requires_auth=test.requires_auth)
                        await ctx.result_sink(test, raw)
                    done += 1
                    if ctx.progress:
                        await ctx.progress(f"Executed {done}/{total}: {test.test_key}")

            try:
                await asyncio.gather(*(run_one(t) for t in tests))
            finally:
                if self._browser is not None:
                    try:
                        await self._browser.close()
                    except Exception:
                        pass
                    self._browser = None

    async def _run_with_retries(self, test: ExecutableTest, ctx: ExecutionContext) -> None:
        attempt = test.start_attempt
        max_attempts = test.start_attempt + max(0, ctx.settings.retries)
        while True:
            if ctx.is_cancelled():
                raw = _base_raw(test, attempt, ctx)
                raw.update(status=ResultStatus.SKIPPED.value, error_message="Run cancelled before this test started",
                           is_final=True)
                normalize(raw, priority=test.priority, category=test.category, requires_auth=test.requires_auth)
                await ctx.result_sink(test, raw)
                return
            recorded = test.requires_auth and ctx.auth is not None and ctx.auth.auth_type == "recorded"
            if recorded:
                await self._keep_session(ctx)
            raw = await self._run_attempt(test, ctx, attempt)
            normalize(raw, priority=test.priority, category=test.category, requires_auth=test.requires_auth)
            if recorded and raw.get("ended_on_login") and await self._keep_session(ctx, ended_on_login=True):
                # The session ended under this test and the recorded login renewed it: the test runs again.
                raw = await self._run_attempt(test, ctx, attempt)
                normalize(raw, priority=test.priority, category=test.category, requires_auth=test.requires_auth)
            retry = (
                raw["status"] in (ResultStatus.FAILED.value, ResultStatus.BLOCKED.value, ResultStatus.ENVIRONMENT.value)
                and raw.get("error_type") in ctx.settings.retry_on
                and attempt < max_attempts
                and not ctx.is_cancelled()
                and (not test.no_retry or failed_before_acting(test, raw))
            )
            if not retry and needs_confirmation(raw, test, ctx):
                # Confirm before reporting: one more run. Agreement confirms; disagreement is intermittent.
                confirm = await self._run_attempt(test, ctx, attempt + 1)
                normalize(confirm, priority=test.priority, category=test.category, requires_auth=test.requires_auth)
                if confirm["status"] == ResultStatus.FAILED.value:
                    raw["is_final"] = False
                    await ctx.result_sink(test, raw)
                    confirm["is_final"] = True
                    confirm["confirmed_by_rerun"] = True
                    await self._verify_failure(test, ctx, confirm)
                    await ctx.result_sink(test, confirm)
                else:
                    raw["is_final"] = True
                    raw["error_type"] = ErrorType.INTERMITTENT.value
                    raw["error_message"] = ("Intermittent: failed, then " + confirm["status"].lower() +
                                            " when re-run to confirm. First failure: " + (raw.get("error_message") or ""))[:2000]
                    raw["severity"] = ""
                    await ctx.result_sink(test, raw)
                    confirm["is_final"] = False
                    await ctx.result_sink(test, confirm)
                return
            raw["is_final"] = not retry
            if not retry:
                await self._verify_failure(test, ctx, raw)
            await ctx.result_sink(test, raw)
            if not retry:
                return
            attempt += 1
            # Rate limiting and bot protection need time to cool down; other transient failures retry quickly.
            if raw["status"] == ResultStatus.ENVIRONMENT.value:
                await asyncio.sleep(min(10 * attempt, 30))
            else:
                await asyncio.sleep(min(2 * attempt, 6))

    async def _keep_session(self, ctx: ExecutionContext, *, ended_on_login: bool = False) -> bool:
        """Record login during a run: the shared session is health-checked every two minutes, and at once when a
        signed-in test ended on a login page. An ended session is renewed by replaying the recorded steps (no AI); if
        that fails, the session is lost and the remaining signed-in tests are not run. Returns True when the session
        was renewed because of `ended_on_login` (the test should run again)."""
        from app.services.login_recording import replay_login, session_ok

        async with self._session_lock:
            if ctx.session_lost or not ctx.auth or not ctx.auth.recorded:
                return False
            if (ctx.auth_storage_state or {}).get("_memory_only"):
                return False  # every signed-in test signs in in its own page; there is no shared session to keep
            now = time.monotonic()
            if not ended_on_login and now - self._session_checked < 120:
                return False
            browser = await self._get_browser("chromium")
            ok, why = await session_ok(browser, ctx.auth_storage_state, ctx.auth.recorded.get("check") or {}, ctx.scope)
            self._session_checked = time.monotonic()
            if ok:
                return False  # the session is fine: a test that ended on a login page did so for its own reasons
            state, problem = await replay_login(browser, ctx.auth.recorded, ctx.scope)
            if state:
                ctx.auth_storage_state = state
                ctx.session_log.append({"event": "renewed", "reason": why, "at": _now()})
                return ended_on_login
            ctx.session_lost = True
            ctx.auth_storage_state = None
            ctx.auth_error = (f"the signed-in session ended during the run ({why}) and replaying the recorded login "
                              f"failed ({problem}); record the login again")
            ctx.session_log.append({"event": "lost", "reason": ctx.auth_error, "at": _now()})
            return False

    async def _verify_failure(self, test: ExecutableTest, ctx: ExecutionContext, raw: dict) -> None:
        """Before a failure may become a confirmed defect, check it a second way in a fresh browser session (see
        execution/verification.py). The outcome is stored with the result; the report confirms only on agreement."""
        if raw.get("status") != ResultStatus.FAILED.value or raw.get("error_type") not in CONFIRMABLE | {"Security"}:
            return
        try:
            verdict = await self._independent_check(test, ctx, raw)
        except Exception as exc:  # the check itself failed: nothing proven either way
            verdict = describe(NOT_POSSIBLE, f"the independent check could not run ({str(exc).splitlines()[0][:120]})")
        raw.setdefault("environment", {})["verification"] = verdict

    async def _independent_check(self, test: ExecutableTest, ctx: ExecutionContext, raw: dict) -> dict:
        """Every finding of this failure, checked again by a different method in a fresh browser session
        (execution/verifiers.py). Returns the verification record: only findings a verifier reproduced are confirmed."""
        from app.services.execution import verifiers as vf

        kind, data = failure_kind(raw)
        idx = (raw.get("failed_step_index") or 1) - 1
        step_dicts = [st if isinstance(st, dict) else st.model_dump() for st in test.steps]
        step = step_dicts[idx] if 0 <= idx < len(step_dicts) else {}
        details = ((raw.get("steps") or [{}] * (idx + 1))[idx].get("details") or {}) if 0 <= idx < len(raw.get("steps") or []) else {}
        message = raw.get("error_message") or ""
        s = ctx.settings
        if kind == "functional" and test.no_retry and s.environment_type == "production":
            return vf.overall([vf.finding("*", vf.NOT_POSSIBLE, "the test sends data, so it was not repeated on the live site")])
        scope = Scope(allowed_domains=ctx.scope.allowed_domains, excluded_paths=ctx.scope.excluded_paths,
                      allow_private=ctx.scope.allow_private, allow_static_assets=ctx.scope.allow_static_assets,
                      allow_site_family=ctx.scope.allow_site_family)
        scope._resolved_ok = set(ctx.scope._resolved_ok)
        auth_for_ctx = None
        if ctx.auth is not None:
            if ctx.auth.auth_type in ("http_basic", "bearer_token", "cookies"):
                auth_for_ctx = ctx.auth
            elif test.requires_auth and ctx.auth_storage_state:
                auth_for_ctx = AuthConfig(auth_type="storage_state", storage_state=ctx.auth_storage_state)
        url = raw.get("url") or ""
        if not url.startswith(("http://", "https://")):
            url = ctx.base_url.rstrip("/") + "/" + (test.target_url or "").lstrip("/")
        browser = await self._get_browser(s.browser)
        context = await new_isolated_context(browser, scope, auth=auth_for_ctx, viewport=s.viewport, locale=s.locale)
        context.set_default_timeout(s.step_timeout_ms)
        context.set_default_navigation_timeout(s.navigation_timeout_ms)
        try:
            if kind == "images":
                return vf.overall([vf.finding("*", *await check_resources(context, kind, data, url, scope))])
            if kind == "document":
                return vf.overall([vf.finding("*", *await check_document(context, data, url, scope))])
            if kind == "resource":
                return vf.overall([vf.finding("*", *await check_resource(context, data, scope))])
            if kind == "status":
                return vf.overall([vf.finding("*", *await check_status(context, data, scope))])
            page = await context.new_page()
            secrets = ctx.auth.secret_values() if ctx.auth else []
            telemetry = PageTelemetry(secrets=secrets, classifier=self._origins, baseline=self._baseline, report_baseline=True)
            telemetry.attach(page)
            sizes: list[tuple[str, int]] = []
            page.on("response", lambda r: sizes.append((r.url, int((r.headers or {}).get("content-length") or 0))))
            steps = [TestStep.model_validate(st) for st in test.steps]
            for st in steps:  # the same screen size as the test
                if st.action == "set_viewport" and st.value:
                    w, _, h = st.value.partition("x")
                    await page.set_viewport_size({"width": int(w), "height": int(h)})
                    break
            data_ctx = DataContext(run_key=ctx.run_key, test_key=test.test_key, attempt=0, base_url=ctx.base_url,
                                   auth=ctx.auth, test_data=test.test_data or {}, env_vars=ctx.env_vars,
                                   test_email=s.test_email)
            sctx = StepContext(page=page, scope=scope, telemetry=telemetry, data=data_ctx, step_timeout_ms=s.step_timeout_ms,
                               nav_timeout_ms=s.navigation_timeout_ms, overlays=OverlayPolicy.from_settings(s.overlays))
            if uses_memory_signin := bool(test.requires_auth and ctx.auth and ctx.auth.auth_type == "recorded"
                                          and (ctx.auth_storage_state or {}).get("_memory_only")):
                from app.services.login_recording import sign_in_on_page

                signed, why = await sign_in_on_page(page, ctx.auth.recorded)
                if not signed:
                    return vf.overall([vf.finding("*", vf.NOT_POSSIBLE, f"the re-check could not sign in ({why})")])
                sctx.keep_page_memory = True

            if kind == "functional":
                # The steps before the failing check are repeated; the check itself is then read a different way.
                empty = vf.empty_inputs(step_dicts, [data_ctx.resolve(str(st.get("value") or "")) for st in step_dicts])
                if empty:
                    return vf.overall([vf.finding("*", vf.NOT_POSSIBLE, empty)])
                try:
                    for st in steps[:idx]:
                        if not (uses_memory_signin and st.action == "goto" and page.url.split("#")[0] == urljoin(
                                ctx.base_url + "/", str(st.value or "")).split("#")[0] and "#" not in str(st.value or "")):
                            await execute_step(sctx, st)
                except StepFailure as f:
                    return vf.overall([vf.finding("*", vf.NOT_POSSIBLE, f"the steps before the check could not be repeated ({str(f)[:100]})")])
                await wait_for_stable(page)
                if steps[idx].action == "audit_cart_totals":  # a rule check that depends on the steps before it
                    return vf.overall(await vf.verify_cart_totals(page))
                if steps[idx].action.startswith("audit_"):
                    return vf.overall([])
                el = None
                if steps[idx].locator is not None:
                    try:
                        el, _ = await resolve_locator(page, steps[idx], min(s.step_timeout_ms, 5000))
                    except StepFailure:
                        if steps[idx].action == "assert_visible":
                            return vf.overall([vf.finding("*", vf.AGREED, "looked for the element directly: it is not in the page")])
                        if steps[idx].action == "assert_hidden":
                            return vf.overall([vf.finding("*", vf.DISAGREED, "looked for the element directly: it is not in the page")])
                        return vf.overall([vf.finding("*", vf.NOT_POSSIBLE, "the element could not be found again")])
                return vf.overall([await vf.verify_assertion(page, step, el, ctx.base_url)])

            if uses_memory_signin and same_document(page.url, url):
                # Signed in inside this page: a load would sign it out and the re-check would look at the login page.
                if urlparse(page.url).fragment != urlparse(url).fragment:
                    await page.evaluate("(h) => { location.hash = h; }", urlparse(url).fragment)
            else:
                await page.goto(url, wait_until="domcontentloaded")
            await wait_for_stable(page)
            await telemetry.wait_for_quiet(page)
            if uses_memory_signin and (kind == "script" or details.get("type") == "performance"):
                return vf.overall([vf.finding("*", vf.NOT_POSSIBLE, "this needs a fresh page load, which signs this site out")])
            if kind == "script":
                seen = [e.get("text", "") for e in telemetry.console_errors()]
                hit = any(data["text"][:40] in t for t in seen)
                return vf.overall([vf.finding("*", vf.AGREED if hit else vf.DISAGREED, "a plain visit in a fresh session "
                                              + ("shows the same script error" if hit else "showed no such script error"))])
            action, t = step.get("action", ""), details.get("type")
            el = None
            if steps[idx].locator is not None and action.startswith("audit_"):
                try:
                    el, _ = await resolve_locator(page, steps[idx], min(s.step_timeout_ms, 5000))
                except StepFailure:
                    el = None
            if kind == "links":
                return vf.overall(await vf.verify_links(page, context, details, url, scope))
            if t == "accessibility":
                return vf.overall(await vf.verify_accessibility(page, details))
            if t == "seo":
                return vf.overall(await vf.verify_seo(page, details))
            if t == "security":
                return vf.overall(await vf.verify_security(page, context, details, url))
            if t == "layout":
                return vf.overall(await vf.verify_layout(page))
            if t == "keyboard":
                return vf.overall(await vf.verify_keyboard(page, details))
            if t == "performance":
                host = urlparse(url).netloc
                own_kb = sum(n for u, n in sizes if urlparse(u).netloc == host) / 1024
                out = []
                for o in details.get("over_budget") or []:
                    if o.get("metric") == "weight_kb" and own_kb > 0:
                        out.append(vf.finding(o["metric"], vf.AGREED if own_kb > o["budget"] else vf.DISAGREED,
                                              f"added up the sizes of the site's own responses on a fresh load: {int(own_kb)} KB"))
                    else:
                        out.append(vf.finding(o.get("metric", "*"), vf.NO_VERIFIER, "no second method for this measurement"))
                return vf.overall(out)
            if action == "audit_sort":
                return vf.overall(await vf.verify_sort(page, el, str(step.get("value") or "")))
            if action == "audit_price_filter":
                return vf.overall(await vf.verify_price_filter(page, el))
            if action == "audit_add_to_cart":
                return vf.overall(await vf.verify_add_to_cart(page, el, message))
            if action == "audit_cart_totals":
                return vf.overall(await vf.verify_cart_totals(page))
            if action == "audit_field_integrity":
                return vf.overall(await vf.verify_field_integrity(page, el))
            if action == "audit_home_links":
                return vf.overall(await vf.verify_home_links(page, ctx.base_url))
            if action == "audit_listing_images":
                return vf.overall(await vf.verify_listing_images(page, context))
            if action == "audit_not_stuck":
                return vf.overall(await vf.verify_not_stuck(page, message))
            if action == "audit_search":
                return vf.overall(await vf.verify_search(page, el, str(step.get("value") or "")))
            return vf.overall([])  # no second method for this kind of finding: a possible issue, never confirmed
        finally:
            await _safe(context.close())

    async def _run_attempt(self, test: ExecutableTest, ctx: ExecutionContext, attempt: int) -> dict[str, Any]:
        s = ctx.settings
        raw = _base_raw(test, attempt, ctx)
        t0 = time.monotonic()

        if test.safety_skip:
            raw.update(status=ResultStatus.SKIPPED.value, failure_kind="safety", error_message=test.safety_skip,
                       evidence_unavailable_reason="Not run: safe mode for production targets")
            return raw
        if test.is_destructive and not s.allow_destructive:
            raw.update(status=ResultStatus.SKIPPED.value,
                       error_message="Destructive test skipped: destructive tests are disabled unless explicitly allowed")
            return raw
        try:
            steps = [TestStep.model_validate(st) for st in test.steps]
        except ValidationError as exc:
            raw.update(status=ResultStatus.BLOCKED.value, failure_kind="test",
                       error_message=f"Invalid test definition: {str(exc)[:400]}",
                       evidence_unavailable_reason="Test was not executed because its definition is invalid")
            return raw
        uses_credentials = any(CREDENTIAL_PLACEHOLDER.search(str(st.value or "")) for st in steps)
        if (uses_credentials or test.requires_auth) and ctx.auth is None:
            raw.update(status=ResultStatus.BLOCKED.value, failure_kind="credentials",
                       error_message="Not run: this test needs a signed-in user or login credentials, and no test "
                                     "credentials are configured for this environment",
                       evidence_unavailable_reason="Test not started because no test credentials are configured")
            return raw
        uses_session = test.requires_auth and ctx.auth is not None and ctx.auth.auth_type in ("form_login", "storage_state",
                                                                                            "recorded")
        if uses_session and not ctx.auth_storage_state:
            raw.update(status=ResultStatus.BLOCKED.value, failure_kind="auth",
                       error_message=f"Authentication precondition failed: {ctx.auth_error or 'no authenticated session'}",
                       evidence_unavailable_reason="Test not started because authentication could not be established")
            return raw

        # Environment-level auth (basic/bearer/cookies) applies to every test; session auth only when required.
        # Tests that end or mutate the session (logout, cookie clearing) get their OWN login so that parallel
        # tests sharing the cached session are not invalidated (test data isolation).
        own_login = uses_session and ctx.auth.auth_type in ("form_login", "recorded") and ends_session(test, steps)
        auth_for_ctx: AuthConfig | None = None
        if ctx.auth is not None:
            if ctx.auth.auth_type in ("http_basic", "bearer_token", "cookies"):
                auth_for_ctx = ctx.auth
            elif uses_session and not own_login:
                auth_for_ctx = AuthConfig(auth_type="storage_state", storage_state=ctx.auth_storage_state)
        scope = Scope(allowed_domains=ctx.scope.allowed_domains, excluded_paths=ctx.scope.excluded_paths,
                      allow_private=ctx.scope.allow_private, allow_static_assets=ctx.scope.allow_static_assets,
                      allow_site_family=ctx.scope.allow_site_family)
        scope._resolved_ok = set(ctx.scope._resolved_ok)
        secrets = ctx.auth.secret_values() if ctx.auth else []

        video_dir = tempfile.mkdtemp(prefix="qa-video-") if s.video_enabled else None
        browser = await self._get_browser(s.browser)
        if own_login and ctx.auth.auth_type == "recorded":
            # Its own sign-in (the recorded steps replayed), so ending it cannot sign out the tests sharing the session.
            from app.services.login_recording import replay_login

            own_state, msg = await replay_login(browser, ctx.auth.recorded, scope)
            if not own_state:
                raw.update(status=ResultStatus.BLOCKED.value, failure_kind="auth",
                           error_message=f"Authentication precondition failed (isolated session): {msg}",
                           evidence_unavailable_reason="Test not started because its isolated login failed",
                           duration_ms=int((time.monotonic() - t0) * 1000), finished_at=_now())
                return raw
            auth_for_ctx, own_login = AuthConfig(auth_type="storage_state", storage_state=own_state), False
        await self._pace(s.session_spacing_ms)
        context = await new_isolated_context(browser, scope, auth=auth_for_ctx, viewport=s.viewport,
                                             record_video_dir=video_dir, user_agent_suffix=s.user_agent_suffix,
                                             locale=s.locale)
        context.set_default_timeout(s.step_timeout_ms)
        context.set_default_navigation_timeout(s.navigation_timeout_ms)
        page = await context.new_page()
        writes_blocked: list[str] = []
        if uses_session and ctx.auth.auth_type == "recorded" and (ctx.auth_storage_state or {}).get("_memory_only"):
            # The site keeps the sign-in only in the open page (proof run 4): this test signs in in its own page first,
            # by the recorded steps; its in-page addresses then keep it.
            from app.services.login_recording import sign_in_on_page

            signed, why = False, ""
            for _ in range(2):  # a network blip while signing in is not a failed login: once more
                try:
                    signed, why = await sign_in_on_page(page, ctx.auth.recorded)
                except Exception as exc:
                    signed, why = False, str(exc).splitlines()[0][:120]
                if signed or "net::" not in why:
                    break
            if not signed:
                await _safe(context.close())
                raw.update(status=ResultStatus.BLOCKED.value, failure_kind="auth",
                           error_message=f"Authentication precondition failed (signing in in the test's page): {why}",
                           evidence_unavailable_reason="Test not started because signing in failed",
                           duration_ms=int((time.monotonic() - t0) * 1000), finished_at=_now())
                return raw
        if test.block_writes:
            async def _no_writes(route, request) -> None:
                if request.method in ("GET", "HEAD", "OPTIONS"):
                    await route.fallback()  # the scope guard still applies
                else:
                    writes_blocked.append(f"{request.method} {request.url.split('?')[0][:150]}")
                    await route.abort("blockedbyclient")

            await page.route("**/*", _no_writes)
        if own_login:
            # Logged in before tracing starts, so typed credentials never appear in the trace.
            ok, msg = await perform_form_login(page, ctx.auth, s.navigation_timeout_ms)
            if not ok:
                await _safe(context.close())
                raw.update(status=ResultStatus.BLOCKED.value, failure_kind="auth",
                           error_message=f"Authentication precondition failed (isolated session): {msg}",
                           evidence_unavailable_reason="Test not started because its isolated login failed",
                           duration_ms=int((time.monotonic() - t0) * 1000), finished_at=_now())
                return raw
        tracing = False
        if s.trace_on_failure:
            try:
                await context.tracing.start(screenshots=True, snapshots=True, sources=False,
                                            title=f"{ctx.run_key} {test.test_key}")
                tracing = True
            except Exception as exc:
                logger.warning("tracing unavailable: %s", exc)
        telemetry = PageTelemetry(secrets=secrets, classifier=self._origins, baseline=self._baseline,
                                  report_baseline=reports_baseline(test))
        telemetry.attach(page)
        data = DataContext(run_key=ctx.run_key, test_key=test.test_key, attempt=attempt, base_url=ctx.base_url,
                           auth=ctx.auth, test_data=test.test_data or {}, env_vars=ctx.env_vars,
                           test_email=s.test_email)
        sctx = StepContext(page=page, scope=scope, telemetry=telemetry, data=data,
                           step_timeout_ms=s.step_timeout_ms, nav_timeout_ms=s.navigation_timeout_ms,
                           overlays=OverlayPolicy.from_settings(s.overlays),
                           reports_hosting_status="smoke" in (test.tags or []) or test.category == "regression",
                           keep_page_memory=bool(uses_session and ctx.auth.auth_type == "recorded"
                                                 and (ctx.auth_storage_state or {}).get("_memory_only")))
        failure: StepFailure | None = None
        failed_index: int | None = None
        step_results: list[dict] = []

        check_failures: list[dict] = []
        hard_stop = [False]

        before: dict[str, str] = {}  # the page just before the latest action: what a later check must change

        async def run_steps() -> None:
            nonlocal failure, failed_index
            for i, step in enumerate(steps):
                st0 = time.monotonic()
                entry = {"step_index": i + 1, "action": step.action,
                         "description": step.description or f"{step.action} {step.value or ''}".strip(),
                         "status": StepStatus.PASSED.value, "error": "", "locator_used": {}, "url": ""}
                step_results.append(entry)
                if step.action in ACTING_FOR_CHECKS:
                    try:
                        before.update(text=(await page.inner_text("body", timeout=3000)).lower(), url=page.url.lower())
                    except Exception:
                        before.clear()
                try:
                    meta = await execute_step(sctx, step)
                    if before and step.locator is None and step.value and (
                            (step.action == "assert_text" and str(step.value).lower() in before.get("text", "")) or
                            (step.action == "assert_url" and str(step.value).lower() in before.get("url", ""))):
                        # Already true before the action ("Mystery" is in the menu): it proves nothing about it.
                        entry["non_discriminating"] = True
                    entry["locator_used"] = meta.get("locator", {}) | ({"api": meta["api"]} if "api" in meta else {})
                    if meta.get("audit"):
                        entry["details"] = meta["audit"]
                    # Evidence: what this step itself observed, read from the page right after it passed (part B).
                    entry["observed"] = redact_text(await observe_step(page, step, meta, telemetry),
                                                    extra_secrets=secrets)[:300]
                    if s.screenshot_every_step or meta.get("screenshot"):
                        entry["screenshot"] = await _capture(page, ctx, test, attempt, i + 1)
                except StepFailure as f:
                    doc = telemetry.last_document_status
                    if f.kind in ("assertion", "locator", "unverified", "action") and doc and (doc >= 500 or doc == 429):
                        # The host answered with its own error page (overloaded, restarting): nothing on it is the
                        # site's page, so a missing element or text says nothing about the site or the test.
                        f = StepFailure(f"Site not answering normally (HTTP {doc}) when this step ran: {f}",
                                        kind="environment", actual=f.actual, details=f.details)
                    if step.soft and is_check(step) and f.kind in ("assertion", "locator"):
                        # The expectation was never observed on the site: a mismatch is unverified, not a defect.
                        f = StepFailure(f"Unverified expectation (never observed during discovery): {f}", kind="unverified",
                                        actual=f.actual, details=f.details)
                    entry["status"] = StepStatus.FAILED.value
                    entry["error"] = redact_text(str(f), extra_secrets=secrets)[:2000]
                    if f.details:
                        entry["details"] = f.details
                    if failure is None or (failure.kind == "unverified" and f.kind != "unverified"):
                        failure, failed_index = f, i
                    if is_check(step) and f.kind in SOFT_KINDS:
                        # Soft check: record it and keep verifying, so every check in the test case is evaluated.
                        check_failures.append({"step_index": i + 1, "check": entry["description"][:300],
                                               "error": entry["error"][:500], "kind": f.kind})
                        continue
                    hard_stop[0] = True
                    hard_stop.append(i)
                finally:
                    entry["duration_ms"] = int((time.monotonic() - st0) * 1000)
                    entry["url"] = redact_text(page.url, extra_secrets=secrets)[:2000]
                if hard_stop[0]:
                    return

        try:
            await asyncio.wait_for(run_steps(), timeout=s.test_timeout_ms / 1000)
        except asyncio.TimeoutError:
            failure = StepFailure(f"Test exceeded the global timeout of {s.test_timeout_ms} ms", kind="timeout")
            failed_index = len(step_results) - 1 if step_results else 0
            if step_results:
                step_results[-1]["status"] = StepStatus.FAILED.value
                step_results[-1]["error"] = str(failure)
        except Exception as exc:
            failure = StepFailure(f"Unexpected engine error: {str(exc)[:300]}", kind="environment")
            failed_index = len(step_results) - 1 if step_results else 0

        # Mark remaining steps as skipped.
        for j in range(len(step_results), len(steps)):
            st = steps[j]
            step_results.append({"step_index": j + 1, "action": st.action,
                                 "description": st.description or st.action, "status": StepStatus.SKIPPED.value,
                                 "error": "", "locator_used": {}, "url": "", "duration_ms": 0})

        raw["steps"] = step_results
        # Count checks. An audit step contributes each rule/item it evaluated (e.g. every WCAG rule, every link).
        total = passed = failed = not_run = 0
        for i, st in enumerate(steps):
            if not is_check(st):
                continue
            entry = step_results[i] if i < len(step_results) else None
            inner = ((entry or {}).get("details") or {}).get("checks")
            if entry is None or entry["status"] == StepStatus.SKIPPED.value:
                total += 1
                not_run += 1
            elif inner and inner.get("total"):
                total += inner["total"]
                passed += inner["passed"]
                failed += inner["failed"]
            else:
                total += 1
                if entry["status"] == StepStatus.PASSED.value:
                    passed += 1
                else:
                    failed += 1
        raw["checks_total"], raw["checks_passed"], raw["checks_failed"], raw["checks_not_run"] = total, passed, failed, not_run
        # The step that stopped the test counts as a failed check only if it was itself a check (not an action).
        stop_i = hard_stop[1] if len(hard_stop) > 1 else None
        raw["check_failures"] = check_failures + (
            [{"step_index": stop_i + 1, "check": step_results[stop_i]["description"][:300], "error": step_results[stop_i]["error"][:500],
              "kind": failure.kind}] if stop_i is not None and is_check(steps[stop_i])
            and all(c["step_index"] != stop_i + 1 for c in check_failures) else [])
        raw["url"] = redact_text(page.url, extra_secrets=secrets)[:2000]
        # Only first-party problems are failures; everything else (telemetry, platform, third parties) is an observation.
        raw["console_errors"] = telemetry.console_errors()[:100]
        raw["network_failures"] = telemetry.network_failures[:100]
        raw["observations"] = telemetry.observations()
        raw["environment"]["platform"] = self._origins.platform if self._origins else ""
        raw["environment"]["noise"] = telemetry.noise_summary()
        if sctx.overlays_seen:
            raw["environment"]["overlays"] = sctx.overlays_seen[:10]
        raw["blocked_requests"] = scope.blocked[:100]
        unavailable: list[str] = []

        if failure is None:
            raw["status"] = ResultStatus.PASSED.value
            raw["actual"] = "All steps passed; expected behaviour observed."
            try:
                if test.requires_auth:
                    # A single-page app draws its login form only after checking the session: a fast test was over
                    # before it appeared (release bar round 2, site 3: /admin/rooms "passed" on the login page).
                    await wait_for_stable(page, 300, 3000)
                on_login = bool(await page.locator("input[type=password]").count()) and \
                    await page.locator("input[type=password]").first.is_visible()
                login_path = urlparse(ctx.auth.login_url).path.rstrip("/") if ctx.auth and ctx.auth.login_url else ""
                target_path = urlparse(urljoin(ctx.base_url + "/", test.target_url or "")).path.rstrip("/")
                if test.requires_auth and login_path and urlparse(page.url).path.rstrip("/") == login_path != target_path:
                    on_login = True  # sent to a signed-in page, ended at the login address
                if test.requires_auth and _at_recorded_login(page.url, ctx, test):
                    on_login = True
            except Exception:
                on_login = False
            step_dumps = [st.model_dump() if hasattr(st, "model_dump") else st for st in steps]
            reason = unchecked_pass_reason(step_dumps, step_results, requires_auth=bool(test.requires_auth),
                                           on_login_page=on_login, category=test.category)
            # A pass needs recorded evidence that it observed what its title says (part B): no evidence, no pass.
            evidence, gap = pass_evidence(test.title, step_dumps, step_results)
            raw["environment"]["evidence"] = evidence[:25]
            reason = reason or gap
            raw["ended_on_login"] = bool(test.requires_auth and on_login)
            if reason:  # a pass that proves nothing is "not checked", never a pass
                raw["environment"]["verification"] = {"pass_checked": False, "reason": reason}
            if tracing:
                await _safe(context.tracing.stop())
        else:
            if test.requires_auth:
                try:
                    await wait_for_stable(page, 300, 3000)
                    raw["ended_on_login"] = bool(await page.locator("input[type=password]").locator("visible=true").count()) \
                        or _at_recorded_login(page.url, ctx, test)
                except Exception:
                    pass
            challenge = await detect_challenge(page) if failure.kind not in ("scope", "environment") else ""
            if challenge:
                failure = StepFailure(f"Blocked by {challenge}: automated browsers cannot pass human verification. "
                                      f"Original step error: {failure}", kind="captcha", actual=challenge)
            first_nav_failed = failed_index == 0 and steps and steps[0].action == "goto"
            environment = failure.kind == "environment" or (
                failure.kind in ("navigation", "timeout") and is_environment_error(str(failure)))
            blocked = failure.kind in ("scope",) or failure.kind in NOT_EVALUATED_KINDS or \
                (failure.kind in ("navigation",) and first_nav_failed)
            raw["status"] = (ResultStatus.ENVIRONMENT.value if environment else
                             ResultStatus.BLOCKED.value if blocked else ResultStatus.FAILED.value)
            raw["failure_kind"] = failure.kind
            raw["failed_step_index"] = (failed_index or 0) + 1
            raw["failed_action"] = steps[failed_index or 0].action if steps else ""
            fdesc = step_results[failed_index or 0]["description"] if step_results else ""
            raw["failed_step"] = f"Step {(failed_index or 0) + 1}: {fdesc}"[:1000]
            extra = len(check_failures) - 1 if not hard_stop[0] else len(check_failures)
            raw["error_message"] = redact_text(str(failure), extra_secrets=secrets)[:3800] + (
                f" (+{extra} more failed check{'s' if extra > 1 else ''} in this test case)" if extra > 0 else "")
            raw["actual"] = redact_text(failure.actual or str(failure), extra_secrets=secrets)[:4000]
            # ---- evidence ----
            shot = await _capture(page, ctx, test, attempt, (failed_index or 0) + 1, failure=True)
            if shot:
                raw["evidence"].append(shot)
                if step_results:
                    step_results[failed_index or 0]["screenshot"] = shot
            else:
                unavailable.append("screenshot: page not capturable (closed, crashed or never loaded)")
            try:
                html = await page.content()
                body_text = await page.locator("body").inner_text(timeout=2000)
                snap = json.dumps({"url": raw["url"], "title": await page.title(),
                                   "visible_text": redact_text(body_text, extra_secrets=secrets)[:20000],
                                   "html": redact_text(html, extra_secrets=secrets)[:300000]})
                raw["page_text"] = redact_text(body_text, extra_secrets=secrets)[:3000]
                raw["evidence"].append(await ctx.evidence_sink(test.test_key, attempt, "dom_snapshot", snap.encode(),
                                                               "application/json", None, {}))
            except Exception:
                unavailable.append("dom_snapshot: page content not readable")
            # Evidence keeps everything that was recorded, each entry labelled with its origin.
            all_console = telemetry.classified_console()
            raw["evidence"].append(await ctx.evidence_sink(
                test.test_key, attempt, "console_log", json.dumps(all_console, indent=1).encode(),
                "application/json", None, {"count": len(all_console), "counted": len(raw["console_errors"])}))
            raw["evidence"].append(await ctx.evidence_sink(
                test.test_key, attempt, "network_log",
                json.dumps({"failures": telemetry.classified_requests(), "api_calls": telemetry.api_calls[:200],
                            "blocked_by_scope": raw["blocked_requests"]}, indent=1).encode(),
                "application/json", None, {"failures": len(raw["network_failures"])}))
            if tracing:
                if data.used_credentials:
                    await _safe(context.tracing.stop())
                    unavailable.append("trace: suppressed because the test typed stored credentials "
                                       "(traces record typed values)")
                else:
                    trace_path = os.path.join(tempfile.mkdtemp(prefix="qa-trace-"), "trace.zip")
                    try:
                        await context.tracing.stop(path=trace_path)
                        with open(trace_path, "rb") as fh:
                            raw["evidence"].append(await ctx.evidence_sink(test.test_key, attempt, "trace", fh.read(),
                                                                           "application/zip", None, {}))
                    except Exception as exc:
                        unavailable.append(f"trace: could not be saved ({str(exc)[:120]})")
                    finally:
                        _rm(trace_path)
            elif not s.trace_on_failure:
                unavailable.append("trace: disabled in project settings")

        video_path = None
        try:
            if video_dir and page.video:
                video_path = await page.video.path()
        except Exception:
            video_path = None
        await _safe(context.close())
        if video_path and os.path.exists(video_path):
            with open(video_path, "rb") as fh:
                raw["evidence"].append(await ctx.evidence_sink(test.test_key, attempt, "video", fh.read(), "video/webm",
                                                               None, {}))
            _rm(video_path)

        raw["evidence_unavailable_reason"] = "; ".join(unavailable)
        raw["duration_ms"] = int((time.monotonic() - t0) * 1000)
        raw["finished_at"] = _now()
        if writes_blocked:
            raw.setdefault("environment", {})["writes_blocked"] = writes_blocked[:10]
            if raw["status"] != ResultStatus.PASSED.value:
                # The outcome needed the server's answer, which safe mode did not let the form ask for: nothing proven.
                raw.update(status=ResultStatus.SKIPPED.value, failure_kind="", error_type="", severity="",
                           error_message=("Safe mode: the form tried to send data to the production site "
                                          f"({writes_blocked[0]}); the request was stopped in the browser, so the "
                                          "site's answer could not be checked. Allow validation submits to test it."))
        return raw


_LOGOUT_RE = re.compile(r"log[\s_-]?out|sign[\s_-]?out|log[\s_-]?off", re.I)


SOFT_KINDS = {"assertion", "quality", "application", "locator", "auth", "unverified", "security"}
# Outcomes that could not evaluate the product at all (reported BLOCKED, with no severity).
NOT_EVALUATED_KINDS = {"captcha", "credentials"}


# Failures that can become confirmed defects; locator problems, unverified expectations and outcomes that never judged
# the site are not re-run to confirm.
CONFIRMABLE = {"Application", "Assertion", "Quality"}


def needs_confirmation(raw: dict, test, ctx) -> bool:
    """Re-run once before confirming, except tests that must not repeat (form submissions, logins, data changes:
    safe mode marks them no_retry) and audits whose measurements already settle the outcome."""
    if not ctx.settings.confirm_failures or test.no_retry or raw["status"] != ResultStatus.FAILED.value:
        return False
    if raw.get("error_type") not in CONFIRMABLE or ctx.is_cancelled():
        return False
    return not any(str(s.get("action", "")).startswith("audit_performance") for s in test.steps)


_ACTING = {"click", "dblclick", "press", "upload_file", "api_request"}


ACTING_FOR_CHECKS = {"click", "dblclick", "press", "select_option", "check", "uncheck", "go_back", "go_forward"}


def failed_before_acting(test, raw: dict) -> bool:
    """A test that submits a form is never retried once it may have sent something; one that failed before its first
    click (a page that did not load) sent nothing, so a retry is safe (Pilot 3: a 45 s page timeout stayed unanswered)."""
    idx = raw.get("failed_step_index")
    if not idx:
        return False
    steps = test.steps or []
    first = next((i for i, st in enumerate(steps) if (st.get("action") if isinstance(st, dict) else getattr(st, "action", ""))
                  in _ACTING), len(steps))
    return idx - 1 < first


def reports_baseline(test) -> bool:
    """Page-load (smoke) and regression-guard tests report errors a page always has; tests that act on a page
    judge only what their own actions caused. A test that only opens pages and checks them is a page-load test, however
    it was written: "no console errors on /javascript_error" passed by ignoring the page's own error (RUN-2026-000030)."""
    if "smoke" in (test.tags or []) or test.category == "regression":
        return True
    steps = getattr(test, "steps", None) or []
    return bool(steps) and not any(s.get("action") in INTERACTIONS or s.get("action") == "upload_file" for s in steps)
CREDENTIAL_PLACEHOLDER = re.compile(r"\{\{\s*credential\.", re.I)

_CHALLENGE_JS = r"""() => {
  const shown = (e) => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
    return r.width > 100 && r.height > 100 && s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0'; };
  const frame = Array.from(document.querySelectorAll('iframe')).find(f =>
    /hcaptcha\.com|recaptcha\/(api2|enterprise)\/bframe|challenges\.cloudflare\.com/.test(f.src || '') && shown(f));
  if (frame) return 'a CAPTCHA challenge (' + new URL(frame.src).hostname + ')';
  if (/\/challenge\b/.test(location.pathname)) return 'a bot-protection challenge page (' + location.pathname + ')';
  const text = document.body ? document.body.innerText.slice(0, 5000) : '';
  if (/verify (that )?you are (a )?human|are you a robot|complete the captcha/i.test(text)) return 'a CAPTCHA prompt';
  return '';
}"""


async def detect_challenge(page) -> str:
    """'' or what kind of human-verification step is blocking automation (hCaptcha, reCAPTCHA, Turnstile...)."""
    try:
        return await page.evaluate(_CHALLENGE_JS)
    except Exception:
        return ""


def is_check(step: TestStep) -> bool:
    """A check is a verification step; failing checks do not stop the remaining checks of the test case."""
    return step.action.startswith(("assert_", "audit_"))


def ends_session(test: ExecutableTest, steps: list[TestStep]) -> bool:
    """True when a test logs out, clears cookies or otherwise invalidates its session."""
    if test.category == "session":
        return True
    for st in steps:
        if st.action == "clear_cookies":
            return True
        text = " ".join(filter(None, [st.description, st.value or "", st.locator.value if st.locator else ""]))
        if st.action in ("click", "press", "goto", "api_request") and _LOGOUT_RE.search(text):
            return True
    return False


def _base_raw(test: ExecutableTest, attempt: int, ctx: ExecutionContext) -> dict[str, Any]:
    return {
        "run_id": ctx.run_id, "test_id": test.test_key, "test_version": test.version, "attempt": attempt,
        "profile": ctx.profile,
        "status": ResultStatus.SKIPPED.value, "duration_ms": 0, "failed_step": "", "failed_step_index": None,
        "expected": test.expected_result, "actual": "", "error_type": "", "error_message": "", "failure_kind": "",
        "severity": "", "confidence": 1.0, "url": "", "steps": [], "evidence": [], "console_errors": [],
        "network_failures": [], "observations": [], "blocked_requests": [], "evidence_unavailable_reason": "", "started_at": _now(),
        "checks_total": sum(1 for st in test.steps if str(st.get("action", "")).startswith(("assert_", "audit_"))),
        "checks_passed": 0, "checks_failed": 0, "check_failures": [],
        "finished_at": _now(),
        "environment": {"base_url": ctx.base_url, "browser": ctx.settings.browser,
                        "viewport": f"{ctx.settings.viewport[0]}x{ctx.settings.viewport[1]}"},
    }


async def _capture(page, ctx: ExecutionContext, test: ExecutableTest, attempt: int, step_index: int,
                   failure: bool = False) -> dict | None:
    try:
        png = await page.screenshot(full_page=False, type="png", timeout=10000,
                                    mask=[page.locator("input[type=password]")])
    except Exception:
        return None
    return await ctx.evidence_sink(test.test_key, attempt, "screenshot", png, "image/png", step_index,
                                   {"on_failure": failure})


async def _safe(coro) -> None:
    try:
        await coro
    except Exception:
        pass


def _rm(path: str | None) -> None:
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except OSError:
        pass
