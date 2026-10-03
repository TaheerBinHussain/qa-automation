import json

import pytest

from app.schemas.domain import TestCaseSpec
from app.services.generation.heuristic import generate_heuristic, route_template
from app.services.generation.validator import dedupe, validate_test
from app.services.scope import Scope


@pytest.fixture
def scope():
    s = Scope(allowed_domains=["localhost"], allow_private=True)
    s._resolved_ok.add("localhost")
    return s


def test_heuristic_covers_strategy_categories(app_map):
    tests = generate_heuristic(app_map, has_credentials=True)
    cats = {t["category"] for t in tests}
    for c in ("functional", "validation", "negative", "boundary", "navigation", "security", "session", "error_handling",
              "responsive", "authentication", "regression", "accessibility", "performance", "seo", "links", "content"):
        assert c in cats, c
    for t in tests:
        TestCaseSpec.model_validate(t)
        assert t["steps"][0]["action"] in ("goto", "set_viewport")
        assert any(s["action"].startswith(("assert_", "audit_")) for s in t["steps"])


def test_route_templates_collapse_ids():
    assert route_template("/products/12") == "/products/{id}"
    assert route_template("/a/550e8400-e29b-41d4-a716-446655440000/b") == "/a/{id}/b"


def test_validator_labels_invented_elements_as_inferred(app_map, scope):
    spec = TestCaseSpec.model_validate({
        "title": "Uses an element that does not exist", "expected_result": "something happens",
        "steps": [{"action": "goto", "value": "/login"},
                  {"action": "click", "locator": {"strategy": "testid", "value": "ghost-button", "element_ref": "E-9999"}},
                  {"action": "assert_visible", "locator": {"strategy": "testid", "value": "login-submit"}}]}).model_dump()
    spec, rep = validate_test(spec, app_map, scope, "http://localhost:8088")
    assert spec["steps"][1]["inferred"] is True
    assert any("E-9999" in i for i in rep.inferred_items)
    assert spec["steps"][2]["locator"]["element_ref"]  # matched to an observed element
    assert rep.confidence < 0.5


def test_validator_blocks_out_of_scope_and_assertionless(app_map, scope):
    spec = {"title": "Leaves scope", "steps": [{"action": "goto", "value": "https://evil.example.org/"}], "confidence": 0.9}
    _, rep = validate_test(spec, app_map, scope, "http://localhost:8088")
    assert rep.blocking and any("outside" in i for i in rep.issues) and any("no assertion" in i for i in rep.issues)


def test_validator_detects_destructive(app_map, scope):
    spec = {"title": "Delete", "confidence": 0.9, "steps": [{"action": "goto", "value": "/profile"},
            {"action": "click", "description": "Delete account", "locator": {"strategy": "text", "value": "Delete account"}},
            {"action": "assert_http_ok"}]}
    _, rep = validate_test(spec, app_map, scope, "http://localhost:8088")
    assert rep.is_destructive


def test_dedupe_by_steps_and_title(app_map, scope):
    base = {"title": "Open home page", "confidence": 0.9, "steps": [{"action": "goto", "value": "/"}, {"action": "assert_http_ok"}]}
    a = validate_test(json.loads(json.dumps(base)), app_map, scope, "http://localhost:8088")[1]
    b = validate_test(json.loads(json.dumps(base)) | {"title": "Home loads"}, app_map, scope, "http://localhost:8088")[1]
    c = validate_test({**base, "title": "The home page open", "steps": [{"action": "goto", "value": "/about"}, {"action": "assert_http_ok"}]},
                      app_map, scope, "http://localhost:8088")[1]
    dups = dedupe([("a", a), ("b", b), ("c", c)])
    assert dups == {"b": "a", "c": "a"}


def test_validator_blocks_protocol_link_navigation(app_map, scope):
    spec = {"title": "Phone link", "confidence": 0.9, "steps": [{"action": "goto", "value": "/"},
            {"action": "click", "locator": {"strategy": "text", "value": "Call"}}, {"action": "assert_url", "value": "tel:"}]}
    _, rep = validate_test(spec, app_map, scope, "http://localhost:8088")
    assert rep.blocking and any("tel:" in i for i in rep.issues)


def test_access_control_claims_rejected_without_observed_login_pages(scope):
    steps = [{"action": "goto", "value": "/"}, {"action": "assert_visible", "locator": {"strategy": "css", "value": "body"}}]
    public = {"pages": [{"route": "/", "requires_auth": False, "elements": []}]}
    spec = {"title": "Access control enforcement for home page (age verification)", "steps": steps}
    assert validate_test(json.loads(json.dumps(spec)), public, scope, "http://localhost:8088")[1].blocking
    guarded = {"pages": [{"route": "/account", "requires_auth": True, "elements": []}]}
    assert not validate_test(json.loads(json.dumps(spec)), guarded, scope, "http://localhost:8088")[1].blocking
    ok = {"title": "Login rejected with wrong password", "steps": steps}
    assert not validate_test(ok, public, scope, "http://localhost:8088")[1].blocking


def test_analytics_noise_is_not_a_site_error():
    from app.services.execution.browser import PageTelemetry, is_telemetry

    assert is_telemetry("https://shop.example/.well-known/shopify/monorail/unstable/produce_batch")
    assert is_telemetry("https://x.example/p", "beacon") and not is_telemetry("https://shop.example/cart/add.js", "fetch")
    t = PageTelemetry()
    t.console = [{"type": "error", "text": "Suppressed error while exporting metrics: TypeError: Failed to fetch"},
                 {"type": "error", "text": "TypeError: Failed to fetch"}, {"type": "pageerror", "text": "ReferenceError: x"}]
    assert [c["text"] for c in t.console_errors()] == ["ReferenceError: x"]
    t.network_failures = [{"resource_type": "fetch", "status": None}]  # a real failed first-party fetch keeps the error
    assert len(t.console_errors()) == 2
