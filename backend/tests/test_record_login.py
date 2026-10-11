"""Record login (client delivery, part 1): a person signs in once in a live browser; the session and the steps are kept,
health-checked before and during runs, renewed by replaying the steps (no AI), and a run without a valid session is not
scored."""
import asyncio

import pytest
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from tests.sites.harness import serve
from tests.test_integration import db_ready  # noqa: F401  (the test database, for the API check)

pytestmark = pytest.mark.browser

PASSWORD = {"value": "s3cret-Pass!"}
SESSIONS: set[str] = set()


def _site() -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None)

    @app.get("/", response_class=HTMLResponse)
    def home():
        return """<html><head><title>Shop</title></head><body><header><form action="/search"><input name="q"
          placeholder="Search"><button>Search</button></form></header><h1>Shop</h1><a href="/login">Sign in</a></body></html>"""

    @app.get("/login", response_class=HTMLResponse)
    def login():
        return """<html><head><title>Sign in</title></head><body><h1>Sign in</h1>
          <div class="box"><label for="user">User</label><input id="user" name="user">
          <label for="pw">Password</label><input id="pw" name="pw" type="password">
          <button id="go" type="button" onclick="document.getElementById('f').submit()">Sign in</button></div>
          <form id="f" method="post" action="/auth" style="display:none"></form>
          <script>document.getElementById('f').addEventListener('submit', () => {});
            document.getElementById('go').onclick = () => { const f = document.getElementById('f');
              f.innerHTML = '<input name="user" value="' + document.getElementById('user').value + '">' +
                            '<input name="pw" value="' + document.getElementById('pw').value + '">'; f.submit(); };</script>
          </body></html>"""

    @app.post("/auth")
    def auth(user: str = Form(""), pw: str = Form("")):
        if user == "jane" and pw == PASSWORD["value"]:
            sid = f"s{len(SESSIONS) + 1}-{id(object())}"
            SESSIONS.add(sid)
            r = RedirectResponse("/account", status_code=303)
            r.set_cookie("sid", sid)
            return r
        return RedirectResponse("/login", status_code=303)

    @app.get("/account", response_class=HTMLResponse)
    def account(request: Request):
        if request.cookies.get("sid") not in SESSIONS:
            return RedirectResponse("/login")
        return """<html><head><title>Account</title></head><body><h1>Your account</h1><p>Orders: 3</p>
          <a href="/logout">Log out</a></body></html>"""

    return app


async def _center(page, sel):
    box = await page.locator(sel).bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


async def _record(base):
    from app.services.login_recording import Recording
    from app.services.scope import Scope

    rec = Recording(id="r1", org_id="o", project_id="p", environment_id="e", user_id="u", start_url=base + "/login",
                    scope=Scope(["127.0.0.1"], allow_private=True))
    await rec.start()
    try:
        assert (await rec.frame())[:2] == b"\xff\xd8"  # the dashboard is sent JPEG frames
        for sel, text in (("#user", "jane"), ("#pw", PASSWORD["value"])):
            x, y = await _center(rec.page, sel)
            await rec.act({"type": "click", "x": x, "y": y})
            await rec.act({"type": "type", "text": text})
        x, y = await _center(rec.page, "#go")
        await rec.act({"type": "click", "x": x, "y": y})
        await rec.page.wait_for_url("**/account")
        with pytest.raises(ValueError):
            await rec.act({"type": "goto", "url": "https://elsewhere.test/"})  # outside the scope
        return await rec.finish()
    finally:
        await rec.close()


def test_a_recorded_login_is_kept_checked_and_renewed_without_ai():
    from playwright.async_api import async_playwright

    from app.services.execution.browser import launch_browser
    from app.services.login_recording import public_steps, replay_login, session_ok
    from app.services.scope import Scope

    async def main(base):
        recorded = await _record(base)
        steps = recorded["steps"]
        assert [s["action"] for s in steps] == ["fill", "fill", "click"], steps
        assert steps[1]["secret"] and not steps[0]["secret"] and steps[1]["value"] == PASSWORD["value"]
        assert all(s.get("value") in (None, "•••") for s in public_steps(steps))  # nothing typed is shown
        assert recorded["check"]["url"].endswith("/account") and recorded["check"]["logout_seen"]
        scope = Scope(["127.0.0.1"], allow_private=True)
        async with async_playwright() as pw:
            b = await launch_browser(pw, "chromium")
            ok, _ = await session_ok(b, recorded["storage_state"], recorded["check"], scope)
            assert ok
            SESSIONS.clear()  # the site ends every session
            ok, why = await session_ok(b, recorded["storage_state"], recorded["check"], scope)
            assert not ok and "login page" in why
            state, problem = await replay_login(b, recorded, scope)  # the recorded steps, replayed exactly
            assert state and not problem
            assert (await session_ok(b, state, recorded["check"], scope))[0]
            PASSWORD["value"] = "changed-Pass!"  # the account's password changed: replay cannot work
            SESSIONS.clear()
            state, problem = await replay_login(b, recorded, scope)
            assert state is None and "login page" in problem
            PASSWORD["value"] = "s3cret-Pass!"
            await b.close()

    with serve(_site()) as base:
        asyncio.run(main(base))


