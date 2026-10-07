"""Part 5: safe mode for any site - generic data-changing and payment classification."""
from dataclasses import dataclass, field

from app.services.execution.safety import (
    CREATES_DATA,
    PAYMENT,
    SUBMITS_FORM,
    SafetyPolicy,
    classify_test,
    element_facts,
    plan_run,
)


def el(key, etype, name, **kw):
    return {"element_key": key, "element_type": etype, "accessible_name": name, "label": name, **kw}


APP_MAP = {"pages": [
    {"page_key": "P1", "route": "/kontakt", "page_kinds": ["contact"], "elements": [
        el("E1", "input", "Ihr Name", field_name="name"), el("E2", "textarea", "Nachricht", field_name="msg"),
        el("E3", "button", "Absenden"), el("E9", "button", "Kopieren", changes_data=True)],
     "forms": [{"form_key": "F1", "method": "post", "purpose": "contact", "fields": ["E1", "E2"], "submit_element_key": "E3"}]},
    {"page_key": "P2", "route": "/suche", "page_kinds": ["content"], "elements": [
        el("E4", "input", "Suchbegriff", field_name="q"), el("E5", "button", "Los")],
     "forms": [{"form_key": "F2", "method": "get", "purpose": "search", "fields": ["E4"], "submit_element_key": "E5"}]},
    {"page_key": "P3", "route": "/kasse", "page_kinds": ["checkout"], "elements": [
        el("E6", "input", "Kartennummer", field_name="cardnumber"), el("E7", "button", "Weiter")],
     "forms": [{"form_key": "F3", "method": "post", "purpose": "other", "fields": ["E6"], "submit_element_key": "E7"}]},
]}
FACTS = element_facts(APP_MAP)


def step(action, ref=None, value=None, name=""):
    s = {"action": action, "description": name}
    if ref:
        s["locator"] = {"strategy": "role", "role": "button", "value": name, "element_ref": ref}
    if value is not None:
        s["value"] = value
    return s


def test_a_german_contact_form_is_a_data_changing_submission_without_english_words():
    steps = [step("goto", value="/kontakt"), step("fill", "E1", "QA"), step("fill", "E2", "Hallo"), step("click", "E3", name="Absenden")]
    assert classify_test(steps, facts=FACTS) == {SUBMITS_FORM, CREATES_DATA}
    empty = [step("goto", value="/kontakt"), step("click", "E3", name="Absenden")]
    assert classify_test(empty, facts=FACTS) == {SUBMITS_FORM}  # validation only: nothing entered


def test_a_get_search_form_changes_nothing_and_enter_in_a_post_form_submits():
    assert classify_test([step("fill", "E4", "Kaffee"), step("click", "E5", name="Los")], facts=FACTS) == set()
    press = [step("fill", "E1", "QA"), {"action": "press", "value": "Enter",
                                        "locator": {"strategy": "label", "value": "Ihr Name", "element_ref": "E1"}}]
    assert SUBMITS_FORM in classify_test(press, facts=FACTS)


def test_controls_discovery_saw_change_data_are_data_changing():
    assert classify_test([step("click", "E9", name="Kopieren")], facts=FACTS) == {SUBMITS_FORM, CREATES_DATA}


def test_payments_are_recognised_by_fields_forms_providers_and_words():
    assert PAYMENT in classify_test([step("fill", "E6", "4242424242424242")], facts=FACTS)
    assert PAYMENT in classify_test([step("click", "E7", name="Weiter")], facts=FACTS)  # submit of a checkout form
    assert PAYMENT in classify_test([step("goto", value="https://checkout.stripe.com/pay/cs_test")])
    assert PAYMENT in classify_test([step("click", name="Jetzt bezahlen")])
    assert PAYMENT not in classify_test([step("click", name="Add to cart")])


@dataclass
class T:
    test_key: str
    steps: list
    priority: str = "P1"
    category: str = "functional"
    tags: list = field(default_factory=list)


def test_purchases_never_run_unless_a_non_production_project_allows_them():
    pay = T("TC-1", [step("goto", value="/kasse"), step("fill", "E6", "4242424242424242"), step("click", "E7", name="Weiter")])
    for env in ("production", "staging", "development"):
        plan = plan_run([pay], SafetyPolicy.from_settings(env, {}), app_map=APP_MAP)
        assert "purchase or payment" in plan.skip["TC-1"] and "TC-1" in plan.no_retry
    assert not SafetyPolicy.from_settings("production", {"allow_purchases": True}).allow_purchases  # ignored on production
    plan = plan_run([pay], SafetyPolicy.from_settings("staging", {"allow_purchases": True}), app_map=APP_MAP)
    assert "TC-1" not in plan.skip


