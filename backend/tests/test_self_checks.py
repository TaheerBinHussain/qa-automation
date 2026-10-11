"""Self-checks: run validity, pass verification and independent confirmation (release bar, Part 1)."""
from app.services.execution.verification import failure_kind, unchecked_pass_reason
from app.services.reports.insights import run_validity
from app.services.reports.summary import DEFECT, NOT_CHECKED, PASSED, outcome_bucket

MAP = {"pages": [{"route": "/", "url": "https://x.test/", "page_kinds": ["home"]},
                 {"route": "/login", "url": "https://x.test/login", "page_kinds": ["login"]},
                 {"route": "/app", "url": "https://x.test/app", "page_kinds": ["dashboard"]}],
       "crawl": {"pages_found": 3}}


def _row(i, **kw):
    r = {"test_id": f"T{i}", "bucket": "passed", "category": "functional", "requires_auth": False,
         "url": f"https://x.test/p{i}", "target_url": f"/p{i}", "error_type": ""}
    return r | kw


def test_a_run_that_was_signed_out_is_not_valid():
    rows = [_row(i, requires_auth=True, url="https://x.test/login", target_url=f"/app/{i}") for i in range(4)]
    assert any("not signed in" in r for r in run_validity(rows, MAP))
    assert run_validity([_row(i) for i in range(6)], MAP) == []  # a normal run


def test_a_run_whose_tests_never_reached_their_pages_is_not_valid():
    rows = [_row(i, url="https://x.test/maintenance") for i in range(6)]
    assert any("did not reach their page" in r for r in run_validity(rows, MAP))


def test_failing_hosts_slow_networks_redaction_and_empty_discovery_make_a_run_not_valid():
    assert any("did not answer normally" in r for r in run_validity([_row(i, bucket="environment") for i in range(6)], MAP))
    assert any("too slow" in r for r in run_validity([_row(i, error_type="Timeout", bucket="needs_review")
                                                      for i in range(6)], MAP))
    assert any("redacted" in r for r in run_validity([_row(1, url="[REDACTED]/x")] + [_row(i) for i in range(2, 6)], MAP))
    session_ids = [_row(1, url="https://x.test/billpay.htm;jsessionid=[REDACTED]")] + [_row(i) for i in range(2, 6)]
    assert not any("redacted" in r for r in run_validity(session_ids, MAP))  # release bar: ParaBank
    assert any("no pages" in r for r in run_validity([_row(1)], {"pages": []}))
    blocked = {"pages": [], "access": {"blocked": True}}
    assert run_validity([], blocked) == []  # bot protection has its own "No verdict"


def test_a_pass_that_observed_nothing_is_not_checked():
    steps = [{"action": "goto", "value": "/"}, {"action": "audit_images"}]
    results = [{"status": "passed"}, {"status": "passed", "description": "Every image loads",
                                      "details": {"type": "images", "checks": {"total": 0}}}]
    assert "no images" in unchecked_pass_reason(steps, results, requires_auth=False, on_login_page=False)
    ok = [{"status": "passed"}, {"status": "passed", "details": {"checks": {"total": 3}}}]
    assert unchecked_pass_reason(steps, ok, requires_auth=False, on_login_page=False) == ""
    assert "login page" in unchecked_pass_reason(steps, ok, requires_auth=True, on_login_page=True)
    assert outcome_bucket({"status": "PASSED", "verification": {"pass_checked": False}}) == NOT_CHECKED
    assert outcome_bucket({"status": "PASSED"}) == PASSED


def test_a_defect_counts_only_when_an_independent_check_agrees():
    base = {"status": "FAILED", "ai": {"bucket": DEFECT}}
    assert outcome_bucket(base | {"verification": {"independent": "agreed"}}) == DEFECT
    # Final goal, part A: anything its verifier did not reproduce is a possible issue, listed apart and never scored.
    assert outcome_bucket(base | {"verification": {"independent": "disagreed"}}) == "possible_issue"
    assert outcome_bucket(base | {"verification": {"independent": "not_possible"}}) == "possible_issue"
    assert outcome_bucket(base) == "possible_issue"
    decided = base | {"verification": {"independent": "not_possible"}, "review": {"decision": "defect"}}
    assert outcome_bucket(decided) == DEFECT  # a person's decision stands