def test_a_run_renews_an_ended_session_and_a_lost_one_makes_the_run_not_valid():
    from app.services.execution.adapter import ExecutableTest, ExecutionContext, ExecutionSettings
    from app.services.execution.browser import AuthConfig
    from app.services.execution.playwright_adapter import PlaywrightAdapter
    from app.services.reports.insights import run_validity
    from app.services.scope import Scope

    def t(key):
        steps = [{"action": "goto", "value": "/account"}, {"action": "assert_text", "value": "Orders: 3"}]
        return ExecutableTest(key, key, key, 1, "Account shows orders", "functional", "P2", steps, {}, "x", "/account",
                              True, False)

    async def go(base, recorded, state):
        results = []

        async def ev(*a):
            return {"artifact_id": "x", "kind": a[2]}

        async def sink(test, raw):
            results.append(raw)

        ctx = ExecutionContext("r", "RUN-T", base, Scope(["127.0.0.1"], allow_private=True),
                               ExecutionSettings(retries=0, workers=1, session_spacing_ms=0, trace_on_failure=False,
                                                 confirm_failures=False),
                               ev, sink, lambda: False, auth=AuthConfig(auth_type="recorded", recorded=recorded),
                               auth_storage_state=state)
        await PlaywrightAdapter().execute([t("A"), t("B")], ctx)
        return ctx, {r["test_id"]: r["status"] for r in results if r["is_final"]}

    with serve(_site()) as base:
        recorded = asyncio.run(_record(base))
        SESSIONS.clear()  # ended before the run's tests used it
        ctx, by = asyncio.run(go(base, recorded, recorded["storage_state"]))
        assert by == {"A": "PASSED", "B": "PASSED"}, by
        assert [e["event"] for e in ctx.session_log] == ["renewed"] and not ctx.session_lost
        PASSWORD["value"] = "changed-Pass!"
        SESSIONS.clear()
        try:
            ctx, by = asyncio.run(go(base, recorded, recorded["storage_state"]))
        finally:
            PASSWORD["value"] = "s3cret-Pass!"
        assert ctx.session_lost and set(by.values()) == {"BLOCKED"}, by
    lost = {"status": "lost", "reason": ctx.auth_error}
    assert any("lost during the run" in r for r in run_validity([], {"pages": [{"route": "/"}]}, lost))
    assert any("not valid before the run" in r for r in run_validity([], {"pages": [{"route": "/"}]},
                                                                     {"status": "failed", "reason": "expired"}))


def test_only_secret_steps_of_a_recording_are_scrubbed():
    from app.core.redaction import redact_text, secret_registry
    from app.services.secrets import _register_values

    rec = {"start_url": "https://shop.test/login", "check": {"url": "https://shop.test/account"},
           "steps": [{"action": "fill", "selectors": ["#user"], "value": "jane", "secret": False},
                     {"action": "fill", "selectors": ["#pw"], "value": "Zx9-recorded-pw", "secret": True}],
           "storage_state": {"cookies": []}}
    _register_values({"recorded": rec})
    try:
        out = redact_text("https://shop.test/account #user #pw jane typed Zx9-recorded-pw")
        assert "https://shop.test/account" in out and "#user" in out and "jane" in out
        assert "Zx9-recorded-pw" not in out
    finally:
        secret_registry.unregister("Zx9-recorded-pw")