def test_allowing_purchases_is_an_admin_decision():
    from app.api.routes.projects import _loosens_safety

    assert _loosens_safety({"environment_type": "staging"}, {"safe_mode": {"allow_purchases": True}})


def test_a_form_without_a_method_is_not_assumed_read_only():
    """React and other script-driven forms often have no method attribute and send POST requests."""
    m = {"pages": [{"page_key": "P1", "route": "/checkout", "page_kinds": ["content"],
                    "elements": [el("E1", "input", "First Name", field_name="firstName"), el("E2", "button", "Continue")],
                    "forms": [{"form_key": "F1", "method": "", "purpose": "other", "fields": ["E1"], "submit_element_key": "E2"}]}]}
    steps = [step("fill", "E1", "QA"), step("click", "E2", name="Continue")]
    assert {SUBMITS_FORM, CREATES_DATA} <= classify_test(steps, facts=element_facts(m))


def test_xss_probe_runs_in_html_insertion_contexts():
    from app.services.execution.safety import PROBE
    from app.services.generation.heuristic import XSS_PROBE

    assert "onerror=window.__qa_xss=1" in XSS_PROBE and "<script>" in XSS_PROBE
    assert PROBE in classify_test([step("fill", value=XSS_PROBE)])


def test_a_checkout_details_step_is_data_creation_and_the_final_step_is_a_purchase():
    """Pilot 3 saucedemo: step 1 (name, postcode, "Continue") was skipped as a purchase, hiding its validation defects;
    "Finish" on the overview, the real purchase, was not recognised at all."""
    from app.services.execution.safety import CREATES_DATA, PAYMENT, classify_test, element_facts

    def el(k, t, name, **kw):
        return {"element_key": k, "element_type": t, "accessible_name": name, "text": name, "field_name": name.lower(),
                **kw}
    m = {"pages": [
        {"route": "/checkout-step-one.html", "page_kinds": ["checkout"], "frames": [],
         "elements": [el("E1", "input", "First Name"), el("E2", "input", "Zip"), el("E3", "button", "Continue")],
         "forms": [{"form_key": "F1", "fields": ["E1", "E2"], "submit_element_key": "E3", "submit_name": "Continue",
                    "purpose": "other"}]},
        {"route": "/checkout-step-two.html", "page_kinds": ["checkout"], "frames": [],
         "elements": [el("E4", "button", "Finish"), el("E5", "button", "Cancel")], "forms": []},
        {"route": "/pay", "page_kinds": ["checkout"], "frames": [],
         "elements": [el("E6", "input", "Card number", field_name="cardnumber"), el("E7", "button", "Place order")],
         "forms": [{"form_key": "F2", "fields": ["E6"], "submit_element_key": "E7", "submit_name": "Place order"}]}]}
    facts = element_facts(m)

    def run(*steps):
        return classify_test([{"action": "goto", "value": "/x"}, *steps], facts=facts)
    details = run({"action": "fill", "value": "Quinn", "locator": {"element_ref": "E1"}},
                  {"action": "click", "locator": {"element_ref": "E3"}})
    assert PAYMENT not in details and CREATES_DATA in details
    assert PAYMENT not in run({"action": "click", "locator": {"element_ref": "E3"}})  # empty submit: a validation check
    assert PAYMENT in run({"action": "click", "locator": {"element_ref": "E4"}})  # Finish
    assert PAYMENT not in run({"action": "click", "locator": {"element_ref": "E5"}})  # Cancel
    assert PAYMENT in run({"action": "click", "locator": {"element_ref": "E7"}})  # card form


def test_explored_buttons_that_change_nothing_are_not_form_submissions():
    """Pilot 3 saucedemo: 'Continue Shopping' and 'Checkout' used up the 5-submission limit on production."""
    from app.services.execution.safety import SUBMITS_FORM, classify_test, element_facts

    m = {"pages": [{"route": "/cart.html", "page_kinds": ["cart"], "frames": [], "forms": [],
                    "elements": [{"element_key": "E1", "element_type": "button", "accessible_name": "Checkout",
                                  "text": "Checkout"}],
                    "states": [{"effect": "navigation", "trigger_path": ["E1"], "navigates_to": "/checkout-step-one.html"}]}]}
    facts = element_facts(m)
    click = [{"action": "goto", "value": "/cart.html"}, {"action": "click", "description": "Click 'Checkout'",
                                                         "locator": {"element_ref": "E1"}}]
    assert SUBMITS_FORM not in classify_test(click, facts=facts)
    assert SUBMITS_FORM in classify_test(click, facts={})  # unknown to discovery: the name still decides