def test_each_failure_kind_has_its_second_way():
    links = {"steps": [{"details": {"type": "links", "broken": [{"href": "/x", "status": 404}]}}], "failed_step_index": 1}
    assert failure_kind(links)[0] == "links"
    assert failure_kind({"error_message": "1 uncaught first-party script error(s): boom"})[0] == "script"
    assert failure_kind({"error_message": "HTTP error observed: main document returned HTTP 500"})[0] == "document"
    assert failure_kind({"steps": [{"details": {"type": "accessibility"}}], "failed_step_index": 1})[0] == "audit"
    assert failure_kind({"error_message": "Expected page to contain 'Saved'"})[0] == "functional"


def test_a_pass_whose_checks_were_true_before_the_action_is_not_checked():
    """Release bar site 2 (books.toscrape): "Filter books by category" clicked Mystery and checked the page contains
    "Mystery", which is always in the menu: it passed whether or not the click worked."""
    import asyncio

    import pytest
    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse

    from app.services.execution.adapter import ExecutableTest, ExecutionContext, ExecutionSettings
    from app.services.execution.playwright_adapter import PlaywrightAdapter
    from app.services.scope import Scope
    from tests.sites.harness import serve

    pytest.importorskip("playwright")
    app = FastAPI()
    menu = '<nav><a href="/travel">Travel</a> <a id="m" href="/mystery">Mystery</a></nav>'

    @app.get("/travel", response_class=HTMLResponse)
    def travel():
        return f"<html><body>{menu}<h1>Travel</h1></body></html>"

    @app.get("/mystery", response_class=HTMLResponse)
    def mystery():
        return f"<html><body>{menu}<h1>Mystery</h1><p>12 results</p></body></html>"

    def t(key, expect):
        steps = [{"action": "goto", "value": "/travel"},
                 {"action": "click", "description": "Open Mystery", "locator": {"strategy": "css", "value": "#m"}},
                 {"action": "assert_text", "value": expect}]
        return ExecutableTest(key, key, key, 1, "Filter books by category", "functional", "P2", steps, {}, "x", "/travel",
                              False, False)

    results = []

    async def ev(*a):
        return {"artifact_id": "x", "kind": a[2]}

    async def sink(test, raw):
        results.append(raw)

    with serve(app) as base:
        ctx = ExecutionContext("r", "RUN-T", base, Scope(["127.0.0.1"], allow_private=True),
                               ExecutionSettings(retries=0, workers=2, session_spacing_ms=0, trace_on_failure=False),
                               ev, sink, lambda: False)
        asyncio.run(PlaywrightAdapter().execute([t("WEAK", "Mystery"), t("STRONG", "12 results")], ctx))
    by = {r["test_id"]: r for r in results if r["is_final"]}
    assert by["WEAK"]["status"] == "PASSED" and by["WEAK"]["environment"]["verification"]["pass_checked"] is False
    assert by["STRONG"]["status"] == "PASSED" and "verification" not in by["STRONG"]["environment"]


def test_a_run_whose_test_login_failed_is_not_valid():
    """Release bar site 4 (OrangeHRM): the login failed, only the login page was tested, and the run was scored."""
    m = dict(MAP, authentication={"status": "failed", "reason": "Login failed: Timeout 30000ms exceeded."})
    assert any("signing in with the test account failed" in r for r in run_validity([_row(i) for i in range(6)], m))