def test_the_dashboard_records_a_login_through_the_api(db_ready, monkeypatch):
    """The endpoints the dashboard uses: start, frames, clicks and typing, save; then 'Test login' checks the session."""
    from fastapi.testclient import TestClient

    from app.core.config import settings
    from app.main import app
    from tests.test_integration import make_project, signup

    monkeypatch.setattr(settings, "allow_private_network_targets", True)
    site = _site()

    @site.get("/fixed-login", response_class=HTMLResponse)
    def fixed_login():  # fields at known places, so clicks on the "picture" can be given as coordinates
        return """<html><body style="margin:0"><input id="user" style="position:absolute;left:10px;top:10px;width:200px;height:30px">
          <input id="pw" type="password" style="position:absolute;left:10px;top:60px;width:200px;height:30px">
          <button id="go" style="position:absolute;left:10px;top:110px;width:100px;height:30px">Sign in</button>
          <script>document.getElementById('go').onclick = () => { const f = document.createElement('form');
            f.method = 'post'; f.action = '/auth'; f.innerHTML = '<input name="user" value="' + user.value + '"><input name="pw" value="'
            + pw.value + '">'; document.body.appendChild(f); f.submit(); };</script></body></html>"""

    with serve(site) as base, TestClient(app) as client:
        h, _ = signup(client)
        pid, target, env = make_project(client, h, url=base + "/")
        r = client.post(f"/api/v1/targets/{target['id']}/authorize", headers=h,
                        json={"confirm": True, "statement": "I own this application and authorize testing."})
        assert r.status_code == 200, r.text
        r = client.post(f"/api/v1/projects/{pid}/login-recordings", headers=h, json={"start_url": base + "/fixed-login"})
        assert r.status_code == 201, r.text
        rid = r.json()["id"]
        f = client.get(f"/api/v1/login-recordings/{rid}/frame", headers=h)
        assert f.status_code == 200 and f.headers["content-type"] == "image/jpeg" and "/fixed-login" in f.headers["x-page-url"]
        for x, y, text in ((50, 25, "jane"), (50, 75, PASSWORD["value"])):
            assert client.post(f"/api/v1/login-recordings/{rid}/input", headers=h, json={"type": "click", "x": x, "y": y}).status_code == 204
            assert client.post(f"/api/v1/login-recordings/{rid}/input", headers=h, json={"type": "type", "text": text}).status_code == 204
        early = client.post(f"/api/v1/login-recordings/{rid}/save", headers=h, json={"name": "Jane"})
        assert early.status_code == 422 and "password" in early.json()["detail"]  # not signed in yet
        assert client.post(f"/api/v1/login-recordings/{rid}/input", headers=h, json={"type": "click", "x": 40, "y": 125}).status_code == 204
        import time as _t
        for _ in range(20):
            if client.get(f"/api/v1/login-recordings/{rid}/frame", headers=h).headers["x-page-url"].endswith("/account"):
                break
            _t.sleep(0.3)
        r = client.post(f"/api/v1/login-recordings/{rid}/save", headers=h, json={"name": "Jane"})
        assert r.status_code == 200, r.text
        assert [s["action"] for s in r.json()["steps"]] == ["fill", "fill", "click"]
        assert client.get(f"/api/v1/login-recordings/{rid}/frame", headers=h).status_code == 404  # closed after saving
        creds = client.get(f"/api/v1/projects/{pid}/credentials", headers=h).json()
        assert creds[0]["auth_type"] == "recorded" and PASSWORD["value"] not in str(creds)
        envs = client.get(f"/api/v1/projects/{pid}/environments", headers=h).json()
        assert envs[0]["credential_id"] == creds[0]["id"]
        t = client.post(f"/api/v1/credentials/{creds[0]['id']}/test", headers=h).json()
        assert t["ok"], t


def test_a_login_chosen_from_a_dropdown_can_be_recorded_and_replayed():
    """Proof site XYZ Bank: the customer is chosen from a dropdown; the browser's own option list never appears in the
    streamed picture, so a click on a dropdown returns its options and the choice is sent back."""
    from playwright.async_api import async_playwright

    from app.services.execution.browser import launch_browser
    from app.services.login_recording import Recording, replay_login, session_ok
    from app.services.scope import Scope

    app = FastAPI(docs_url=None, redoc_url=None)

    @app.get("/bank", response_class=HTMLResponse)
    def bank():
        return """<html><body style="margin:0"><div id="app"></div><script>
          const draw = () => { const who = localStorage.who;
            document.getElementById('app').innerHTML = who && location.hash === '#/account'
              ? '<h1>Welcome ' + who + '</h1><button>Logout</button>'
              : '<select id="who" style="position:absolute;left:10px;top:10px;width:200px;height:30px"><option value="">---Your Name---</option>'
                + '<option value="1">Hermoine Granger</option><option value="2">Harry Potter</option></select>'
                + '<button id="login" style="position:absolute;left:10px;top:60px;width:100px;height:30px">Login</button>';
            const b = document.getElementById('login');
            if (b) b.onclick = () => { const s = document.getElementById('who');
              if (s.value) { localStorage.who = s.options[s.selectedIndex].text; location.hash = '#/account'; } }; };
          window.onhashchange = draw; draw();</script></body></html>"""

    async def main(base):
        scope = Scope(["127.0.0.1"], allow_private=True)
        rec = Recording(id="r2", org_id="o", project_id="p", environment_id="e", user_id="u", start_url=base + "/bank",
                        scope=scope)
        await rec.start()
        try:
            out = await rec.act({"type": "click", "x": 50, "y": 25})
            assert [o["label"] for o in out["select"]["options"]][-1] == "Harry Potter"
            await rec.act({"type": "select", "x": 50, "y": 25, "value": "2"})
            await rec.act({"type": "click", "x": 40, "y": 75})
            await rec.page.wait_for_function("location.hash === '#/account'")
            recorded = await rec.finish()
        finally:
            await rec.close()
        assert [s["action"] for s in recorded["steps"]] == ["select", "click"], recorded["steps"]
        assert recorded["check"]["url"].endswith("#/account")
        async with async_playwright() as pw:
            b = await launch_browser(pw, "chromium")
            assert not (await session_ok(b, {"cookies": [], "origins": [{"origin": base, "localStorage": []}]},
                                         recorded["check"], scope))[0]  # signed out: sent back to the chooser
            state, problem = await replay_login(b, recorded, scope)
            assert state and not problem
            await b.close()

    with serve(app) as base:
        asyncio.run(main(base))