def test_a_cached_session_with_an_expired_cookie_is_not_reused_and_its_metadata_is_not_secret():
    """Pilot 3 saucedemo run 2: a 10-minute site session was reused from a 30-minute cache (every test signed out), and
    its origin 'https://...' was registered as a secret, scrubbing the site's address from every result."""
    import time

    from app.core.redaction import redact_text
    from app.services.credentials import session_cookie_expired
    from app.services.secrets import _register_values

    old = {"cookies": [{"name": "session-username", "value": "standard_user-XYZ123", "domain": "www.shop.test",
                        "path": "/", "expires": time.time() - 5}], "origins": [{"origin": "https://www.shop.test",
                                                                                "localStorage": []}]}
    assert session_cookie_expired(old)
    assert not session_cookie_expired({"cookies": [{"name": "s", "value": "v", "expires": time.time() + 3600}]})
    _register_values({"storage_state": old})
    out = redact_text("Opened https://www.shop.test/inventory.html with cookie standard_user-XYZ123")
    assert "https://www.shop.test/inventory.html" in out and "standard_user-XYZ123" not in out


def test_invalid_data_submits_never_reach_a_production_server_by_default():
    """Client delivery, part 4 (release bar round 2: two 'invalid email' submits reached a live site's server). The test
    still runs; its data-sending request is stopped in the browser. The browser's own validation is still checked."""
    import asyncio

    from fastapi import FastAPI, Request
    from fastapi.responses import HTMLResponse, JSONResponse

    from app.services.execution.adapter import ExecutableTest, ExecutionContext, ExecutionSettings
    from app.services.execution.playwright_adapter import PlaywrightAdapter
    from app.services.execution.safety import SafetyPolicy, plan_run
    from app.services.scope import Scope
    from tests.sites.harness import serve

    app, received = FastAPI(docs_url=None), []

    @app.get("/contact", response_class=HTMLResponse)
    def contact():
        return """<html><body><form id="native"><input type="email" name="email" required><button type="submit">Send</button></form>
          <div id="js"><input id="mail" name="mail"><button id="go" onclick="fetch('/api/message', {method: 'POST',
            body: document.getElementById('mail').value}).then(r => r.json()).then(j => document.getElementById('out').textContent = j.error)">
            Submit</button><p id="out"></p></div></body></html>"""

    @app.post("/api/message")
    async def message(request: Request):
        received.append(await request.body())
        return JSONResponse({"error": "Email is not valid"}, status_code=400)

    native = [{"action": "goto", "value": "/contact"},
              {"action": "fill", "value": "not-an-email", "locator": {"strategy": "css", "value": "#native input"}},
              {"action": "click", "description": "Submit", "locator": {"strategy": "css", "value": "#native button"}},
              {"action": "assert_validation_message", "locator": {"strategy": "css", "value": "#native input"}}]
    js = [{"action": "goto", "value": "/contact"},
          {"action": "fill", "value": "not-an-email", "locator": {"strategy": "css", "value": "#mail"}},
          {"action": "click", "description": "Submit", "locator": {"strategy": "css", "value": "#go"}},
          {"action": "assert_text", "value": "not valid", "locator": {"strategy": "css", "value": "#out"}}]
    tests = [ExecutableTest(k, k, k, 1, f"Invalid email rejected ({k})", "validation", "P2", st, {}, "x", "/contact",
                            False, False) for k, st in (("NATIVE", native), ("JS", js))]
    plan = plan_run(tests, SafetyPolicy.from_settings("production", {}))
    assert plan.block_writes == {"NATIVE", "JS"} and not plan.skip
    opted = plan_run(tests, SafetyPolicy.from_settings("production", {"allow_validation_submits": True}))
    assert not opted.block_writes  # the project's opt-in lets them reach the server (counted in the submit limit)
    for t in tests:
        t.block_writes = True
    results = []

    async def ev(*a):
        return {"artifact_id": "x", "kind": a[2]}

    async def sink(test, raw):
        results.append(raw)

    with serve(app) as base:
        ctx = ExecutionContext("r", "RUN-T", base, Scope(["127.0.0.1"], allow_private=True),
                               ExecutionSettings(retries=0, workers=2, session_spacing_ms=0, trace_on_failure=False,
                                                 step_timeout_ms=3000, environment_type="production"),
                               ev, sink, lambda: False)
        asyncio.run(PlaywrightAdapter().execute(tests, ctx))
    by = {r["test_id"]: r for r in results if r["is_final"]}
    assert by["NATIVE"]["status"] == "PASSED"  # the browser refused it; nothing was sent
    assert by["JS"]["status"] == "SKIPPED" and "stopped in the browser" in by["JS"]["error_message"]
    assert received == []  # the production server never saw a submit
