import pytest
from pydantic import ValidationError

from app.schemas.domain import FailureAnalysisOutput, TestCaseSpec, TestStep
from app.services.execution.normalizer import classify_error, failure_signature, normalize, severity_for


def test_step_dsl_rejects_unknown_actions_and_missing_locators():
    with pytest.raises(ValidationError):
        TestStep.model_validate({"action": "run_shell", "value": "rm -rf /"})
    with pytest.raises(ValidationError):
        TestStep.model_validate({"action": "click"})
    assert TestStep.model_validate({"action": "navigate", "value": "/"}).action == "goto"
    s = TestStep.model_validate({"action": "click", "locator": {"strategy": "role", "value": "button:Save"}})
    assert s.locator.role == "button" and s.locator.value == "Save"


def test_test_case_normalizes_category_priority():
    t = TestCaseSpec.model_validate({"title": "Checkout works", "category": "Happy Path", "priority": "critical",
                                     "steps": [{"action": "goto", "value": "/"}], "expected_result": "it works"})
    assert t.category == "functional" and t.priority == "P0"


def test_failure_classification_aliases():
    assert FailureAnalysisOutput.model_validate({"summary": "abc", "classification": "bug"}).classification == "application_defect"
    assert FailureAnalysisOutput.model_validate({"summary": "abc", "classification": "???"}).classification == "inconclusive"


def test_error_classification_rules():
    net5 = [{"method": "POST", "url": "http://x/api", "status": 500}]
    assert classify_error("assertion", "x", network_failures=net5, console_errors=[], final_url="", requires_auth=False,
                          step_action="assert_text")[0] == "Application"
    assert classify_error("navigation", "net::ERR_NAME_NOT_RESOLVED", network_failures=[], console_errors=[], final_url="",
                          requires_auth=False, step_action="goto")[0] == "Environment"
    assert classify_error("locator", "Element not found", network_failures=[], console_errors=[], final_url="",
                          requires_auth=False, step_action="click")[0] == "Locator"
    assert classify_error("assertion", "x", network_failures=[], console_errors=[], final_url="http://h/login?next=/",
                          requires_auth=True, step_action="assert_text")[0] == "Authentication"


def test_severity_and_signature():
    assert severity_for("P1", "FAILED", "Application", "functional") == "High"
    assert severity_for("P0", "FAILED", "Locator", "functional") == "High"
    assert severity_for("P3", "PASSED", "", "functional") == ""
    a = failure_signature("Application", "status 500 at id 123", "http://h/p/1", [])
    b = failure_signature("Application", "status 500 at id 456", "http://h/p/2", [])
    assert a == b


def test_normalize_passed_and_failed():
    raw = normalize({"status": "PASSED"}, priority="P1", category="functional", requires_auth=False)
    assert raw["severity"] == "" and raw["confidence"] == 1.0
    raw = normalize({"status": "FAILED", "failure_kind": "application", "error_message": "HTTP 500", "url": "http://h/x",
                     "network_failures": [{"status": 500, "method": "GET", "url": "http://h/x"}]},
                    priority="P2", category="functional", requires_auth=False)
    assert raw["error_type"] == "Application" and raw["severity"] == "High" and raw["failure_signature"]