def test_only_the_attempt_that_signed_in_is_kept():
    """Proof recordings: saucedemo had two empty Login clicks first; Rahul Shetty three tries; Toolshop a detour through
    registering an account. Replaying those would repeat the failures, or register a new account each time."""
    from app.services.login_recording import clean_steps

    L, R = "https://s.test/login", "https://s.test/register"

    def st(action, sel, url=L, value="", tag="input", type_="text", name=""):
        return {"action": action, "selectors": [sel], "value": value, "url": url, "tag": tag, "type": type_, "name": name}

    sauce = [st("click", "#go", tag="input", type_="submit"), st("click", "#go", tag="input", type_="submit"),
             st("fill", "#user", value="p"), st("fill", "#user", value="problem_user"),
             st("fill", "#pw", value="secret_sauce", type_="password"), st("click", "#go", tag="input", type_="submit")]
    assert [(s["action"], s["selectors"][0], s["value"]) for s in clean_steps(sauce)] == [
        ("fill", "#user", "problem_user"), ("fill", "#pw", "secret_sauce"), ("click", "#go", "")]
    tries = [st("fill", "#user", value="rahul"), st("fill", "#pw", value="bad", type_="password"),
             st("click", "label.terms", tag="label"), st("check", "#terms", type_="checkbox"),
             st("click", "#in", type_="submit"), st("fill", "#pw", value="learning", type_="password"),
             st("click", "#in", type_="submit")]
    kept = clean_steps(tries)
    assert [(s["action"], s["selectors"][0]) for s in kept] == [("fill", "#user"), ("check", "#terms"), ("fill", "#pw"),
                                                                ("click", "#in")]
    assert kept[2]["value"] == "learning"
    detour = [st("click", "#register", tag="a", name="Register your account"), st("fill", "#first", url=R, value="Ann"),
              st("click", "#reg", url=R, tag="button", type_="submit", name="Register"),
              st("fill", "#email", value="a@b.test"), st("fill", "#pw", value="pw-123456", type_="password"),
              st("click", "#login", type_="submit", name="Login")]
    assert [s["selectors"][0] for s in clean_steps(detour)] == ["#email", "#pw", "#login"]
    assert clean_steps(detour)[0]["url"] == L  # the replay starts on the page where the final attempt began


def test_a_session_kept_in_session_storage_is_saved_and_restored():
    """Proof site Toolshop keeps its sign-in token in sessionStorage, which a browser session does not carry: the saved
    session never worked and every check signed in again."""
    from playwright.async_api import async_playwright

    from app.services.execution.browser import launch_browser
    from app.services.login_recording import Recording, session_ok
    from app.services.scope import Scope

    app = FastAPI(docs_url=None, redoc_url=None)

    @app.get("/app", response_class=HTMLResponse)
    def spa():
        return """<html><body style="margin:0"><div id="v"></div><script>
          const draw = () => { const t = sessionStorage.getItem('token');
            if (t && location.hash === '#/account') { v.innerHTML = '<h1>My account</h1><a href="#/out">Sign out</a>'; return; }
            v.innerHTML = '<input id="e" style="position:absolute;left:10px;top:10px;width:200px;height:30px">'
              + '<input id="p" type="password" style="position:absolute;left:10px;top:60px;width:200px;height:30px">'
              + '<button id="go" style="position:absolute;left:10px;top:110px;width:100px;height:30px">Login</button>';
            go.onclick = () => { if (p.value === 'welcome01') { sessionStorage.setItem('token', 'tok-' + e.value); location.hash = '#/account'; } }; };
          window.onhashchange = draw; draw();</script></body></html>"""

    async def main(base):
        scope = Scope(["127.0.0.1"], allow_private=True)
        rec = Recording(id="r3", org_id="o", project_id="p", environment_id="e", user_id="u", start_url=base + "/app",
                        scope=scope)
        await rec.start()
        try:
            for x, y, text in ((50, 25, "customer"), (50, 75, "welcome01")):
                await rec.act({"type": "click", "x": x, "y": y})
                await rec.act({"type": "type", "text": text})
            await rec.act({"type": "click", "x": 40, "y": 125})
            await rec.page.wait_for_function("location.hash === '#/account'")
            recorded = await rec.finish()
        finally:
            await rec.close()
        assert recorded["storage_state"]["session_storage"][base]["token"] == "tok-customer"
        async with async_playwright() as pw:
            b = await launch_browser(pw, "chromium")
            ok, why = await session_ok(b, recorded["storage_state"], recorded["check"], scope)
            await b.close()
        assert ok, why

    with serve(app) as base:
        asyncio.run(main(base))


