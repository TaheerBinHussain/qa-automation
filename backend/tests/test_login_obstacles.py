"""Part 3: login steps a test account cannot complete are detected and named, never worked around."""
import asyncio

import pytest

from tests.sites.harness import serve
from tests.sites import webapp

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def base():
    with serve(webapp.app) as url:
        yield url


def _login(base, path):
    from playwright.async_api import async_playwright

    from app.services.execution.browser import AuthConfig, launch_browser, new_isolated_context, perform_form_login
    from app.services.scope import Scope

    async def go():
        async with async_playwright() as pw:
            browser = await launch_browser(pw, "chromium")
            try:
                ctx = await new_isolated_context(browser, Scope(["127.0.0.1", "localhost"], allow_private=True))
                page = await ctx.new_page()
                return await perform_form_login(page, AuthConfig(auth_type="form_login", username=webapp.USER,
                                                                 password=webapp.PASSWORD, login_url=base + path))
            finally:
                await browser.close()
    return asyncio.run(go())


@pytest.mark.parametrize("path,expected", [
    ("/mfa/login", "one-time code"),
    ("/sso/login", "single sign-on"),
    ("/captcha/login", "CAPTCHA"),
    ("/magic/login", "emailed link"),
])
def test_obstacles_are_named(base, path, expected):
    ok, msg = _login(base, path)
    assert not ok and expected in msg and webapp.PASSWORD not in msg


def test_a_normal_login_still_works(base):
    ok, msg = _login(base, "/login")
    assert ok, msg


def test_blocked_reason_reaches_the_verdict():
    from app.services.analysis.rules import FailureFacts, classify

    v = classify(FailureFacts(test_key="TC-1", status="BLOCKED", error_type="Authentication",
                              error_message="Authentication precondition failed: Login requires a one-time code "
                                            "(two-step verification), which automated tests cannot provide"))
    assert v.bucket == "blocked" and "one-time code" in v.reason


def test_saved_sessions_are_checked_before_use():
    from datetime import datetime, timezone

    from app.services.credentials import saved_session_problem

    now = datetime(2026, 10, 3, tzinfo=timezone.utc)
    assert "empty" in saved_session_problem({})
    old = {"cookies": [{"name": "s", "value": "x", "expires": now.timestamp() - 86400}]}
    assert "expired on 2026-10-02" in saved_session_problem(old, now)
    fresh = {"cookies": [{"name": "s", "value": "x", "expires": now.timestamp() + 86400}]}
    session_only = {"cookies": [{"name": "s", "value": "x", "expires": -1}]}
    assert saved_session_problem(fresh, now) == "" and saved_session_problem(session_only, now) == ""


def test_walls_from_headers_and_the_verdict_names_them():
    from app.services.execution.access import wall_from_response
    from app.services.reports.insights import access_verdict

    assert "Cloudflare" in wall_from_response(403, {"cf-mitigated": "challenge"})
    assert "DataDome" in wall_from_response(403, {"X-DataDome": "protected"})
    assert "429" in wall_from_response(429, {})
    assert wall_from_response(403, {"server": "nginx"}) == ""  # a site's own 403 is not bot protection
    v = access_verdict({"access": {"blocked": True, "reason": "Cloudflare challenge (HTTP 403)"}}, {"level": "ready"})
    assert v["level"] == "unknown" and "Cloudflare challenge" in v["reason"] and "does not try to get past" in v["reason"]
    assert access_verdict({"access": {"blocked": False}}, {"level": "ready"}) == {"level": "ready"}


@pytest.mark.browser
def test_a_login_page_address_that_answers_404_is_named_as_such():
    """Pilot 3 Toolshop: the credential pointed at /auth/login (a 404); the message was 'Locator.fill: Timeout'."""
    import asyncio

    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse
    from playwright.async_api import async_playwright

    from app.services.execution.browser import AuthConfig, perform_form_login
    from tests.sites.harness import serve

    app = FastAPI()

    @app.get("/auth/login", response_class=HTMLResponse)
    def gone():
        return HTMLResponse("<html><body><h1>404 Not Found</h1></body></html>", status_code=404)

    async def main(base):
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            p = await b.new_page()
            r = await perform_form_login(p, AuthConfig(auth_type="form_login", username="u", password="pw-123456",
                                                       login_url=base + "/auth/login"), timeout_ms=5000)
            await b.close()
            return r

    with serve(app) as base:
        ok, msg = asyncio.run(main(base))
    assert not ok and "answers HTTP 404" in msg


