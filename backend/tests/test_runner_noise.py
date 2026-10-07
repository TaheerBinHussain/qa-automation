"""End to end in real Chromium: a page shaped like a Shopify storefront, full of platform and third-party noise.

Audit items 1-4: noise never fails a test, a real first-party script error still does, rate limiting is an
environment outcome, and the runner behaves like a regular paced browser.
"""
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


class _Site(BaseHTTPRequestHandler):
    tp_port = 0
    document_requests: list[tuple[float, str, str]] = []  # (time, path, user agent)

    def log_message(self, *a):
        pass

    def _send(self, status, body, ctype="text/html", headers=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        tp = f"http://localhost:{self.tp_port}"
        if self.path in ("/", "/broken", "/limited"):
            _Site.document_requests.append((time.monotonic(), self.path, self.headers.get("User-Agent", "")))
        if self.path == "/" or self.path == "/broken":
            own = "<script src='/cdn/shop/t/1/assets/broken.js'></script>" if self.path == "/broken" else ""
            html = (f"<html><head><title>Store</title><script src='{tp}/pixel.js'></script>"
                    f"<script src='/cdn/wpm/sandbox.js'></script>{own}</head><body><h1>Welcome</h1><script>"
                    "fetch('/.well-known/shopify/monorail/unstable/produce_batch', {method: 'POST', body: '{}'});"
                    "fetch('/api/collect', {method: 'POST', body: '{}'});</script></body></html>")
            return self._send(200, html, headers={"x-shopid": "1"})
        if self.path == "/limited":
            return self._send(429, "Too many requests", headers={"Retry-After": "30"})
        if self.path == "/pixel.js":  # third party
            return self._send(200, "throw new TypeError('pixel failed');", "application/javascript")
        if self.path == "/cdn/wpm/sandbox.js":  # platform runtime
            return self._send(200, "throw new Error('Suppressed error while exporting metrics');", "application/javascript")
        if self.path == "/cdn/shop/t/1/assets/broken.js":  # the site's own theme code
            return self._send(200, "initCart();", "application/javascript")
        return self._send(404, "nope")

    def do_POST(self):
        if "monorail" in self.path:
            return self._send(503, "{}", "application/json")
        return self._send(200, "{}", "application/json")


@pytest.fixture(scope="module")
def shop_like_site():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    _Site.tp_port = port
    server = ThreadingHTTPServer(("127.0.0.1", port), _Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(0.1)
    yield port
    server.shutdown()


@pytest.mark.browser
def test_runner_passes_noisy_page_and_fails_real_first_party_error(shop_like_site):
    import asyncio

    from app.services.execution.adapter import ExecutableTest, ExecutionContext, ExecutionSettings
    from app.services.execution.playwright_adapter import PlaywrightAdapter
    from app.services.scope import Scope

    port = shop_like_site
    base = f"http://127.0.0.1:{port}"
    checks = [{"action": "assert_http_ok", "description": "No HTTP errors"},
              {"action": "assert_no_console_errors", "description": "No console errors"}]

    def test(key, path):
        return ExecutableTest(key, key, key, 1, key, "functional", "P1", [{"action": "goto", "value": path}] + checks,
                              {}, "loads", path, False, False)

    results = []

    async def ev(*a):
        return {"artifact_id": "x", "kind": a[2]}

    async def sink(t, raw):
        results.append(raw)

    # localhost is allowed to load (like a whitelisted widget host) but is not first party.
    ctx = ExecutionContext("r", "RUN-T", base, Scope(["127.0.0.1", "localhost"], allow_private=True),
                           ExecutionSettings(retries=0, workers=3, session_spacing_ms=400), ev, sink, lambda: False)
    asyncio.run(PlaywrightAdapter().execute([test("NOISY", "/"), test("BROKEN", "/broken"), test("LIMITED", "/limited")], ctx))
    by = {r["test_id"]: r for r in results if r["is_final"]}

    noisy = by["NOISY"]
    assert noisy["status"] == "PASSED", noisy["error_message"]
    assert noisy["environment"]["platform"] == "shopify"
    origins = {(o["kind"], o["origin"]) for o in noisy["observations"]}
    assert ("request", "platform_telemetry") in origins  # the monorail 503
    assert ("console", "third_party") in origins and ("console", "platform") in origins

    broken = by["BROKEN"]
    assert broken["status"] == "FAILED"
    assert "initCart" in broken["error_message"] and broken["error_type"] == "Application"
    assert len(broken["console_errors"]) == 1
    assert broken.get("confirmed_by_rerun") and broken["attempt"] == 2  # re-run once before it counts as confirmed

    limited = by["LIMITED"]
    assert limited["status"] == "ENVIRONMENT" and limited["error_type"] == "Environment"
    assert "429" in limited["error_message"]

    # A regular desktop browser profile, and sessions paced even with three parallel workers.
    docs = sorted(_Site.document_requests)
    # incl. the confirmation run and the independent re-check (a plain visit in a fresh session)
    assert len(docs) == 5 and sum(1 for _, path, _ in docs if path == "/broken") == 3
    assert all("HeadlessChrome" not in ua and "Chrome/" in ua for _, _, ua in docs)
    gaps = [b[0] - a[0] for a, b in zip(docs, docs[1:])]
    # Sessions start >= 320 ms apart (400 ms +/- 20%); request arrival adds browser start-up jitter, so allow slack.
    # Without pacing the three documents arrive within a few milliseconds of each other.
    assert min(gaps) >= 0.2, gaps


def test_user_agent_drops_headless_marker_only():
    from app.services.execution.browser import realistic_user_agent

    ua = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/131.0.6778.33 Safari/537.36"
    assert realistic_user_agent(ua) == ua.replace("HeadlessChrome/", "Chrome/")
    assert realistic_user_agent("") == ""


def test_session_pacing_spaces_parallel_session_starts():
    import asyncio

    from app.services.execution.playwright_adapter import PlaywrightAdapter

    adapter = PlaywrightAdapter()
    starts: list[float] = []

    async def session():
        await adapter._pace(200)
        starts.append(time.monotonic())

    async def main():
        await asyncio.gather(*(session() for _ in range(4)))

    asyncio.run(main())
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert len(gaps) == 3 and min(gaps) >= 0.15, gaps
