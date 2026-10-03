"""Request and console-message origin classification (audit items 1-3)."""
import pytest

from app.services.execution.origin import (
    BROWSER,
    FIRST_PARTY,
    IGNORED,
    PLATFORM,
    PLATFORM_TELEMETRY,
    THIRD_PARTY,
    UNKNOWN,
    OriginClassifier,
    OriginRules,
    registrable_domain,
)

BASE = "https://www.zahrun.com/"


@pytest.fixture
def shopify() -> OriginClassifier:
    c = OriginClassifier(BASE)
    c.observe_headers({"X-ShopId": "12345", "Content-Type": "text/html"})
    assert c.platform == "shopify"
    return c


def test_registrable_domain():
    assert registrable_domain("www.zahrun.com") == "zahrun.com"
    assert registrable_domain("shop.example.co.uk") == "example.co.uk"
    assert registrable_domain("localhost") == "localhost"


@pytest.mark.parametrize("url,rtype,expected", [
    # Shopify telemetry: the beacon that produced the 503s in RUN-2026-000021.
    ("https://www.zahrun.com/.well-known/shopify/monorail/unstable/produce_batch", "fetch", PLATFORM_TELEMETRY),
    ("https://www.zahrun.com/api/collect", "fetch", PLATFORM_TELEMETRY),
    ("https://monorail-edge.shopifysvc.com/v1/produce", "fetch", PLATFORM_TELEMETRY),
    # Shopify runtime injected into every store.
    ("https://www.zahrun.com/cdn/wpm/b5982071ew7ea472e3p69b68784m.js", "script", PLATFORM),
    ("https://www.zahrun.com/cdn/shopifycloud/portable-wallets/latest/portable-wallets.en.js", "script", PLATFORM),
    ("https://www.zahrun.com/cdn/shopifycloud/checkout-web/assets/c1/Bi.js", "script", PLATFORM),
    ("https://shop.app/pay/hop?analytics_trace_id=1", "document", PLATFORM),
    # The merchant's own theme and files are first party even when served from Shopify's CDN.
    ("https://www.zahrun.com/cdn/shop/t/12/assets/theme.js", "script", FIRST_PARTY),
    ("https://cdn.shopify.com/s/files/1/0001/products/x.jpg", "image", FIRST_PARTY),
    ("https://www.zahrun.com/products/novofine-plus-32g-4mm", "document", FIRST_PARTY),
    ("https://www.zahrun.com/cart/add.js", "fetch", FIRST_PARTY),
    ("https://zahrun.com/", "document", FIRST_PARTY),
    # Third parties named in the audit.
    ("https://trust.conversionbear.com/script?app=trust_badge&shop=zahrun.myshopify.com", "script", THIRD_PARTY),
    ("https://analytics.tiktok.com/api/v2/shopify_pixel", "fetch", THIRD_PARTY),
    ("https://sessions.bugsnag.com/", "fetch", THIRD_PARTY),
    ("https://hcaptcha.com/checksiteconfig?v=1", "xhr", THIRD_PARTY),
    ("https://www.googletagmanager.com/gtag/js?id=G-1", "script", THIRD_PARTY),
    ("chrome-error://chromewebdata/", "document", BROWSER),
])
def test_request_classification_shopify(shopify, url, rtype, expected):
    assert shopify.classify_url(url, rtype) == expected


def test_platform_detected_from_request_urls():
    c = OriginClassifier(BASE)
    assert c.platform == ""
    c.observe_url("https://www.zahrun.com/cdn/shop/t/12/assets/base.css")
    assert c.platform == "shopify"


def test_without_platform_generic_rules_apply():
    c = OriginClassifier("https://app.example.com/")
    assert c.classify_url("https://app.example.com/api/orders", "fetch") == FIRST_PARTY
    assert c.classify_url("https://static.example.com/main.js", "script") == FIRST_PARTY  # same registrable domain
    assert c.classify_url("https://app.example.com/g/collect?v=2", "fetch") == PLATFORM_TELEMETRY
    assert c.classify_url("https://app.example.com/anything", "beacon") == PLATFORM_TELEMETRY
    assert c.classify_url("https://cdn.other.net/lib.js", "script") == THIRD_PARTY
    # Shopify paths mean nothing on a non-Shopify site.
    assert c.classify_url("https://app.example.com/api/collect", "fetch") == FIRST_PARTY


def test_platform_can_be_forced_or_disabled():
    forced = OriginClassifier("https://shop.example.com/", OriginRules(platform="shopify"))
    assert forced.classify_url("https://shop.example.com/.well-known/shopify/monorail/x", "fetch") == PLATFORM_TELEMETRY
    off = OriginClassifier("https://shop.example.com/", OriginRules(platform="none"))
    off.observe_headers({"x-shopid": "1"})
    assert off.platform == ""


