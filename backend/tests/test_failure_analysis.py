"""Failure classification from the failed step's own evidence (audit items 13a, 14-18), modelled on RUN-2026-000021."""
from app.services.analysis.rules import (
    BUCKET_BLOCKED,
    BUCKET_DEFECT,
    BUCKET_ENV,
    BUCKET_REVIEW,
    BUCKET_TEST,
    FailureFacts,
    classify,
)
from app.services.execution.normalizer import normalize

SITE = "https://www.zahrun.com"


def facts(**kw) -> FailureFacts:
    base = dict(test_key="TC-0001", status="FAILED", error_type="Assertion", platform="shopify", route="/",
                final_url=SITE + "/", test_condition="Verify something", category="functional")
    return FailureFacts(**(base | kw))


# ---------------- item 16: locator problems are test issues, whatever is in the logs ----------------
def test_locator_timeout_is_a_test_issue_even_with_a_server_error_in_the_log():
    # TC-0198: 'Pause slideshow' click timed out while a first-party request happened to fail.
    v = classify(facts(test_key="TC-0198", error_type="Locator", failed_action="click", failed_step_index=3,
                       error_message="click failed: another element (span class=\"announcement-text\") covers it",
                       failed_step_details={"reason": "covered"}, failed_locator="role=button[name='Pause slideshow']",
                       network_failures=[{"method": "POST", "url": SITE + "/cart/add.js", "status": 500}]))
    assert (v.classification, v.bucket, v.decisive) == ("locator_issue", BUCKET_TEST, True)
    assert v.developer_actions == [] and "another element covers it" in v.test_actions[0]
    assert "TC-0198 step 3" in v.test_actions[0]


# ---------------- items 5, 15: false premises, one conclusion per cluster ----------------
def test_hypothesis_tests_are_test_defects_and_share_one_conclusion():
    common = dict(error_type="Assertion", failed_action="assert_url", tags=["needs-review", "hypothesis"],
                  test_condition="Verify access control for protected pages",
                  review_reasons=["Step 2 expects a redirect to login, but discovery loaded that page publicly"])
    refund = classify(facts(test_key="TC-0002", final_url=SITE + "/pages/refund-policy",
                            error_message="Expected URL to contain '/account'", **common))
    catalog = classify(facts(test_key="TC-0007", final_url=SITE + "/collections/all",
                             error_message="Expected URL to contain 'account'", **common))
    assert refund.classification == catalog.classification == "test_defect" and refund.bucket == BUCKET_TEST
    assert refund.cluster_key == catalog.cluster_key  # TC-0002 and TC-0007 got contradictory LLM verdicts in RUN-21
    assert refund.developer_actions == []  # no 'implement authentication middleware on the refund policy page'


# ---------------- outcomes that never judged the product ----------------
def test_environment_and_blocked_outcomes():
    env = classify(facts(status="ENVIRONMENT", error_type="Environment",
                         error_message="Site refused the automated session: HTTP 429 Too Many Requests (rate limited)"))
    assert (env.bucket, env.developer_actions) == (BUCKET_ENV, [])
    cap = classify(facts(status="BLOCKED", error_type="Environment",
                         error_message="Blocked by a CAPTCHA challenge (newassets.hcaptcha.com): automated browsers ..."))
    assert cap.bucket == BUCKET_BLOCKED and "staging store" in cap.test_actions[0]
    creds = classify(facts(status="BLOCKED", error_type="Authentication",
                           error_message="Not run: this test needs a signed-in user ... no test credentials are configured"))
    assert creds.bucket == BUCKET_BLOCKED and creds.classification == "authentication_issue"


# ---------------- item 13a: unverified expectations are resolved with what the site showed ----------------
def test_unverified_expectation_with_a_different_message_is_a_test_defect():
    v = classify(facts(error_type="Unverified", failed_action="assert_validation_message", failed_step_index=4,
                       error_message="Unverified expectation (never observed during discovery): Expected a validation "
                                     "message containing 'already subscribed' on the page",
                       actual="This email has already been used"))
    assert v.bucket == BUCKET_TEST and "This email has already been used" in v.reason
    assert "expect 'This email has already been used'" in v.test_actions[0]


def test_unverified_expectation_with_nothing_shown_needs_review():
    v = classify(facts(error_type="Unverified", failed_action="assert_text",
                       error_message="Unverified expectation (never observed during discovery): Expected page to contain "
                                     "'Invalid email or password'", actual="Login Email Password Sign in"))
    assert v.bucket == BUCKET_REVIEW and v.classification == "inconclusive" and v.developer_actions == []
    assert any("page text at failure" in e for e in v.evidence)


