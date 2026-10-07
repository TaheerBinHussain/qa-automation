"""Runtime: steps act on what users see; failures to act are test issues, CAPTCHAs block (audit items 7, 9, 12, 14, 16)."""
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.services.execution.actions import diagnose_action_failure
from app.services.execution.normalizer import classify_error, normalize

STORE = """<!doctype html><html><head><title>Store</title><style>
  .sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
  #promo { position: fixed; inset: 0; background: rgba(0,0,0,.5); z-index: 50; }
  #promo .box { background: #fff; margin: 100px auto; width: 300px; padding: 20px; }
</style></head><body>
<div id="quick-view" style="display:none"><form><input name="contact[email]" type="email" aria-label="Email"></form></div>
<h1>Welcome</h1>
<form id="nl" onsubmit="event.preventDefault(); document.getElementById('msg').textContent = 'Thanks for subscribing!'">
  <input name="contact[email]" type="email" aria-label="Email"><button type="submit">Subscribe</button></form>
<p id="msg"></p><p id="announce">Free shipping</p>
<div class="sr-only"><button onclick="window.paused = true">Pause slideshow</button></div>
<div id="promo"><div class="box">Get 10% off <button aria-label="Close">×</button></div></div>
<script>document.querySelector('#promo button').onclick = () => document.getElementById('promo').remove();</script>
</body></html>"""

LOGIN = """<!doctype html><html><head><title>Login</title></head><body>
<form onsubmit="event.preventDefault(); document.body.insertAdjacentHTML('beforeend',
  '<iframe src=&quot;https://newassets.hcaptcha.com/captcha/v1/challenge&quot; style=&quot;width:400px;height:500px&quot;></iframe>')">
<input type="email" aria-label="Email"><input type="password" aria-label="Password"><button type="submit">Sign in</button></form>
</body></html>"""