def _off_site_app():
    """A site on 127.0.0.1 whose links redirect to another host (localhost, outside the scope): a course page on another
    site, and a share button whose target answers a robot with 400. Its logo is named like a menu link."""
    from fastapi import FastAPI, Request
    from fastapi.responses import HTMLResponse, RedirectResponse

    app = FastAPI()

    @app.get("/", response_class=HTMLResponse)
    def home():
        return """<html><head><title>Home</title></head><body><a href="/">Practice Hub</a>
        <nav><a href="/practice/">Practice</a> <a href="/go/course">Course</a> <a href="/?share=facebook">Share</a></nav>
        <h1>Home</h1></body></html>"""

    @app.get("/practice/", response_class=HTMLResponse)
    def practice():
        return "<html><head><title>Practice</title></head><body><a href='/'>Practice Hub</a><h1>Practice</h1></body></html>"

    @app.get("/go/course")
    def course(request: Request):
        return RedirectResponse(f"http://localhost:{request.url.port}/course/python/", status_code=302)

    @app.get("/course/python/", response_class=HTMLResponse)
    def other_site():
        return "<html><head><title>Python course on another site</title></head><body><h1>Course</h1></body></html>"

    @app.get("/sharer")
    def sharer():
        return HTMLResponse("bad request", status_code=400)

    @app.middleware("http")
    async def share(request, call_next):
        if request.query_params.get("share"):
            return RedirectResponse(f"http://localhost:{request.url.port}/sharer", status_code=302)
        return await call_next(request)

    return app


def test_links_that_redirect_to_another_site_are_not_pages_of_the_site_and_not_broken():
    """Release bar round 2, site 1 (practicetestautomation): Udemy, Luma and Facebook pages reached through redirects
    were mapped as the site's own pages, their paths then "answered 404" on the site, and share links "answered 400"."""
    import asyncio

    import pytest
    from playwright.async_api import async_playwright

    from app.services.discovery.crawler import Crawler, DiscoveryConfig
    from app.services.execution.audits import audit_links
    from app.services.execution.browser import new_isolated_context
    from app.services.scope import Scope
    from tests.sites.harness import serve

    pytest.importorskip("playwright")
    app = _off_site_app()

    async def links(base):
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            scope = Scope(["127.0.0.1"], allow_private=True)
            ctx = await new_isolated_context(b, scope)
            p = await ctx.new_page()
            await p.goto(base + "/")
            r = await audit_links(p, scope, None)
            await b.close()
            return r

    with serve(app) as base:
        cfg = DiscoveryConfig(start_url=base + "/", allowed_domains=["127.0.0.1"], max_pages=10, page_timeout_ms=5000,
                              capture_screenshots=False, explore_interactions=False, use_sitemap=False,
                              respect_robots=False)
        m = asyncio.run(Crawler(cfg).run())
        ok, msg, details = asyncio.run(links(base))
    assert all("127.0.0.1" in p["url"] for p in m["pages"]), [p["url"] for p in m["pages"]]
    assert "Python course on another site" not in [p["title"] for p in m["pages"]]
    assert any("/go/course" in x["url"] for x in m["redirects_off_site"])
    assert ok, msg


def test_a_named_locator_prefers_the_exact_name_and_a_path_is_not_found_in_the_host():
    """Release bar round 2, site 1: 'Practice' clicked the logo 'Practice Test Automation', and assert_url '/practice/'
    passed on https://practicetestautomation.com/ (read as a pattern, it matched the host)."""
    import asyncio

    from app.services.execution.actions import url_regex
    from app.services.execution.adapter import ExecutableTest, ExecutionContext, ExecutionSettings
    from app.services.execution.playwright_adapter import PlaywrightAdapter
    from app.services.scope import Scope
    from tests.sites.harness import serve

    assert not url_regex("/practice/").search("https://practicetestautomation.com/")
    assert url_regex("/practice/").search("https://practicetestautomation.com/practice/")
    assert url_regex("/^https?://[^/]+/?([?#].*)?$/").search("https://x.test/")
    steps = [{"action": "goto", "value": "/"},
             {"action": "click", "locator": {"strategy": "role", "role": "link", "value": "Practice"}},
             {"action": "assert_url", "value": "/practice/"},
             {"action": "go_back"},
             {"action": "assert_url", "value": "/^https?://[^/]+/?([?#].*)?$/"}]
    test = ExecutableTest("BF", "BF", "BF", 1, "Back/forward", "navigation", "P2", steps, {}, "x", "/", False, False)
    results = []

    async def ev(*a):
        return {"artifact_id": "x", "kind": a[2]}

    async def sink(t, raw):
        results.append(raw)

    with serve(_off_site_app()) as base:
        ctx = ExecutionContext("r", "RUN-T", base, Scope(["127.0.0.1"], allow_private=True),
                               ExecutionSettings(retries=0, workers=1, session_spacing_ms=0, trace_on_failure=False),
                               ev, sink, lambda: False)
        asyncio.run(PlaywrightAdapter().execute([test], ctx))
    final = next(r for r in results if r["is_final"])
    assert final["status"] == "PASSED", final.get("error_message")