def test_a_sign_in_kept_only_in_the_open_page_is_recognised():
    """Proof run 4 (QA Practice): the shop keeps the sign-in only in the open page; a saved session cannot carry it, so
    the signed-in area cannot be visited page by page. It is detected and reported, not silently tested signed out."""
    from app.services.login_recording import Recording, ensure_session
    from app.services.scope import Scope

    app = FastAPI(docs_url=None, redoc_url=None)

    @app.get("/shop", response_class=HTMLResponse)
    def shop():
        return """<html><body style="margin:0"><div id="v"></div><script>
          let signedIn = false;  // in the page only: no cookie, no storage
          const draw = () => { if (signedIn && location.hash === '#/shop') { v.innerHTML = '<h1>Shop</h1><a href="#/out">Log out</a>'; return; }
            v.innerHTML = '<input id="e" style="position:absolute;left:10px;top:10px;width:200px;height:30px">'
              + '<input id="p" type="password" style="position:absolute;left:10px;top:60px;width:200px;height:30px">'
              + '<button id="go" style="position:absolute;left:10px;top:110px;width:100px;height:30px">Login</button>';
            go.onclick = () => { if (p.value === 'admin123') { signedIn = true; location.hash = '#/shop'; } }; };
          window.onhashchange = draw; draw();</script></body></html>"""

    async def main(base):
        scope = Scope(["127.0.0.1"], allow_private=True)
        rec = Recording(id="r4", org_id="o", project_id="p", environment_id="e", user_id="u", start_url=base + "/shop",
                        scope=scope)
        await rec.start()
        try:
            for x, y, text in ((50, 25, "admin@admin.com"), (50, 75, "admin123")):
                await rec.act({"type": "click", "x": x, "y": y})
                await rec.act({"type": "type", "text": text})
            await rec.act({"type": "click", "x": 40, "y": 125})
            await rec.page.wait_for_function("location.hash === '#/shop'")
            recorded = await rec.finish()
        finally:
            await rec.close()
        state, how, problem = await ensure_session(recorded, recorded["storage_state"], scope)
        assert how == "renewed" and not problem and state.get("_memory_only") is True

    with serve(app) as base:
        asyncio.run(main(base))


def test_a_site_that_keeps_the_sign_in_in_the_page_is_explored_and_tested_signed_in():
    """Proof runs 4-5 (QA Practice, XYZ Bank): the sign-in lives only in the open page. Discovery signs in inside its
    page and moves between the in-page addresses without reloading; each signed-in test signs in in its own page."""
    from app.services.discovery.crawler import Crawler, DiscoveryConfig
    from app.services.execution.adapter import ExecutableTest, ExecutionContext, ExecutionSettings
    from app.services.execution.browser import AuthConfig
    from app.services.execution.playwright_adapter import PlaywrightAdapter
    from app.services.scope import Scope

    app = FastAPI(docs_url=None, redoc_url=None)

    @app.get("/bank", response_class=HTMLResponse)
    def bank():
        return """<html><head><title>Bank</title></head><body><div id="v"></div><script>
          let who = null;  // in the page only
          const draw = () => { const h = location.hash;
            if (who && h === '#/account') { v.innerHTML = '<h1>Welcome ' + who + '</h1><p>Balance: 100</p><a href="#/transactions">Transactions</a> <a href="#/login">Logout</a>'; return; }
            if (who && h === '#/transactions') { v.innerHTML = '<h1>Transactions</h1><p>Deposit 100</p><a href="#/account">Back</a> <a href="#/login">Logout</a>'; return; }
            v.innerHTML = '<h1>Login</h1><select id="who"><option value="">--</option><option value="h">Harry Potter</option></select><button id="go">Login</button>';
            go.onclick = () => { if (who_.value) {} }; };
          window.onhashchange = draw; draw();
          document.addEventListener('click', (e) => { if (e.target.id === 'go') { const s = document.getElementById('who');
            if (s.value) { who = s.options[s.selectedIndex].text; location.hash = '#/account'; } } });</script></body></html>"""

    with serve(app) as base:
        recorded = {"start_url": base + "/bank#/login",
                    "steps": [{"action": "select", "selectors": ["#who"], "value": "h", "name": "who"},
                              {"action": "click", "selectors": ["#go"], "name": "Login"}],
                    "check": {"url": base + "/bank#/account", "login_url": base + "/bank#/login", "logout_seen": True},
                    "memory_only": True}
        state = {"cookies": [], "origins": [], "_memory_only": True}
        auth = AuthConfig(auth_type="recorded", storage_state=state, recorded=recorded)
        cfg = DiscoveryConfig(start_url=base + "/bank#/login", allowed_domains=["127.0.0.1"], max_pages=10,
                              capture_screenshots=False, explore_interactions=False, use_sitemap=False,
                              respect_robots=False, auth=auth)
        m = asyncio.run(Crawler(cfg).run())
        signed = {p["route"]: p.get("requires_auth") for p in m["pages"] if p.get("discovered_in") == "authenticated"}
        assert m["authentication"]["status"] == "authenticated", m["authentication"]
        assert signed.get("/bank#/transactions") is True, [(p["route"], p.get("auth_check"), p.get("headings"), p.get("visible_text"))
                                                             for p in m["pages"]]

        steps = [{"action": "goto", "value": "/bank#/transactions"}, {"action": "assert_text", "value": "Deposit 100"}]
        test = ExecutableTest("T", "T", "T", 1, "Transactions list a deposit", "functional", "P2", steps, {}, "x",
                              "/bank#/transactions", True, False)
        results = []

        async def ev(*a):
            return {"artifact_id": "x", "kind": a[2]}

        async def sink(t, raw):
            results.append(raw)

        ctx = ExecutionContext("r", "RUN-T", base, Scope(["127.0.0.1"], allow_private=True),
                               ExecutionSettings(retries=0, workers=1, session_spacing_ms=0, trace_on_failure=False,
                                                 confirm_failures=False),
                               ev, sink, lambda: False, auth=AuthConfig(auth_type="recorded", recorded=recorded),
                               auth_storage_state=state)
        asyncio.run(PlaywrightAdapter().execute([test], ctx))
    final = next(r for r in results if r["is_final"])
    assert final["status"] == "PASSED" and not (final.get("environment") or {}).get("verification"), final.get("error_message")