class _Site(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        body = {"/": STORE, "/login": LOGIN}.get(self.path.split("?")[0])
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write((body or "nope").encode())


@pytest.fixture(scope="module")
def site():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    server = ThreadingHTTPServer(("127.0.0.1", port), _Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(0.1)
    yield f"http://127.0.0.1:{port}"
    server.shutdown()


def _run(base, tests):
    import asyncio

    from app.services.execution.adapter import ExecutionContext, ExecutionSettings
    from app.services.execution.playwright_adapter import PlaywrightAdapter
    from app.services.scope import Scope

    results = []

    async def ev(*a):
        return {"artifact_id": "x", "kind": a[2]}

    async def sink(t, raw):
        results.append(raw)

    ctx = ExecutionContext("r", "RUN-T", base, Scope(["127.0.0.1"], allow_private=True),
                           ExecutionSettings(retries=0, session_spacing_ms=0, step_timeout_ms=3000), ev, sink, lambda: False)
    asyncio.run(PlaywrightAdapter().execute(tests, ctx))
    return {r["test_id"]: r for r in results if r["is_final"]}


def T(key, steps, priority="P1"):
    from app.services.execution.adapter import ExecutableTest

    return ExecutableTest(key, key, key, 1, key, "functional", priority, steps, {}, "works", "/", False, False)


EMAIL = {"strategy": "role", "role": "textbox", "value": "Email"}
SUBSCRIBE = {"strategy": "role", "role": "button", "value": "Subscribe"}


@pytest.mark.browser
def test_runtime_handles_hidden_twins_overlays_soft_checks_and_captcha(site):
    by = _run(site, [
        # A hidden copy of the field comes first in the DOM, and a promo popup covers the page.
        T("NEWSLETTER", [{"action": "goto", "value": "/"}, {"action": "fill", "locator": EMAIL, "value": "qa@example.com"},
                         {"action": "click", "locator": SUBSCRIBE},
                         {"action": "assert_text", "value": "Thanks for subscribing"}]),
        # 'Pause slideshow' is a 1 px screen-reader helper: a test issue, never an application defect.
        T("SR_ONLY", [{"action": "goto", "value": "/"},
                      {"action": "click", "locator": {"strategy": "role", "role": "button", "value": "Pause slideshow"}},
                      {"action": "assert_http_ok"}], priority="P0"),
        # An invented confirmation text: unverified, not a defect.
        T("SOFT", [{"action": "goto", "value": "/"}, {"action": "fill", "locator": EMAIL, "value": "qa@example.com"},
                   {"action": "click", "locator": SUBSCRIBE},
                   {"action": "assert_text", "value": "already subscribed", "soft": True},
                   {"action": "assert_text", "value": "Free shipping"}]),
        T("CAPTCHA", [{"action": "goto", "value": "/login"},
                      {"action": "fill", "locator": {"strategy": "role", "role": "textbox", "value": "Email"}, "value": "a@b.co"},
                      {"action": "click", "locator": {"strategy": "role", "role": "button", "value": "Sign in"}},
                      {"action": "assert_url", "value": "/account"}], priority="P0"),
        T("NO_CREDS", [{"action": "goto", "value": "/login"},
                       {"action": "fill", "locator": {"strategy": "role", "role": "textbox", "value": "Email"},
                        "value": "{{credential.username}}"}, {"action": "assert_url", "value": "/account"}], priority="P0"),
    ])
    assert by["NEWSLETTER"]["status"] == "PASSED", by["NEWSLETTER"]["error_message"]

    sr = by["SR_ONLY"]
    assert sr["status"] == "FAILED" and sr["error_type"] == "Locator" and sr["failure_kind"] == "locator"
    assert sr["severity"] != "Critical"  # P0, but a test issue

    soft = by["SOFT"]
    assert soft["status"] == "FAILED" and soft["error_type"] == "Unverified" and soft["severity"] == ""
    assert soft["checks_passed"] == 1 and soft["checks_failed"] == 1  # the hard check after it still ran

    cap = by["CAPTCHA"]
    assert cap["status"] == "BLOCKED" and "CAPTCHA" in cap["error_message"] and cap["severity"] == ""

    nc = by["NO_CREDS"]
    assert nc["status"] == "BLOCKED" and "no test credentials" in nc["error_message"] and nc["severity"] == ""


def test_action_failures_are_diagnosed_from_the_call_log():
    # The exact call log Playwright produced for 'Pause slideshow' on www.zahrun.com.
    log = ("Locator.click: Timeout 10000ms exceeded.\nCall log:\n  - waiting for get_by_role(\"button\", name=\"Pause slideshow\")\n"
           "    - element is visible, enabled and stable\n    - scrolling into view if needed\n    - done scrolling\n"
           "    - <span class=\"announcement-text\">Free shipping exclusively in USA</span> from <div id=\"AnnouncementSlider\" "
           "class=\"announcement-slider\">…</div> subtree intercepts pointer events\n")
    reason, why = diagnose_action_failure(log)
    assert reason == "covered" and "announcement-text" in why
    assert diagnose_action_failure("    - element is not visible\n")[0] == "not_visible"
    assert diagnose_action_failure("    - element is not enabled\n")[0] == "disabled"
    assert diagnose_action_failure("    - element is not stable\n")[0] == "not_stable"


def test_locator_failures_are_never_application_defects():
    # TC-0198 / TC-0032: a click timeout while a first-party 5xx happened elsewhere on the page.
    server_error = [{"method": "POST", "url": "https://shop/cart/add.js", "status": 500}]
    assert classify_error("locator", "click failed: another element covers it", network_failures=server_error,
                          console_errors=[], final_url="", requires_auth=False, step_action="click")[0] == "Locator"
    raw = normalize({"status": "FAILED", "failure_kind": "unverified", "error_message": "Unverified expectation",
                     "network_failures": server_error}, priority="P0", category="functional", requires_auth=False)
    assert raw["error_type"] == "Unverified" and raw["severity"] == ""


@pytest.mark.browser
def test_safe_mode_skips_before_touching_the_site_and_never_retries_a_submission(site):
    import asyncio

    from app.services.execution.adapter import ExecutableTest, ExecutionContext, ExecutionSettings
    from app.services.execution.playwright_adapter import PlaywrightAdapter
    from app.services.scope import Scope

    results = []

    async def ev(*a):
        return {"artifact_id": "x", "kind": a[2]}

    async def sink(t, raw):
        results.append(raw)

    def test(key, steps, **kw):
        return ExecutableTest(key, key, key, 1, key, "functional", "P1", steps, {}, "works", "/", False, False, **kw)

    skipped = test("SKIP", [{"action": "goto", "value": "/"}, {"action": "assert_http_ok"}],
                   safety_skip="Safe mode: this test would create data on the production site")
    # Fails on a missing element after submitting: with retries=2 it would normally run three times.
    submit = test("ONCE", [{"action": "goto", "value": "/"}, {"action": "fill", "locator": EMAIL, "value": "x"},
                           {"action": "click", "locator": SUBSCRIBE},
                           {"action": "click", "locator": {"strategy": "role", "role": "button", "value": "Missing"}}],
                  no_retry=True)
    ctx = ExecutionContext("r", "RUN-T", site, Scope(["127.0.0.1"], allow_private=True),
                           ExecutionSettings(retries=2, retry_on=["Locator", "Timeout"], session_spacing_ms=0, step_timeout_ms=1500),
                           ev, sink, lambda: False)
    asyncio.run(PlaywrightAdapter().execute([skipped, submit], ctx))
    by_key: dict[str, list] = {}
    for r in results:
        by_key.setdefault(r["test_id"], []).append(r)
    (s,) = by_key["SKIP"]
    assert s["status"] == "SKIPPED" and "Safe mode" in s["error_message"] and s["duration_ms"] == 0 and s["steps"] == []
    assert len(by_key["ONCE"]) == 1 and by_key["ONCE"][0]["is_final"]


@pytest.mark.browser
def test_hidden_lazy_images_are_not_broken():
    """Acceptance run 2026-10-03: a lazy image inside a closed panel on About Us was reported as failing to load."""
    import asyncio

    from playwright.async_api import async_playwright

    from app.services.execution.audits import audit_images

    html = """<html><body><img src="https://img.test/ok.png" alt="ok">
      <div style="display:none"><img loading="lazy" src="https://img.test/never-shown.jpg" alt="hidden"></div>
      <img src="https://img.test/missing.png" alt="broken"></body></html>"""
    png = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                        "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")

    async def run():
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            page = await b.new_page()
            await page.route("https://img.test/ok.png", lambda r: r.fulfill(status=200, body=png, content_type="image/png"))
            await page.route("https://img.test/missing.png", lambda r: r.fulfill(status=404, body=""))
            await page.route("https://img.test/never-shown.jpg", lambda r: r.abort())
            await page.set_content(html)
            out = await audit_images(page)
            await b.close()
            return out

    ok, msg, details = asyncio.run(run())
    assert not ok and [i["src"] for i in details["broken"]] == ["https://img.test/missing.png"]
    assert details["not_displayed_lazy"] == 1


@pytest.mark.browser
def test_performance_budget_counts_own_requests_and_tolerates_tiny_timing_overruns(monkeypatch):
    """Acceptance run 2026-10-03: ~270 requests per page (mostly pixels and apps) and an LCP of 2,507 ms vs 2,500 ms
    failed eight performance budgets."""
    import asyncio

    from playwright.async_api import async_playwright

    from app.services.execution import audits
    from app.services.execution.origin import OriginClassifier

    own = "".join(f'<img src="https://shop.test/cdn/shop/files/{i}.png">' for i in range(5))
    pixels = "".join(f'<img src="https://pixel{i}.example/p.gif">' for i in range(150))
    html = f"<html><body><h1>Store</h1>{own}{pixels}</body></html>"

    async def run(budget):
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            page = await b.new_page()
            await page.route("**/*", lambda r: r.fulfill(status=200, body=html, content_type="text/html")
                             if r.request.resource_type == "document" else r.fulfill(status=200, body=b"", content_type="image/gif"))
            await page.goto("https://shop.test/")
            out = await audits.audit_performance(page, budget, OriginClassifier("https://shop.test/"))
            await b.close()
            return out

    ok, msg, details = asyncio.run(run("requests<=100"))
    m = details["metrics"]
    assert ok, msg
    assert m["requests"] == 6 and m["requests_third_party"] == 150 and m["requests_total"] == 156

    # 2,507 ms against 2,500 ms is within the tolerance; 2,700 ms is not.
    def fake_metrics(lcp):
        async def evaluate(self, script, *a):
            return {"resource_urls": [], "ttfb_ms": 10, "dcl_ms": 10, "load_ms": 10, "lcp_ms": lcp, "weight_kb": 1,
                    "document_kb": 1, "requests": 1, "by_type_kb": {}, "largest": []}
        return evaluate

    from playwright.async_api import Page

    monkeypatch.setattr(Page, "evaluate", fake_metrics(2507))
    ok, msg, details = asyncio.run(run("lcp_ms<=2500"))
    assert ok and details["within_tolerance"][0]["value"] == 2507
    monkeypatch.setattr(Page, "evaluate", fake_metrics(2700))
    ok, msg, details = asyncio.run(run("lcp_ms<=2500"))
    assert not ok and "largest contentful paint 2700ms > budget 2500" in msg


# ---------------- found by the pilot (Pilot 2, the-internet: the host timed out on the first visit) ----------------
@pytest.mark.browser
def test_a_slow_waking_start_page_gets_a_second_longer_try():
    import asyncio
    import time

    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse

    from app.services.discovery.crawler import Crawler, DiscoveryConfig
    from tests.sites.harness import serve

    app, calls = FastAPI(), []

    @app.get("/", response_class=HTMLResponse)
    async def home():
        calls.append(1)
        if len(calls) == 1:
            await asyncio.sleep(3)  # a sleeping free-tier host waking up
        return "<html><head><title>Awake</title></head><body><h1>Awake</h1><a href='/'>Home</a></body></html>"

    with serve(app) as base:
        cfg = DiscoveryConfig(start_url=base + "/", allowed_domains=["127.0.0.1"], max_pages=2, page_timeout_ms=2000,
                              capture_screenshots=False, explore_interactions=False, use_sitemap=False,
                              respect_robots=False)
        m = asyncio.run(Crawler(cfg).run())
    assert [p["title"] for p in m["pages"]] == ["Awake"]


def test_a_discovery_with_no_pages_says_why():
    from app.workers.handlers import no_pages_reason

    timeouts = {"errors": [{"stage": "visit", "error": "Page.goto: Timeout 30000ms exceeded."}] * 2}
    assert "did not respond in time" in no_pages_reason(timeouts)
    assert "blocks automated browsers" in no_pages_reason({"access": {"blocked": True, "reason": "a CAPTCHA"}})
    assert "robots.txt" in no_pages_reason({"skipped_links": {"robots_disallowed": 1}})  # release bar round 2: JPetStore
    cert = {"errors": [{"stage": "visit", "error": "Page.goto: net::ERR_CERT_COMMON_NAME_INVALID at https://x.test/"}]}
    assert "security certificate is not valid" in no_pages_reason(cert)


@pytest.mark.browser
def test_slow_images_and_server_error_loads_are_not_judged():
    """RUN-2026-000032: a slow host made a loading image "broken" and a 503 page a performance defect."""
    import asyncio

    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse, Response
    from playwright.async_api import async_playwright

    from app.services.execution import audits
    from tests.sites.harness import serve

    app, loads = FastAPI(), []

    @app.get("/slow.png")
    async def slow_png():
        await asyncio.sleep(14)
        return Response(b"", media_type="image/png")

    @app.get("/", response_class=HTMLResponse)
    async def home():
        return "<html><body><img src='/slow.png' alt='slow' width='40' height='40'><img src='/gone.png' alt='gone'></body></html>"

    @app.get("/down", response_class=HTMLResponse)
    async def down():
        loads.append(1)
        return HTMLResponse("<html><body>Application error</body></html>", status_code=503)

    async def main(base):
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            p = await b.new_page()
            await p.goto(base + "/", wait_until="domcontentloaded")
            ok, msg, details = await audits.audit_images(p)
            broken = [i["name"] for i in details["checks"]["items"] if i["status"] == "failed"]
            await p.goto(base + "/down")
            try:
                await audits.audit_performance(p, None, samples_n=2)
                perf = "judged"
            except audits.SiteNotAnswering:
                perf = "not judged"
            await b.close()
            return broken, perf

    with serve(app) as base:
        broken, perf = asyncio.run(main(base))
    assert len(broken) == 1 and "gone.png" in broken[0]
    assert perf == "not judged"


@pytest.mark.browser
def test_load_times_are_not_judged_on_a_slow_test_connection():
    """Pilot 2 saucedemo: the test machine downloaded at ~10 KB/s and every page "missed" its load-time budget."""
    import asyncio

    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse, Response
    from playwright.async_api import async_playwright

    from app.services.execution import audits
    from tests.sites.harness import serve

    app = FastAPI()

    @app.get("/app.js")
    def js():
        return Response("/*" + "x" * 120_000 + "*/", media_type="application/javascript")

    @app.get("/", response_class=HTMLResponse)
    def home():
        return "<html><head><script src='/app.js'></script></head><body><h1>Shop</h1></body></html>"

    async def main(base):
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            p = await b.new_page()
            cdp = await p.context.new_cdp_session(p)
            await cdp.send("Network.emulateNetworkConditions", {"offline": False, "latency": 20,
                                                                 "downloadThroughput": 40 * 1024, "uploadThroughput": 40 * 1024})
            await p.goto(base + "/", wait_until="load")
            ok, msg, details = await audits.audit_performance(p, "load_ms<=1000;dcl_ms<=1000", samples_n=1)
            await b.close()
            return ok, msg, details

    with serve(app) as base:
        ok, msg, details = asyncio.run(main(base))
    assert ok and "not judged" in msg and details.get("timings_not_judged")