def test_demo_credentials_made_of_markup_words_do_not_scrub_the_site():
    """Release bar round 2, site 3 (automationintesting.online, demo login admin / password): /admin was stored as
    /[REDACTED], discovery then visited /[REDACTED]/report, and the run was declared not valid."""
    from app.core.redaction import redact_text, secret_registry
    from app.services.secrets import _register_values

    _register_values({"username": "admin", "password": "password"})
    _register_values({"username": "jane@corp.test", "password": "Xy7-long-secret"})
    try:
        out = redact_text('https://s.test/admin/rooms <input type="password" name="password"> user jane@corp.test '
                          'typed Xy7-long-secret')
        assert "https://s.test/admin/rooms" in out and 'name="password"' in out
        assert "jane@corp.test" not in out and "Xy7-long-secret" not in out
    finally:
        secret_registry.unregister("jane@corp.test", "Xy7-long-secret")


def test_a_saved_session_the_site_has_ended_is_not_reused():
    """Release bar round 2, site 3: the session saved during discovery was reused 25 minutes later; the site had ended
    it (a server-side token, no expiry on the cookie), so every signed-in test ended on the login page."""
    import asyncio

    from fastapi import FastAPI, Request
    from fastapi.responses import HTMLResponse

    from app.services.credentials import _check_saved_session
    from app.services.scope import Scope
    from tests.sites.harness import serve

    app = FastAPI()

    @app.get("/admin", response_class=HTMLResponse)
    def admin(request: Request):
        if request.cookies.get("token") == "live":
            return "<html><body><h1>Rooms</h1></body></html>"
        return """<html><body><div id="app"></div><script>setTimeout(() => { document.getElementById('app').innerHTML =
          '<input id="username"><input type="password" id="password"><button>Login</button>'; }, 300);</script></body></html>"""

    def state(base, token):
        return {"cookies": [{"name": "token", "value": token, "domain": "127.0.0.1", "path": "/", "expires": -1,
                             "httpOnly": False, "secure": False, "sameSite": "Lax"}], "origins": []}

    with serve(app) as base:
        scope = Scope(["127.0.0.1"], allow_private=True)
        assert asyncio.run(_check_saved_session(state(base, "ended"), base + "/admin", scope))
        assert asyncio.run(_check_saved_session(state(base, "live"), base + "/admin", scope)) == ""