@pytest.mark.browser
def test_a_login_that_redirects_by_script_right_after_submit_succeeds():
    """Release bar (hotel site): the address reached /mypage while the page settled; waiting for a further navigation
    timed out and the run was declared not valid although the login had worked."""
    import asyncio

    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse
    from playwright.async_api import async_playwright

    from app.services.execution.browser import AuthConfig, perform_form_login
    from tests.sites.harness import serve

    app = FastAPI()

    @app.get("/login.html", response_class=HTMLResponse)
    def login():
        return """<html><body><form id="f"><input type="email" id="email"><input type="password" id="password">
        <button type="submit" id="go">Login</button></form>
        <script>document.getElementById('f').onsubmit = (e) => { e.preventDefault(); location.href = '/mypage.html'; };</script>
        </body></html>"""

    @app.get("/mypage.html", response_class=HTMLResponse)
    def mypage():
        return "<html><body><h1>My page</h1></body></html>"

    async def main(base):
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            p = await b.new_page()
            r = await perform_form_login(p, AuthConfig(auth_type="form_login", username="a@b.test", password="pw-123456",
                                                       login_url=base + "/login.html", success_url_contains="mypage"),
                                         timeout_ms=8000)
            await b.close()
            return r

    with serve(app) as base:
        ok, msg = asyncio.run(main(base))
    assert ok, msg


def test_a_login_block_with_a_plain_button_and_no_form_works():
    """Release bar round 2, site 1 (practicetestautomation): the login button is a <button> with a script handler and no
    form, so Enter does nothing; the page also has a newsletter form whose fields and button come first."""
    import asyncio

    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse
    from playwright.async_api import async_playwright

    from app.services.execution.browser import AuthConfig, perform_form_login
    from tests.sites.harness import serve

    app = FastAPI()

    @app.get("/login/", response_class=HTMLResponse)
    def login():
        return """<html><body>
        <header><form action="/subscribed" method="get"><input type="email" name="email" placeholder="Your email">
          <button type="submit">Subscribe</button></form></header>
        <section id="login"><h2>Test login</h2>
          <div><label for="username">Username</label><input type="text" name="username" id="username"></div>
          <div><label for="password">Password</label><input type="password" name="password" id="password">
               <button class="eye" aria-label="Show password" onclick="password.type='text'"></button></div>
          <button id="submit" class="btn">Submit</button></section>
        <script>document.getElementById('submit').onclick = () => {
          if (username.value === 'student' && password.value === 'pw-123456') location.href = '/logged-in/'; };</script>
        </body></html>"""

    @app.get("/logged-in/", response_class=HTMLResponse)
    def done():
        return "<html><body><h1>Logged in</h1></body></html>"

    @app.get("/subscribed", response_class=HTMLResponse)
    def subscribed():
        return "<html><body><h1>Thanks for subscribing</h1></body></html>"

    async def main(base):
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            p = await b.new_page()
            r = await perform_form_login(p, AuthConfig(auth_type="form_login", username="student", password="pw-123456",
                                                       login_url=base + "/login/", success_url_contains="logged-in"),
                                         timeout_ms=8000)
            await b.close()
            return r

    with serve(app) as base:
        ok, msg = asyncio.run(main(base))
    assert ok, msg


def test_read_only_demo_login_boxes_above_the_form_are_not_typed_into():
    """Release bar round 2, site 2 (CURA): the page shows the demo login in read-only text boxes before the real fields;
    the first text box was filled and the login timed out."""
    import asyncio

    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse
    from playwright.async_api import async_playwright

    from app.services.execution.browser import AuthConfig, perform_form_login
    from tests.sites.harness import serve

    app = FastAPI()

    @app.get("/profile", response_class=HTMLResponse)
    def login():
        return """<html><body><form action="/login" method="get"><p>Demo account</p>
        <input type="text" value="John Doe" readonly><input type="text" value="secret-demo" readonly>
        <input type="text" id="txt-username" name="username"><input type="password" id="txt-password" name="password">
        <button type="submit">Login</button></form></body></html>"""

    @app.get("/login", response_class=HTMLResponse)
    def do_login(username: str = "", password: str = ""):
        ok = username == "John Doe" and password == "secret-demo"
        return f"<html><body><script>location.href = '{'/home#appointment' if ok else '/profile'}';</script></body></html>"

    @app.get("/home", response_class=HTMLResponse)
    def home():
        return "<html><body><h1>Make appointment</h1></body></html>"

    async def main(base):
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            p = await b.new_page()
            r = await perform_form_login(p, AuthConfig(auth_type="form_login", username="John Doe", password="secret-demo",
                                                       login_url=base + "/profile", success_url_contains="appointment"),
                                         timeout_ms=8000)
            await b.close()
            return r

    with serve(app) as base:
        ok, msg = asyncio.run(main(base))
    assert ok, msg