def test_a_shop_that_appears_at_the_login_address_is_explored_and_tested_signed_in():
    """Final goal, part C (QA Practice): after signing in, the shop is drawn at the login's own address and the sign-in
    lives only in the open page. Opening that address again must not load it again (that would sign out): discovery
    maps the shop, marks it as needing the login, leaves public pages public, and a test and its independent re-check
    both run signed in."""
    from app.services.discovery.crawler import Crawler, DiscoveryConfig
    from app.services.execution.adapter import ExecutableTest, ExecutionContext, ExecutionSettings
    from app.services.execution.browser import AuthConfig
    from app.services.execution.playwright_adapter import PlaywrightAdapter
    from app.services.scope import Scope

    app = FastAPI(docs_url=None, redoc_url=None)

    @app.get("/auth", response_class=HTMLResponse)
    def auth_page():
        return """<html lang="en"><head><title>Practice</title></head><body><a href="/about">About</a><div id="v"></div><script>
          const v = document.getElementById('v');
          v.innerHTML = '<h2>Login</h2><input id="e" aria-label="Email"><input id="p" type="password" aria-label="Password"><button id="go">Submit</button>';
          document.getElementById('go').onclick = () => { if (document.getElementById('p').value === 'admin123') {
            v.innerHTML = '<h2>Shopping cart</h2><p>Phone 100</p><p>Total: 100</p><button id="buy">Checkout</button> <a href="#" id="out">Log out</a>'; } };
          </script></body></html>"""

    @app.get("/about", response_class=HTMLResponse)
    def about():
        return "<html lang='en'><head><title>About</title></head><body><h1>About us</h1><a href='/auth'>Shop</a></body></html>"

    with serve(app) as base:
        recorded = {"start_url": base + "/auth",
                    "steps": [{"action": "fill", "selectors": ["#e"], "value": "admin@admin.com", "name": "Email"},
                              {"action": "fill", "selectors": ["#p"], "value": "admin123", "name": "Password", "secret": True},
                              {"action": "click", "selectors": ["#go"], "name": "Submit"}],
                    "check": {"url": base + "/auth", "login_url": base + "/auth", "logout_seen": True}, "memory_only": True}
        state = {"cookies": [], "origins": [], "_memory_only": True}
        auth = AuthConfig(auth_type="recorded", storage_state=state, recorded=recorded)
        cfg = DiscoveryConfig(start_url=base + "/auth", allowed_domains=["127.0.0.1"], max_pages=10, capture_screenshots=False,
                              use_sitemap=False, respect_robots=False, auth=auth)
        m = asyncio.run(Crawler(cfg).run())
        by = {p["route"]: p for p in m["pages"]}
        assert m["authentication"]["status"] == "authenticated", m["authentication"]
        shop = by["/auth"]
        assert shop["requires_auth"] is True and "shopping cart" in (shop.get("visible_text") or "").lower(), \
            (shop.get("auth_check"), shop.get("visible_text"))
        assert by["/about"]["requires_auth"] is False, by["/about"].get("auth_check")

        ok = ExecutableTest("T1", "T1", "T1", 1, "The cart shows its total", "functional", "P2",
                            [{"action": "goto", "value": "/auth"}, {"action": "assert_text", "value": "Total: 100"}], {}, "x",
                            "/auth", True, False)
        bad = ExecutableTest("T2", "T2", "T2", 1, "The cart shows a discount", "functional", "P2",
                             [{"action": "goto", "value": "/auth"}, {"action": "assert_text", "value": "Discount: 10"}], {}, "x",
                             "/auth", True, False)
        results = []

        async def ev(*a):
            return {"artifact_id": "x", "kind": a[2]}

        async def sink(t, raw):
            results.append({**raw, "test_key": t.test_key})

        ctx = ExecutionContext("r", "RUN-T", base, Scope(["127.0.0.1"], allow_private=True),
                               ExecutionSettings(retries=0, workers=1, session_spacing_ms=0, trace_on_failure=False),
                               ev, sink, lambda: False, auth=AuthConfig(auth_type="recorded", recorded=recorded),
                               auth_storage_state=state)
        asyncio.run(PlaywrightAdapter().execute([ok, bad], ctx))
    final = {r["test_key"]: r for r in results if r["is_final"]}
    assert final["T1"]["status"] == "PASSED" and not final["T1"].get("ended_on_login"), final["T1"].get("error_message")
    assert "Total: 100" in str(final["T1"]["environment"]["evidence"])
    # The failure is re-checked signed in too: the text really is missing from the shop (not from a login page).
    v = (final["T2"].get("environment") or {}).get("verification") or {}
    assert v, {k: final["T2"].get(k) for k in ("status", "error_type", "error_message", "failure_kind", "url", "ended_on_login")}
    assert final["T2"]["status"] == "FAILED" and v["independent"] == "agreed", v