def test_a_signed_in_test_that_ended_on_a_late_drawn_login_form_is_not_checked():
    """Release bar round 2, site 3: /admin/rooms showed the login form only after a session check; fast tests ("loads
    without errors", "no broken links") were over before it appeared and passed on the login page."""
    import asyncio

    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse

    from app.services.execution.adapter import ExecutableTest, ExecutionContext, ExecutionSettings
    from app.services.execution.browser import AuthConfig
    from app.services.execution.playwright_adapter import PlaywrightAdapter
    from app.services.scope import Scope
    from tests.sites.harness import serve

    app = FastAPI()

    @app.get("/admin/rooms", response_class=HTMLResponse)
    def rooms():
        return """<html><head><title>Booking demo</title></head><body><div id="app">Loading</div><script>
          setTimeout(() => { history.replaceState(null, '', '/admin'); document.getElementById('app').innerHTML =
            '<input id="u"><input type="password" id="p"><button>Login</button>'; }, 400);</script></body></html>"""

    steps = [{"action": "goto", "value": "/admin/rooms"}, {"action": "assert_title", "value": "Booking demo"}]
    test = ExecutableTest("LATE", "LATE", "LATE", 1, "Page '/admin/rooms' loads without errors", "navigation", "P2", steps,
                          {}, "x", "/admin/rooms", True, False)
    results = []

    async def ev(*a):
        return {"artifact_id": "x", "kind": a[2]}

    async def sink(t, raw):
        results.append(raw)

    with serve(app) as base:
        ctx = ExecutionContext("r", "RUN-T", base, Scope(["127.0.0.1"], allow_private=True),
                               ExecutionSettings(retries=0, workers=1, session_spacing_ms=0, trace_on_failure=False),
                               ev, sink, lambda: False,
                               auth=AuthConfig(auth_type="form_login", username="u", password="pw-123456",
                                               login_url=base + "/admin"),
                               auth_storage_state={"cookies": [], "origins": []})  # a session the site has ended
        asyncio.run(PlaywrightAdapter().execute([test], ctx))
    final = next(r for r in results if r["is_final"])
    assert final["status"] == "PASSED" and final["environment"]["verification"]["pass_checked"] is False


def test_a_pass_that_only_looks_at_the_element_it_used_is_not_checked():
    """Release bar round 2, site 5 (webscraper.io): "Verify filtering products by category" clicked the Computers link
    and checked that the same link was visible."""
    link = {"strategy": "css", "value": 'a[href="/computers"]'}
    steps = [{"action": "goto", "value": "/"}, {"action": "click", "locator": link},
             {"action": "assert_visible", "locator": link}]
    ok = [{"status": "passed"}] * 3
    assert "element it used" in unchecked_pass_reason(steps, ok, requires_auth=False, on_login_page=False)
    revealed = steps[:2] + [{"action": "assert_visible", "locator": {"strategy": "text", "value": "Laptops: 12 items"}}]
    assert unchecked_pass_reason(revealed, ok, requires_auth=False, on_login_page=False) == ""


def test_an_icon_only_control_shows_its_label():
    """Release bar round 2, reserve site (practice.expandtesting.com): Swagger's icon-only toggle changed its title from
    "Collapse operation" to "Expand operation"; the check read its (empty) text and reported a defect."""
    import asyncio

    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse

    from app.services.execution.adapter import ExecutableTest, ExecutionContext, ExecutionSettings
    from app.services.execution.playwright_adapter import PlaywrightAdapter
    from app.services.scope import Scope
    from tests.sites.harness import serve

    app = FastAPI(docs_url=None, redoc_url=None)

    @app.get("/api-docs", response_class=HTMLResponse)
    def docs():
        return """<html><body><h3>Health <button id="t" title="Collapse operation" aria-expanded="true"
          onclick="this.title = this.title === 'Collapse operation' ? 'Expand operation' : 'Collapse operation'">
          <svg width="20" height="20" aria-hidden="true"><path d="M0 0h20v20z"/></svg></button></h3></body></html>"""

    def t(key, expect):
        steps = [{"action": "goto", "value": "/api-docs"}, {"action": "click", "locator": {"strategy": "css", "value": "#t"}},
                 {"action": "assert_text", "value": expect, "locator": {"strategy": "css", "value": "#t"}}]
        return ExecutableTest(key, key, key, 1, key, "functional", "P2", steps, {}, "x", "/", False, False)

    results = []

    async def ev(*a):
        return {"artifact_id": "x", "kind": a[2]}

    async def sink(test, raw):
        results.append(raw)

    with serve(app) as base:
        ctx = ExecutionContext("r", "RUN-T", base, Scope(["127.0.0.1"], allow_private=True),
                               ExecutionSettings(retries=0, workers=2, session_spacing_ms=0, trace_on_failure=False,
                                                 step_timeout_ms=2000),
                               ev, sink, lambda: False)
        asyncio.run(PlaywrightAdapter().execute([t("TOGGLE", "Expand operation"), t("WRONG", "Delete")], ctx))
    by = {r["test_id"]: r["status"] for r in results if r["is_final"]}
    assert by == {"TOGGLE": "PASSED", "WRONG": "FAILED"}, [(r["test_id"], r.get("error_message")) for r in results]