def test_project_overrides():
    rules = OriginRules(first_party_hosts=["*.mycdn.net"], third_party_hosts=["widgets.example.com"],
                        telemetry_patterns=[r"/metrics/push", "([invalid"], ignore_console_patterns=["^Known noise"])
    c = OriginClassifier("https://www.example.com/", rules)
    assert c.classify_url("https://img.mycdn.net/a.png", "image") == FIRST_PARTY
    assert c.classify_url("https://widgets.example.com/w.js", "script") == THIRD_PARTY  # beats same-domain rule
    assert c.classify_url("https://www.example.com/metrics/push", "fetch") == PLATFORM_TELEMETRY
    assert c.classify_console({"type": "pageerror", "text": "Known noise: x"}) == IGNORED


# ---------------- console messages ----------------
SW_ERROR = ("Failed to read the 'serviceWorker' property from 'Navigator': Service worker is disabled because the "
            "context is sandboxed and lacks the 'allow-same-origin' flag")


def test_service_worker_sandbox_error_is_platform(shopify):
    # Exact shapes recorded on www.zahrun.com: thrown inside Shopify's custom web-pixel sandbox iframe.
    with_stack = {"type": "pageerror", "text": SW_ERROR,
                  "stack": "SecurityError: " + SW_ERROR + "\n    at <anonymous>:8:15\n    at <anonymous>:10:7\n"
                           "    at async r (https://www.zahrun.com/cdn/wpm/b5982071ew7ea472e3p69b68784m.js:1:2345)"}
    without_stack = {"type": "pageerror", "text": SW_ERROR, "stack": "SecurityError: x\n    at <anonymous>:8:15"}
    assert shopify.classify_console(with_stack) == PLATFORM
    assert shopify.classify_console(without_stack) == PLATFORM
    assert OriginClassifier("https://a.example.com/").classify_console(without_stack) == THIRD_PARTY


@pytest.mark.parametrize("entry,expected", [
    ({"type": "error", "text": "Suppressed error while exporting metrics: TypeError: Failed to fetch at window2.fetch",
      "url": "https://www.zahrun.com/cdn/shopifycloud/shop-js/modules/v2/shop_events_listener.js"}, PLATFORM),
    ({"type": "error", "text": "Provider's accounts list is empty."}, THIRD_PARTY),
    # Seen on all 25 pages of the 2026-10-03 acceptance discovery: the TikTok pixel failing inside Shopify's
    # web-pixel worker (/web-pixels/strict/app/...), not the store's own code.
    ({"type": "pageerror", "text": "Failed to execute 'importScripts' on 'WorkerGlobalScope': The script at "
                                   "'https://analytics.tiktok.com/i18n/pixel/shopify.js?sdkid=X&lib=ttq' failed to load.",
      "stack": "NetworkError: Failed to execute 'importScripts'\n    at t.load (https://www.zahrun.com/web-pixels/strict/app/"
               "web-pixel-404553970@22e92c2ad45662f435e4801458fb78cc.js:1:908)"}, PLATFORM),
    ({"type": "pageerror", "text": "TypeError: e is undefined",
      "stack": "TypeError: e is undefined\n    at t (https://analytics.tiktok.com/i18n/pixel/events.js:2:100)"}, THIRD_PARTY),
    ({"type": "pageerror", "text": "Bugsnag: x",
      "stack": "Error\n    at https://d2wy8f7a9ursnm.cloudfront.net/v7/bugsnag.min.js:1:5"}, THIRD_PARTY),
    ({"type": "pageerror", "text": "ReferenceError: foo is not defined",
      "stack": "ReferenceError: foo is not defined\n    at https://www.zahrun.com/cdn/shop/t/12/assets/theme.js:10:3"}, FIRST_PARTY),
    # Inline script in the site's own document.
    ({"type": "pageerror", "text": "TypeError: x", "stack": "TypeError: x\n    at https://www.zahrun.com/:120:9"}, FIRST_PARTY),
    # Thrown in a library but propagated through the site's own code: the site's bug.
    ({"type": "pageerror", "text": "TypeError: y",
      "stack": "TypeError: y\n    at https://code.jquery.com/jquery.min.js:2:1\n"
               "    at init (https://www.zahrun.com/cdn/shop/t/12/assets/global.js:5:2)"}, FIRST_PARTY),
    ({"type": "error", "text": "Failed to load resource: 403", "url": "chrome-error://chromewebdata/"}, BROWSER),
    ({"type": "pageerror", "text": "Error: eval'd", "stack": "Error\n    at <anonymous>:1:1"}, UNKNOWN),
])
def test_console_classification(shopify, entry, expected):
    assert shopify.classify_console(entry) == expected