def test_report_says_plainly_when_signed_in_areas_were_not_tested():
    """Final goal, item 6."""
    from app.services.reports.builder import signed_in_summary

    page = {"route": "/account", "requires_auth": True}
    amap = {"authentication": {"status": "authenticated"}, "pages": [page, {"route": "/"}]}
    row = {"requires_auth": True, "bucket": "passed"}
    assert signed_in_summary({"pages": [{"route": "/"}]}, [], None) == {"status": "none", "text": ""}
    good = signed_in_summary(amap, [row, {"requires_auth": False, "bucket": "passed"}], {"status": "ok"})
    assert good["status"] == "tested" and good["text"].startswith("Signed-in areas tested: 1 test(s)")
    cases = [
        (amap, [row], {"status": "failed", "reason": "the recorded login no longer works"}, "not valid before the run"),
        (amap, [row], {"status": "lost", "reason": "it ended"}, "lost during the run"),
        ({"authentication": {"status": "failed", "reason": "wrong password"}, "pages": []}, [], None, "wrong password"),
        ({"authentication": {"status": "authenticated"}, "pages": [{"route": "/"}]}, [], {"status": "ok"}, "no page that needs the login"),
        (amap, [], {"status": "ok"}, "no test for them was run"),
        (amap, [{"requires_auth": True, "bucket": "not_checked",
                 "verification": {"reason": "the test was meant for a signed-in page but ended on a login page"}}],
         {"status": "ok"}, "could sign in"),
        (amap, [{"requires_auth": True, "bucket": "blocked", "error_message": "Authentication precondition failed"}],
         {"status": "ok"}, "could sign in"),
    ]
    for m, rows, session, why in cases:
        out = signed_in_summary(m, rows, session)
        assert out["status"] == "not_tested" and out["text"].startswith("Signed-in areas not tested: ") and why in out["text"], out