def test_the_signed_in_area_gets_discovery_time_and_its_absence_is_reported():
    """Release bar round 2 (practice.expandtesting.com): 190 public pages used the whole discovery time budget, the
    signed-in phase never ran, and the report did not say the signed-in area was untested."""
    import asyncio
    import time as _time

    from fastapi import FastAPI, Form, Request
    from fastapi.responses import HTMLResponse, RedirectResponse

    from app.services.discovery.crawler import Crawler, DiscoveryConfig
    from app.services.execution.browser import AuthConfig
    from app.services.reports.builder import discovery_notes
    from tests.sites.harness import serve

    note = discovery_notes({"authentication": {"status": "authenticated"}, "crawl": {"time_budget_reached": True},
                            "pages": [{"route": "/", "discovered_in": "anonymous"}]})
    assert any("Signed-in area: not tested" in n and "time budget" in n for n in note)

    app = FastAPI()

    @app.get("/", response_class=HTMLResponse)
    def home():
        links = "".join(f"<a href='/tip/{i}'>Tip {i}</a> " for i in range(200))
        return f"<html><head><title>Home</title></head><body><h1>Home</h1><a href='/login'>Login</a> {links}</body></html>"

    @app.get("/tip/{i}", response_class=HTMLResponse)
    def tip(i: int):
        _time.sleep(0.6)  # a slow public page
        return f"<html><head><title>Tip {i}</title></head><body><h1>Tip {i}</h1><a href='/'>Home</a></body></html>"

    @app.get("/login", response_class=HTMLResponse)
    def login():
        return """<html><head><title>Login</title></head><body><form method="post" action="/authenticate">
          <input name="username" id="username"><input type="password" name="password" id="password">
          <button type="submit">Login</button></form></body></html>"""

    @app.post("/authenticate")
    def authenticate(username: str = Form(""), password: str = Form("")):
        r = RedirectResponse("/secure", status_code=303)
        if username == "practice" and password == "pw-123456":
            r.set_cookie("sid", "ok")
        return r

    @app.get("/secure", response_class=HTMLResponse)
    def secure(request: Request):
        if request.cookies.get("sid") != "ok":
            return RedirectResponse("/login")
        return "<html><head><title>Secure area</title></head><body><h1>Secure area</h1><a href='/logout'>Logout</a></body></html>"

    with serve(app) as base:
        cfg = DiscoveryConfig(start_url=base + "/", allowed_domains=["127.0.0.1"], max_pages=200, max_seconds=30,
                              page_timeout_ms=5000, capture_screenshots=False, explore_interactions=False,
                              use_sitemap=False, respect_robots=False,
                              auth=AuthConfig(auth_type="form_login", username="practice", password="pw-123456",
                                              login_url=base + "/login", success_url_contains="secure"))
        m = asyncio.run(Crawler(cfg).run())
    assert m["authentication"]["status"] == "authenticated"
    assert any(p["route"] == "/secure" and p.get("discovered_in") == "authenticated" for p in m["pages"]), \
        [(p["route"], p.get("discovered_in")) for p in m["pages"]][-5:]


def test_a_site_with_one_title_for_every_address_has_no_not_found_fingerprint():
    """Proof run 3 (rahulshettyacademy.com): every address, unknown ones included, is sent with the same <title> and the
    real one is set by script; the home page and /consulting were reported as "showing the not-found page"."""
    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse

    from app.services.discovery.crawler import Crawler, DiscoveryConfig
    from tests.sites.harness import serve

    app = FastAPI(docs_url=None)

    @app.get("/{path:path}", response_class=HTMLResponse)
    def any_page(path: str):
        return "<html><head><title>Academy | Online Training</title></head><body><div id=app></div></body></html>"

    with serve(app) as base:
        c = Crawler(DiscoveryConfig(start_url=base + "/", allowed_domains=["127.0.0.1"], respect_robots=False))
        probe = c._probe_missing_page()
    assert probe["status"] == 200 and probe["soft"] is False and "same title" in probe["unusable"]


