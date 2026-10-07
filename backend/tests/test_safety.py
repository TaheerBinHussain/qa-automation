"""Safe mode for production targets (audit item 32), with the kinds of tests RUN-2026-000021 ran on a live store."""
from dataclasses import dataclass, field

from app.services.execution.actions import DataContext
from app.services.execution.safety import (
    CREATES_DATA,
    LOGIN,
    PROBE,
    SUBMITS_FORM,
    SafetyPolicy,
    classify_test,
    plan_run,
    resolve_test_email,
)

EMAIL = {"strategy": "role", "role": "textbox", "value": "Enter your email"}
SUBSCRIBE = {"strategy": "role", "role": "button", "value": "Subscribe"}


def goto(path="/"):
    return {"action": "goto", "value": path}


def newsletter(value):
    return [goto(), {"action": "fill", "locator": EMAIL, "value": value}, {"action": "click", "locator": SUBSCRIBE},
            {"action": "assert_validation_message"}]


def test_classification_of_what_a_test_does_to_the_site():
    assert classify_test(newsletter("{{unique.email}}")) == {SUBMITS_FORM, CREATES_DATA}  # a real subscriber
    assert classify_test(newsletter("not-an-email")) == {SUBMITS_FORM}  # rejected by validation
    assert classify_test(newsletter("")) == {SUBMITS_FORM}
    wrong_password = [goto("/account/login"), {"action": "fill", "locator": {"strategy": "label", "value": "Email"}, "value": "a@b.co"},
                      {"action": "fill", "locator": {"strategy": "label", "value": "Password"}, "value": "Wrong-Password-123!"},
                      {"action": "click", "locator": {"strategy": "role", "role": "button", "value": "Sign in"}}]
    assert LOGIN in classify_test(wrong_password, category="negative")
    assert LOGIN in classify_test([goto("/login"), {"action": "fill", "value": "{{credential.username}}",
                                                    "locator": {"strategy": "label", "value": "Email"}}])
    xss = [goto("/search"), {"action": "fill", "locator": {"strategy": "role", "role": "searchbox", "value": "Search"},
                             "value": "<script>window.__qa_xss=1</script>"},
           {"action": "press", "value": "Enter", "locator": {"strategy": "role", "role": "searchbox", "value": "Search"}},
           {"action": "assert_no_script_execution"}]
    assert classify_test(xss, category="security") == {PROBE}  # a search is not a form submission
    search = [goto("/search"), {"action": "fill", "locator": {"strategy": "role", "role": "searchbox", "value": "Search"},
                                "value": "NovoFine"}, {"action": "click", "locator": {"strategy": "role", "role": "button", "value": "Search"}}]
    assert classify_test(search) == set()
    cart = [goto("/products/x"), {"action": "click", "locator": {"strategy": "role", "role": "button", "value": "Add to cart"}}]
    # A navigation link is never a form submission (TC-0116 of the acceptance run: "Click 'Contact Us'").
    assert classify_test([goto(), {"action": "click", "description": "Click 'Contact Us'",
                                   "locator": {"strategy": "role", "role": "link", "value": "Contact Us"}}]) == set()
    assert classify_test(cart) == set()
    contact = [goto("/pages/contact"), {"action": "fill", "locator": {"strategy": "label", "value": "Name"}, "value": "QA Tester"},
               {"action": "fill", "locator": {"strategy": "label", "value": "Message"}, "value": "Automated QA test message."},
               {"action": "click", "locator": {"strategy": "role", "role": "button", "value": "Send message"}}]
    assert CREATES_DATA in classify_test(contact)
    assert CREATES_DATA in classify_test([goto(), {"action": "api_request", "method": "POST", "value": "/api/orders"}])


@dataclass
class T:
    test_key: str
    steps: list
    priority: str = "P2"
    category: str = "functional"
    tags: list = field(default_factory=list)


def suite():
    return [T("TC-0001", newsletter("{{unique.email}}"), "P1"),
            T("TC-0002", newsletter("not-an-email"), "P1"),
            T("TC-0003", newsletter(""), "P2"),
            T("TC-0004", newsletter("a@"), "P3"),
            T("TC-0005", [goto("/login"), {"action": "fill", "value": "{{credential.password}}",
                                           "locator": {"strategy": "label", "value": "Password"}}], "P0", "authentication"),
            T("TC-0006", [goto("/search"), {"action": "fill", "value": "<script>window.__qa_xss=1</script>"},
                          {"action": "assert_no_script_execution"}], "P1", "security"),
            T("TC-0007", [goto("/"), {"action": "assert_http_ok"}], "P0")]


