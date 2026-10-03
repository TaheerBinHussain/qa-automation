"""Real-browser tests of the execution engine and crawler against the bundled demo app."""
from __future__ import annotations

import socket
import threading
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.browser
DEMO = Path(__file__).resolve().parents[2] / "demo-app"


@pytest.fixture(scope="module")
def demo_url():
    import uvicorn

    import importlib.util

    spec = importlib.util.spec_from_file_location("demo_shop_app", DEMO / "app.py")
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)  # type: ignore[union-attr]

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    server = uvicorn.Server(uvicorn.Config(demo.app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(50):
        if server.started:
            break
        time.sleep(0.1)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True


def _run(base, tests, auth=None, state=None, **settings):
    import asyncio

    from app.services.execution.adapter import ExecutionContext, ExecutionSettings
    from app.services.execution.playwright_adapter import PlaywrightAdapter
    from app.services.scope import Scope

    results = []

    async def ev(*a):
        return {"artifact_id": "x", "kind": a[2]}

    async def rs(t, raw):
        results.append(raw)

    ctx = ExecutionContext("r", "RUN-T", base, Scope(["127.0.0.1"], allow_private=True), ExecutionSettings(**({"retries": 0} | settings)),
                           ev, rs, lambda: False, auth=auth, auth_storage_state=state)
    asyncio.run(PlaywrightAdapter().execute(tests, ctx))
    return {r["test_id"]: r for r in results if r["is_final"]}


def T(key, steps, auth=False, category="functional"):
    from app.services.execution.adapter import ExecutableTest

    return ExecutableTest(key, key, key, 1, key, category, "P1", steps, {}, "works", "/", auth, False)


def test_async_xhr_server_error_is_detected(demo_url):
    steps = [{"action": "goto", "value": "/register"},
             {"action": "fill", "locator": {"strategy": "label", "value": "Full name"}, "value": "QA"},
             {"action": "fill", "locator": {"strategy": "role", "role": "textbox", "value": "Email"}, "value": "{{unique.email}}"},
             {"action": "fill", "locator": {"strategy": "label", "value": "Password", "exact": True}, "value": "Passw0rd!!"},
             {"action": "fill", "locator": {"strategy": "label", "value": "Confirm password"}, "value": "Passw0rd!!"},
             {"action": "click", "locator": {"strategy": "testid", "value": "register-submit"}},
             {"action": "assert_http_ok"}]
    r = _run(demo_url, [T("TC-1", steps)])["TC-1"]
    assert r["status"] == "FAILED" and r["error_type"] == "Application"
    assert any(n.get("status") == 500 for n in r["network_failures"])


def test_scope_block_and_locator_classification(demo_url):
    res = _run(demo_url, [T("TC-1", [{"action": "goto", "value": "https://example.org/"}, {"action": "assert_http_ok"}]),
                          T("TC-2", [{"action": "goto", "value": "/"}, {"action": "click", "locator": {"strategy": "css", "value": "#missing"}}]),
                          T("TC-3", [{"action": "goto", "value": "/search?q=it's"}, {"action": "assert_http_ok"}])],
               step_timeout_ms=2000)
    assert res["TC-1"]["status"] == "BLOCKED" and res["TC-1"]["error_type"] == "Scope"
    assert res["TC-2"]["error_type"] == "Locator"
    assert res["TC-3"]["status"] == "FAILED" and res["TC-3"]["severity"] in ("High", "Critical")
    assert res["TC-2"]["evidence"]  # failures carry evidence


def test_session_ending_tests_do_not_break_parallel_tests(demo_url):
    import asyncio

    from playwright.async_api import async_playwright

    from app.services.execution.browser import AuthConfig, launch_browser, new_isolated_context, perform_form_login
    from app.services.scope import Scope

    auth = AuthConfig(auth_type="form_login", username="demo@example.com", password="demo1234", login_url=f"{demo_url}/login")

    async def login():
        async with async_playwright() as pw:
            b = await launch_browser(pw)
            c = await new_isolated_context(b, Scope(["127.0.0.1"], allow_private=True))
            p = await c.new_page()
            ok, _ = await perform_form_login(p, auth)
            st = await c.storage_state()
            await b.close()
            return ok, st

    ok, state = asyncio.run(login())
    assert ok
    logout = T("TC-L", [{"action": "goto", "value": "/dashboard"},
                        {"action": "click", "description": "Log out", "locator": {"strategy": "testid", "value": "nav-logout"}},
                        {"action": "assert_url", "value": "/login"}], auth=True, category="session")
    others = [T(f"TC-{i}", [{"action": "wait", "value": "1500"}, {"action": "goto", "value": "/cart"},
                            {"action": "assert_text", "value": "Your cart"}], auth=True) for i in range(3)]
    res = _run(demo_url, [logout] + others, auth=auth, state=state, workers=4)
    assert all(r["status"] == "PASSED" for r in res.values()), {k: (v["status"], v["error_message"]) for k, v in res.items()}


def test_crawler_maps_demo_app(demo_url):
    import asyncio

    from app.services.discovery.crawler import DiscoveryConfig, discover

    m = asyncio.run(discover(DiscoveryConfig(start_url=demo_url + "/", allowed_domains=["127.0.0.1"], max_pages=8)))
    routes = {p["route"] for p in m["pages"]}
    assert {"/", "/login", "/contact"} <= routes
    contact = next(p for p in m["pages"] if p["route"] == "/contact")
    assert contact["console_errors"] and contact["forms"][0]["validation_observed"]
    assert all(l["internal"] is False or "127.0.0.1" in l["href"] for p in m["pages"] for l in p["links"])


def test_scope_blocked_third_party_is_not_a_console_error(demo_url):
    # A page that loads an analytics script from an out-of-scope host: blocked, recorded, but not an app error.
    steps = [{"action": "goto", "value": "/"}, {"action": "assert_no_console_errors"}]
    import asyncio

    from playwright.async_api import async_playwright

    from app.services.execution.browser import PageTelemetry, launch_browser, new_isolated_context
    from app.services.scope import Scope

    async def run():
        async with async_playwright() as pw:
            b = await launch_browser(pw)
            scope = Scope(["127.0.0.1"], allow_private=True)
            c = await new_isolated_context(b, scope)
            p = await c.new_page()
            t = PageTelemetry()
            t.attach(p)
            await p.goto(demo_url + "/")
            await p.set_content('<script src="https://www.googletagmanager.com/gtag/js?id=G-TEST"></script><h1>x</h1>')
            await p.wait_for_timeout(500)
            await b.close()
            return t.console_errors(), scope.blocked

    errors, blocked = asyncio.run(run())
    assert errors == [] and any("googletagmanager" in b["url"] for b in blocked)


def test_all_checks_run_and_failed_checks_are_reported(demo_url):
    steps = [{"action": "goto", "value": "/contact"},
             {"action": "assert_text", "value": "Contact us"},                      # passes
             {"action": "assert_no_console_errors", "description": "No JS errors"},  # fails (planted TypeError)
             {"action": "assert_text", "value": "Text that is not on the page"},     # fails
             {"action": "assert_visible", "locator": {"strategy": "label", "value": "Your email"}}]  # passes
    r = _run(demo_url, [T("TC-1", steps)], step_timeout_ms=1500)["TC-1"]
    assert r["status"] == "FAILED"
    assert (r["checks_total"], r["checks_passed"], r["checks_failed"], r["checks_not_run"]) == (4, 2, 2, 0)
    assert [c["step_index"] for c in r["check_failures"]] == [3, 4]
    assert "+1 more failed check" in r["error_message"]