# ---------------- confirmed defects need direct evidence and platform-aware advice (items 17, 18) ----------------
def test_first_party_http_error_is_a_confirmed_defect_with_platform_aware_advice():
    v = classify(facts(error_type="Application", failed_action="assert_http_ok", final_url=SITE + "/cart",
                       error_message="HTTP error observed: POST https://www.zahrun.com/cart/add.js -> 500"))
    assert v.bucket == BUCKET_DEFECT and v.decisive
    assert "POST /cart/add.js returned 500 on /cart" in v.developer_actions[0]
    assert "server" not in v.developer_actions[0].lower().replace("serves", "")  # no 'inspect server logs' on Shopify
    generic = classify(facts(platform="", error_type="Application", failed_action="assert_http_ok",
                             final_url="https://app.example.com/orders",
                             error_message="HTTP error observed: POST https://app.example.com/api/orders -> 500"))
    assert "logs" in generic.developer_actions[0]


def test_first_party_script_error_points_at_the_theme_file():
    v = classify(facts(error_type="Application", failed_action="assert_no_console_errors",
                       error_message="1 uncaught first-party script error(s): ReferenceError: initCart is not defined",
                       console_errors=[{"type": "pageerror", "text": "ReferenceError: initCart is not defined",
                                        "stack": f"ReferenceError\n    at {SITE}/cdn/shop/t/12/assets/cart.js:10:5"}]))
    assert v.bucket == BUCKET_DEFECT
    assert v.developer_actions == ["Fix the theme file assets/cart.js (Online Store > Themes > Edit code): ReferenceError: "
                                   "initCart is not defined at /cdn/shop/t/12/assets/cart.js line 10."]


def test_security_finding_needs_evidence_from_a_security_check():
    # TC-0094: the XSS test failed only on an HTTP check, so it is not a security finding.
    http_only = classify(facts(category="security", error_type="Application", failed_action="assert_http_ok",
                               error_message="HTTP error observed: GET https://www.zahrun.com/search -> 500"))
    assert http_only.bucket == BUCKET_DEFECT and not http_only.security_finding
    xss = classify(facts(category="security", error_type="Application", failed_action="assert_no_script_execution",
                         error_message="Injected script executed: the test payload set window.__qa_xss",
                         check_failures=[{"kind": "security", "error": "Injected script executed"}],
                         final_url=SITE + "/search?q=x"))
    assert xss.security_finding and "| escape" in xss.developer_actions[0]
    # Severity follows the same rule.
    raw = normalize({"status": "FAILED", "failure_kind": "application", "failed_action": "assert_http_ok",
                     "error_message": "HTTP error observed: ..."}, priority="P1", category="security", requires_auth=False)
    assert raw["severity"] == "High"  # not escalated to Critical
    raw = normalize({"status": "FAILED", "failure_kind": "security", "failed_action": "assert_no_script_execution",
                     "error_message": "Injected script executed"}, priority="P1", category="security", requires_auth=False)
    assert raw["severity"] == "Critical"


def test_hard_assertion_is_a_defect_candidate_with_its_own_evidence():
    # TC-0047 after Phase 2: the sort dropdown really does not keep the chosen value.
    v = classify(facts(error_type="Assertion", failed_action="assert_value", failed_step_index=4,
                       failed_step="Step 4: Dropdown reflects selected option", final_url=SITE + "/collections/pen-needles",
                       error_message="Locator expected to have value 'price-ascending'", actual="manual"))
    assert v.bucket == BUCKET_DEFECT and not v.decisive  # the AI may still argue it is the test's fault, with evidence
    assert "check: Locator expected to have value 'price-ascending'" in v.evidence and "actual: manual" in v.evidence
    inferred = classify(facts(error_type="Assertion", failed_action="assert_text", failed_step_index=5,
                              inferred_items=["Step 5: locator text='Cart (1)' not observed in the Application Map"],
                              error_message="Expected element to contain text 'Cart (1)'"))
    assert inferred.bucket == BUCKET_REVIEW


def test_old_results_that_failed_only_on_noise_are_reclassified():
    # RUN-2026-000021 recorded the monorail beacon and third-party console messages as failures.
    beacon = classify(facts(error_type="Application", failed_action="assert_http_ok", final_url=SITE + "/pages/contact",
                            error_message="HTTP error observed: POST https://www.zahrun.com/.well-known/shopify/monorail/unstable/produce_batch -> 503"))
    console = classify(facts(error_type="Application", failed_action="assert_no_console_errors",
                             error_message="4 console error(s): Suppressed error while exporting metrics: TypeError: Failed to fetch",
                             console_errors=[{"type": "error", "text": "Suppressed error while exporting metrics: TypeError: Failed to fetch"}]))
    assert beacon.bucket == console.bucket == BUCKET_ENV and beacon.developer_actions == []
    real = classify(facts(error_type="Application", failed_action="assert_http_ok", final_url=SITE + "/cart",
                          error_message="HTTP error observed: POST https://www.zahrun.com/cart/add.js -> 500"))
    assert real.bucket == BUCKET_DEFECT
