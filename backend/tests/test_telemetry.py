"""Pass/fail rules for 'page loaded / no HTTP errors' and 'no console errors' (audit items 1-4)."""
from app.services.execution.browser import PageTelemetry, rate_limit_reason
from app.services.execution.origin import OriginClassifier

SITE = "https://www.zahrun.com"
SW_ERROR = ("Failed to read the 'serviceWorker' property from 'Navigator': Service worker is disabled because the "
            "context is sandboxed and lacks the 'allow-same-origin' flag")


def _telemetry(doc_status=200, headers=None) -> PageTelemetry:
    c = OriginClassifier(SITE + "/")
    c.observe_headers({"x-shopid": "1"})
    t = PageTelemetry(classifier=c)
    t.last_document_status = doc_status
    t.last_document_headers = headers or {}
    return t


def _req(url, status=None, rtype="fetch", error="", method="GET"):
    return {"method": method, "url": url, "status": status, "error": error, "resource_type": rtype, "t_ms": 0}


def _audit_noise() -> list[dict]:
    """The background noise that failed 45 tests in RUN-2026-000021."""
    return [
        _req(SITE + "/.well-known/shopify/monorail/unstable/produce_batch", 503, method="POST"),
        _req(SITE + "/api/collect", error="net::ERR_ABORTED", method="POST"),
        _req("https://trust.conversionbear.com/script?app=trust_badge", rtype="script", error="net::ERR_BLOCKED_BY_ORB"),
        _req("https://analytics.tiktok.com/api/v2/monitor", error="net::ERR_ABORTED", method="POST"),
        _req("https://sessions.bugsnag.com/", 503, method="POST"),
        _req("https://api.hcaptcha.com/checksiteconfig", 403, rtype="xhr"),
        _req(SITE + "/cdn/shopifycloud/portable-wallets/latest/wallet.js", 404, rtype="script"),
        _req(SITE + "/products/x", error="net::ERR_ABORTED", rtype="fetch"),  # first party, but cancelled by the browser
    ]


def test_background_noise_never_fails_page_loaded():
    t = _telemetry()
    t.requests_failed = _audit_noise()
    assert t.network_failures == []
    assert t.page_load_problems() == ("", [])
    obs = t.observations()
    assert len([o for o in obs if o["kind"] == "request"]) == len(_audit_noise())
    origins = {o["url"].split("?")[0]: o["origin"] for o in obs}
    assert origins[SITE + "/.well-known/shopify/monorail/unstable/produce_batch"] == "platform_telemetry"
    assert origins["https://trust.conversionbear.com/script"] == "third_party"
    assert origins[SITE + "/cdn/shopifycloud/portable-wallets/latest/wallet.js"] == "platform"
    assert t.noise_summary()["request:third_party"] == 4


def test_main_document_and_required_first_party_resources_decide_page_loaded():
    t = _telemetry()
    t.requests_failed = _audit_noise() + [_req(SITE + "/cdn/shop/t/1/assets/theme.js", 404, rtype="script"),
                                          _req(SITE + "/cart/add.js", 500, method="POST"),
                                          _req(SITE + "/cdn/shop/files/logo.png", 404, rtype="image")]
    reason, problems = t.page_load_problems()
    assert reason == ""
    assert problems == [f"required script failed: GET {SITE}/cdn/shop/t/1/assets/theme.js -> 404",
                        f"POST {SITE}/cart/add.js -> 500"]  # the missing image is left to the image audit

    t = _telemetry(doc_status=500)
    assert t.page_load_problems() == ("", ["main document returned HTTP 500"])
    t = _telemetry(doc_status=404)
    assert t.page_load_problems()[1] == ["main document returned HTTP 404"]


def test_rate_limiting_is_an_environment_condition_not_a_defect():
    assert rate_limit_reason(429, {}).startswith("HTTP 429")
    assert "Retry-After" in rate_limit_reason(503, {"Retry-After": "30"})
    assert "bot challenge" in rate_limit_reason(403, {"cf-mitigated": "challenge"})
    assert rate_limit_reason(503, {}) == "" and rate_limit_reason(200, {}) == ""

    t = _telemetry(doc_status=429)
    reason, problems = t.page_load_problems()
    assert reason and problems == []
    t = _telemetry()
    t.requests_failed = [_req(SITE + "/search/suggest.json", 429)]
    reason, problems = t.page_load_problems()
    assert "429" in reason and problems == []


def test_console_errors_count_first_party_uncaught_exceptions_only():
    t = _telemetry()
    t.console = [
        {"type": "pageerror", "text": SW_ERROR, "stack": f"SecurityError\n    at async r ({SITE}/cdn/wpm/b59.js:1:2)", "t_ms": 1},
        {"type": "error", "text": "Suppressed error while exporting metrics: TypeError: Failed to fetch", "url": "", "t_ms": 2},
        {"type": "pageerror", "text": "TypeError: e is undefined",
         "stack": "TypeError\n    at https://analytics.tiktok.com/i18n/pixel/events.js:2:1", "t_ms": 3},
        {"type": "error", "text": "Failed to load resource: net::ERR_BLOCKED_BY_ORB", "url": "https://trust.conversionbear.com/s", "t_ms": 4},
        {"type": "error", "text": "console.error from the theme", "url": SITE + "/cdn/shop/t/1/assets/theme.js", "t_ms": 5},
        {"type": "warning", "text": "third-party warning", "url": "https://hcaptcha.com/1/api.js", "t_ms": 6},
        {"type": "pageerror", "text": "ReferenceError: initCart is not defined",
         "stack": f"ReferenceError\n    at {SITE}/cdn/shop/t/1/assets/cart.js:10:5", "t_ms": 7},
    ]
    assert [c["text"] for c in t.console_errors()] == ["ReferenceError: initCart is not defined"]
    obs = [o for o in t.observations() if o["kind"] == "console"]
    # Everything else is visible as an observation, except third-party warnings (no signal).
    assert {o["text"][:20] for o in obs} == {SW_ERROR[:20], "Suppressed error whi", "TypeError: e is unde",
                                             "Failed to load resou", "console.error from t"}


def test_failed_to_fetch_counts_only_with_a_real_first_party_fetch_failure():
    t = _telemetry()
    t.console = [{"type": "pageerror", "text": "TypeError: Failed to fetch",
                  "stack": f"TypeError\n    at {SITE}/cdn/shop/t/1/assets/global.js:1:1", "t_ms": 1}]
    t.requests_failed = _audit_noise()
    assert t.console_errors() == []
    t.requests_failed.append(_req(SITE + "/cart.js", 500))
    assert len(t.console_errors()) == 1


def test_explicit_api_request_failures_are_first_party_but_assert_their_own_status():
    t = _telemetry()
    t.record_api_failure({"method": "GET", "url": SITE + "/api/collect", "status": 404, "resource_type": "api_test"})
    assert len(t.network_failures) == 1  # the test asked for it, so it is never reclassified as telemetry
    assert t.page_load_problems() == ("", [])
