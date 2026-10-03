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


def test_access_control_claims_without_observed_login_pages_need_review(scope):
    steps = [{"action": "goto", "value": "/"}, {"action": "assert_visible", "locator": {"strategy": "css", "value": "body"}}]
    public = {"pages": [{"route": "/", "requires_auth": False, "elements": []}]}
    spec = {"title": "Access control enforcement for home page (age verification)", "steps": steps}
    # A false premise is a hypothesis for review (audit item 5), not a hard rejection.
    rep = validate_test(json.loads(json.dumps(spec)), public, scope, "http://localhost:8088")[1]
    assert rep.hypothesis and rep.needs_review and not rep.blocking
    ok = {"title": "Login rejected with wrong password", "steps": steps}
    assert not validate_test(ok, public, scope, "http://localhost:8088")[1].needs_review


def test_rule_based_suite_keeps_every_condition_before_dedupe(app_map, monkeypatch):
    """Acceptance run 2026-10-03: a priority cut at 80 removed the security-headers and keyboard audits."""
    from app.services.generation import generator

    captured = {}
    real = generator.generate_heuristic

    def spy(m, *, has_credentials, max_tests, coverage=None):
        captured["max"] = max_tests
        return real(m, has_credentials=has_credentials, max_tests=max_tests, coverage=coverage)

    monkeypatch.setattr(generator, "generate_heuristic", spy)
    monkeypatch.setattr(generator, "heuristic_record", lambda *a, **k: type("G", (), {"id": "g"})())
    out = generator.generate_tests(None, app_map=app_map, requirements=[], prior_failures=[], existing_titles=[], org_id="o",
                                   project_id="p", job_id=None, max_tests=40, has_credentials=False)
    assert captured["max"] >= 300
    titles = {c.spec.title for c in out.candidates}
    assert "Security headers & HTTPS" in titles and "Keyboard-only navigation works" in titles