def test_production_defaults_protect_the_live_site():
    plan = plan_run(suite(), SafetyPolicy.from_settings("production", {"max_form_submissions": 2}))
    assert "allow_data_creation" in plan.skip["TC-0001"]
    assert "allow_login_attempts" in plan.skip["TC-0005"] and "allow_security_probes" in plan.skip["TC-0006"]
    # Validation-only submissions run with every data-sending request stopped in the browser (client delivery,
    # part 4): nothing reaches the live server, so they need no share of the submission limit.
    assert {"TC-0002", "TC-0003", "TC-0004"} <= plan.block_writes and not {"TC-0002", "TC-0003", "TC-0004"} & set(plan.skip)
    assert "TC-0007" not in plan.skip and plan.submissions_allowed == 0
    assert {"TC-0001", "TC-0002", "TC-0003", "TC-0004"} <= plan.no_retry and "TC-0007" not in plan.no_retry
    assert plan.summary()["skipped"] == 3
    # With the project's opt-in they reach the server and share the limit, highest priority first.
    opted = plan_run(suite(), SafetyPolicy.from_settings("production", {"max_form_submissions": 2,
                                                                        "allow_validation_submits": True}))
    assert "TC-0002" not in opted.skip and "TC-0003" not in opted.skip and "limit reached" in opted.skip["TC-0004"]
    assert opted.submissions_allowed == 2 and not opted.block_writes


def test_opt_ins_and_test_email():
    policy = SafetyPolicy.from_settings("production", {"allow_data_creation": True, "max_form_submissions": 10})
    plan = plan_run(suite(), policy)
    assert "configure a test email" in plan.skip["TC-0001"]  # never subscribe a made-up address to a live store
    policy.test_email = "qa@zahrun.com"
    plan = plan_run(suite(), policy)
    assert "TC-0001" not in plan.skip
    ctx = DataContext(run_key="R", test_key="TC-0001", attempt=1, base_url="https://x", test_email="qa@zahrun.com")
    assert ctx.resolve("{{unique.email}}").startswith("qa+tc-0001-") and ctx.resolve("{{unique.email}}").endswith("@zahrun.com")
    assert resolve_test_email("qa+{unique}@zahrun.com", "abc") == "qa+abc@zahrun.com"


def test_non_production_targets_run_everything_but_never_retry_submissions():
    plan = plan_run(suite(), SafetyPolicy.from_settings("staging", {}))
    assert plan.skip == {} and "TC-0001" in plan.no_retry
    assert SafetyPolicy.from_settings(None, None).safe  # unknown or missing: treated as production


def test_report_states_what_safe_mode_did_not_run():
    from types import SimpleNamespace

    from app.services.reports.builder import not_tested

    run = SimpleNamespace(config={"browser": "chromium", "viewport": "1366x768", "safety": {
        "environment_type": "production", "skipped": 3, "skipped_tests": {
            "TC-1": "Safe mode: login attempts on a production site need opt-in (allow_login_attempts)",
            "TC-2": "Safe mode: this test would create data on the production site (a subscription, message or account)",
            "TC-3": "Safe mode: form submission limit reached (5 per run on a production site)"}}})
    lines = not_tested([], run, [], 0)
    assert any(l.startswith("Safe mode (production): 3 test(s) were not run") and "1 login attempt," in l for l in lines)


def test_loosening_safe_mode_is_an_admin_decision():
    from app.api.routes.projects import _loosens_safety

    prod = {"environment_type": "production", "safe_mode": {"max_form_submissions": 5}}
    assert _loosens_safety(prod, {"environment_type": "staging"})
    assert _loosens_safety({}, {"environment_type": "development"})  # missing = production
    assert _loosens_safety(prod, {"safe_mode": {"allow_data_creation": True}})
    assert _loosens_safety(prod, {"safe_mode": {"max_form_submissions": 50}})
    # Tightening, or setting a test email, is not.
    assert not _loosens_safety(prod, {"safe_mode": {"max_form_submissions": 2, "test_email": "qa@zahrun.com"}})
    assert not _loosens_safety({"environment_type": "staging"}, {"environment_type": "production"})