def test_share_links_are_not_broken_and_a_page_that_renders_empty_signed_out_needs_the_login():
    """Proof run 5 (globalsqa.com, XYZ Bank): "mailto:?subject=…" and "#print?share=print" share links were reported broken;
    the bank's account page renders empty signed out (no redirect, no login form) and was taken to be public."""
    import asyncio

    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse
    from playwright.async_api import async_playwright

    from app.services.discovery.crawler import Crawler, DiscoveryConfig
    from app.services.execution.audits import audit_links
    from app.services.scope import Scope
    from tests.sites.harness import serve

    app = FastAPI(docs_url=None)

    @app.get("/post", response_class=HTMLResponse)
    def post():
        return """<html><body><h1>Post</h1><a href="mailto:?subject=Shared%20post&body=https%3A%2F%2Fx">Email</a>
          <a href="#print?share=print&nb=1">Print</a><a href="#nothere">Jump</a></body></html>"""

    @app.get("/bank", response_class=HTMLResponse)
    def bank():  # the same page for everyone: what it shows depends on the sign-in kept in the page
        return """<html><body><div id="v"></div><script>
          const who = sessionStorage.who || '';
          v.innerHTML = 'Home XYZ Bank ' + (who ? 'Logout Welcome ' + who + ' !! Account Number : 1004 , Balance : 0 , Currency : Dollar Transactions Deposit Withdrawl' : '');
          </script></body></html>"""

    async def links(base):
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            p = await b.new_page()
            await p.goto(base + "/post")
            r = await audit_links(p, Scope(["127.0.0.1"], allow_private=True), None)
            await b.close()
            return r

    with serve(app) as base:
        ok, msg, details = asyncio.run(links(base))
        c = Crawler(DiscoveryConfig(start_url=base + "/bank", allowed_domains=["127.0.0.1"], respect_robots=False))
        page = {"route": "/bank", "url": base + "/bank", "discovered_in": "authenticated", "headings": [],
                "visible_text": "Home XYZ Bank Logout Welcome Harry Potter !! Account Number : 1004 , Balance : 0 , "
                                "Currency : Dollar Transactions Deposit Withdrawl"}

        async def protect():
            async with async_playwright() as pw:
                b = await pw.chromium.launch()
                await c._verify_protection(b, [page])
                await b.close()
        asyncio.run(protect())
    assert not ok and "#nothere" in msg and "mailto" not in msg and "#print" not in msg, msg
    assert page["requires_auth"] is True, page.get("auth_check")


def test_a_missing_page_is_one_cause_whether_opened_or_linked_to():
    """Final round 1 (bstackdemo): /contact, /privacy and /careers answer 404; the link audit and the navigation tests
    each reported them, and the report counted six causes."""
    from app.services.reports.summary import distinct_causes

    base = {"bucket": DEFECT, "priority": "P2", "severity": "Medium", "verification": {"independent": "agreed"}}
    link = base | {"test_id": "T1", "url": "https://x.test/", "error_message": "1 broken link(s)",
                   "audit": {"type": "links", "broken": [{"href": "https://x.test/contact", "status": 404},
                                                         {"href": "https://x.test/other", "status": 500}]}}
    nav = base | {"test_id": "T2", "url": "https://x.test/contact", "title": "Navigate to /contact",
                  "error_message": "HTTP error observed: main document returned HTTP 404"}
    causes = distinct_causes([link, nav])
    assert sorted(causes) == ["http|document /contact 404", "links|https://x.test/other"]
    assert causes["http|document /contact 404"]["tests"] == ["T2", "T1"]