def test_a_login_picked_from_custom_dropdowns_is_recorded_and_replayed():
    """Final round 1 (bstackdemo): the name and password are picked from styled dropdowns made of plain <div>s. Clicks
    on them were not recorded at all; and when the entry was typed and confirmed with Enter, the replay filled the
    field in one go, which offered a different entry first, so the replay never signed in."""
    from playwright.async_api import async_playwright

    from app.services.execution.browser import launch_browser
    from app.services.login_recording import Recording, replay_login
    from app.services.scope import Scope

    app = FastAPI(docs_url=None, redoc_url=None)

    @app.get("/signin", response_class=HTMLResponse)
    def signin():
        box = "position:absolute;left:10px;width:200px;height:30px"
        return f"""<html><body style="margin:0"><div id="app"></div><script>
          let who = '', pw = '', last = '', hl = '';
          const draw = () => {{
            if (localStorage.who && location.hash === '#/account') {{
              document.getElementById('app').innerHTML = '<h1>Welcome ' + localStorage.who + '</h1><button>Logout</button>'; return; }}
            document.getElementById('app').innerHTML =
              '<div id="ctl" style="{box};top:10px;border:1px solid #999">Select Username</div>'
              + '<div id="menu" style="display:none;position:absolute;left:10px;top:42px;width:200px;background:#eee">'
              + '<div class="o" style="height:30px">demouser</div><div class="o" style="height:30px">locked_user</div></div>'
              + '<input id="q" style="{box};top:120px" placeholder="Select Password">'
              + '<button id="login" style="{box};top:170px">Log in</button>';
            const menu = document.getElementById('menu'), ctl = document.getElementById('ctl'), q = document.getElementById('q');
            ctl.onmousedown = () => {{ menu.style.display = 'block'; }};
            menu.querySelectorAll('.o').forEach((o) => o.onclick = () => {{ who = o.innerText; ctl.innerText = who; menu.style.display = 'none'; }});
            // A search-as-you-type list: typed key by key the matching entry stays first; pasted in one go, "Create" is.
            q.oninput = () => {{ hl = (q.value.length - last.length > 1 || !'secret99'.startsWith(q.value)) ? 'create' : 'secret99'; last = q.value; }};
            q.onkeydown = (e) => {{ if (e.key === 'Enter') pw = hl === 'secret99' ? 'secret99' : 'created:' + q.value; }};
            document.getElementById('login').onclick = () => {{
              if (who === 'demouser' && pw === 'secret99') {{ localStorage.who = who; location.hash = '#/account'; }} }}; }};
          window.onhashchange = draw; draw();</script></body></html>"""

    async def main(base):
        scope = Scope(["127.0.0.1"], allow_private=True)
        rec = Recording(id="r5", org_id="o", project_id="p", environment_id="e", user_id="u", start_url=base + "/signin",
                        scope=scope)
        await rec.start()
        try:
            await rec.act({"type": "click", "x": 60, "y": 25})   # opens the styled list
            await rec.act({"type": "click", "x": 60, "y": 57})   # "demouser"
            await rec.act({"type": "click", "x": 60, "y": 135})
            await rec.act({"type": "type", "text": "secret99"})
            await rec.act({"type": "key", "key": "Enter"})
            await rec.act({"type": "click", "x": 60, "y": 185})
            await rec.page.wait_for_function("location.hash === '#/account'")
            recorded = await rec.finish()
        finally:
            await rec.close()
        steps = [(s["action"], bool(s.get("soft"))) for s in recorded["steps"]]
        assert steps == [("click", True), ("click", True), ("fill", False), ("press", False), ("click", False)], \
            [(s["action"], s["selectors"][0]) for s in recorded["steps"]]
        async with async_playwright() as pw:
            b = await launch_browser(pw, "chromium")
            state, problem = await replay_login(b, recorded, scope)
            assert state and not problem, problem
            await b.close()

    with serve(app) as base:
        asyncio.run(main(base))


def test_a_value_the_page_throws_away_while_starting_up_is_entered_again():
    """Final round 1 (bstackdemo): the sign-in page wires its fields a moment after it appears; what the replay had
    typed before that was thrown away, and the login was sent empty."""
    from playwright.async_api import async_playwright

    from app.services.execution.browser import launch_browser
    from app.services.login_recording import replay_login
    from app.services.scope import Scope

    app = FastAPI(docs_url=None, redoc_url=None)

    @app.get("/signin", response_class=HTMLResponse)
    def signin():
        return """<html><body><div id="app"><input id="user"><button id="go">Log in</button></div><script>
          const draw = () => { if (localStorage.who && location.hash === '#/in')
              document.getElementById('app').innerHTML = '<h1>Welcome</h1><button>Logout</button>'; };
          // the app "starts" 900 ms after the page appears and replaces the field with its own, empty one
          setTimeout(() => { if (location.hash === '#/in') return;
            document.getElementById('app').innerHTML = '<input id="user"><button id="go">Log in</button>';
            document.getElementById('go').onclick = () => { if (document.getElementById('user').value === 'jane') {
              localStorage.who = 'jane'; location.hash = '#/in'; } }; }, 900);
          window.onhashchange = draw; draw();</script></body></html>"""

    async def main(base):
        recorded = {"start_url": base + "/signin", "check": {"url": base + "/signin#/in", "login_url": base + "/signin",
                                                              "logout_seen": True},
                    "steps": [{"action": "fill", "selectors": ["#user"], "value": "jane", "name": "user"},
                              {"action": "click", "selectors": ["#go"], "name": "Log in"}]}
        async with async_playwright() as pw:
            b = await launch_browser(pw, "chromium")
            state, problem = await replay_login(b, recorded, Scope(["127.0.0.1"], allow_private=True))
            assert state and not problem, problem
            await b.close()

    with serve(app) as base:
        asyncio.run(main(base))
