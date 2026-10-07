"""Domain JSON schemas: Application Map, Test Case, step DSL, execution results, AI outputs.

These are the contracts between discovery, AI generation, execution and analysis.
All AI output is validated against these models before it is stored.
"""
from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.enums import FailureClassification, Priority, TestCategory

APP_MAP_SCHEMA_VERSION = "1.0"
TEST_CASE_SCHEMA_VERSION = "1.0"

# --------------------------------------------------------------------------------------
# Locators & step DSL (the ONLY actions the execution engine exposes)
# --------------------------------------------------------------------------------------

LocatorStrategy = Literal["testid", "role", "label", "placeholder", "text", "alt", "title", "css", "xpath"]


class Locator(BaseModel):
    model_config = ConfigDict(extra="ignore")

    strategy: LocatorStrategy
    value: str = Field(default="", max_length=1000)
    role: str | None = None  # for strategy=role: ARIA role; value = accessible name
    exact: bool = False
    element_ref: str | None = None  # App Map element key, e.g. "E-0007"

    @model_validator(mode="after")
    def _role_required(self) -> "Locator":
        if self.strategy != "role" and not self.value.strip():
            raise ValueError(f"locator strategy '{self.strategy}' needs a value")
        if self.strategy == "role" and not self.role:
            # Accept "button:Submit" shorthand; a bare role means "any element with that role".
            if ":" in self.value:
                role, _, name = self.value.partition(":")
                self.role, self.value = role.strip(), name.strip()
            else:
                self.role, self.value = self.value.strip(), ""
        return self


BROWSER_ACTIONS = {
    "goto", "click", "dblclick", "fill", "clear", "type", "select_option", "check", "uncheck", "press", "hover",
    "upload_file", "wait_for", "wait_for_url", "wait", "go_back", "go_forward", "reload", "set_viewport",
    "clear_cookies", "scroll_into_view", "screenshot",
    "assert_visible", "assert_hidden", "assert_text", "assert_not_text", "assert_url", "assert_title",
    "assert_value", "assert_enabled", "assert_disabled", "assert_checked", "assert_unchecked", "assert_count",
    "assert_attribute", "assert_no_console_errors", "assert_http_ok", "assert_validation_message",
    # security: the test's own probe payload sets window.__qa_xss; this checks it never ran
    "assert_no_script_execution",
    # read-only quality audits
    "audit_accessibility", "audit_performance", "audit_seo", "audit_security", "audit_links", "audit_images",
    "audit_keyboard", "assert_no_horizontal_scroll", "assert_in_viewport",
}
# Rule-based functional checks (client delivery, part 3): each performs its own action and judges the result, no AI.
RULE_ACTIONS = {"audit_sort", "audit_price_filter", "audit_add_to_cart", "audit_cart_totals", "audit_field_integrity",
                "audit_search", "audit_home_links", "audit_listing_images", "audit_not_stuck", "audit_form_response"}
RULE_LOCATOR_REQUIRED = {"audit_sort", "audit_price_filter", "audit_add_to_cart", "audit_search", "audit_form_response"}
BROWSER_ACTIONS |= RULE_ACTIONS
AUDIT_ACTIONS = {"audit_accessibility", "audit_performance", "audit_seo", "audit_security", "audit_links", "audit_images",
                 "audit_keyboard", "assert_no_horizontal_scroll", "assert_in_viewport"}
API_ACTIONS = {"api_request"}
ALL_ACTIONS = BROWSER_ACTIONS | API_ACTIONS
LOCATOR_REQUIRED = RULE_LOCATOR_REQUIRED | {
    "click", "dblclick", "fill", "clear", "type", "select_option", "check", "uncheck", "hover", "upload_file",
    "wait_for", "scroll_into_view", "assert_visible", "assert_hidden", "assert_value", "assert_enabled",
    "assert_disabled", "assert_checked", "assert_unchecked", "assert_count", "assert_attribute", "assert_in_viewport",
}
VALUE_REQUIRED = {"goto", "fill", "type", "select_option", "press", "wait_for_url", "assert_url", "assert_title",
                  "upload_file", "api_request"}


class TestStep(BaseModel):
    model_config = ConfigDict(extra="ignore")
    __test__ = False

    action: str
    description: str = Field(default="", max_length=1000)
    locator: Locator | None = None
    fallback_locators: list[Locator] = Field(default_factory=list, max_length=5)
    value: str | None = Field(default=None, max_length=20000)
    timeout_ms: int | None = Field(default=None, ge=100, le=120000)
    # api_request specifics
    method: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    body: Any = None
    expect_status: int | None = None
    # assert_text / assert_not_text without locator => page-level text
    inferred: bool = False  # true when the referenced element/behavior is not in the Application Map
    # The expected value was never observed on the site: a mismatch means "unverified", not an application defect.
    soft: bool = False

    @model_validator(mode="before")
    @classmethod
    def _call_syntax(cls, data: Any) -> Any:
        """Accept 'goto(value=/login)' / "fill('x')" style actions some models emit."""
        if isinstance(data, dict) and isinstance(data.get("action"), str):
            m = re.match(r"^\s*([a-zA-Z_]+)\s*\((.*)\)\s*$", data["action"], re.S)
            if m:
                data = dict(data)
                data["action"] = m.group(1)
                arg = m.group(2).strip()
                kv = re.match(r"^value\s*=\s*(.*)$", arg, re.S)
                arg = (kv.group(1) if kv else arg).strip().strip("'\"")
                if arg and data.get("value") in (None, ""):
                    data["value"] = arg
        return data

    @field_validator("action")
    @classmethod
    def _known_action(cls, v: str) -> str:
        v = (v or "").strip().lower()
        aliases = {"navigate": "goto", "open": "goto", "visit": "goto", "input": "fill", "enter": "fill",
                   "select": "select_option", "tap": "click", "assert_contains": "assert_text",
                   "expect_visible": "assert_visible", "expect_text": "assert_text", "back": "go_back",
                   "forward": "go_forward", "refresh": "reload", "upload": "upload_file"}
        v = aliases.get(v, v)
        if v not in ALL_ACTIONS:
            raise ValueError(f"unsupported action '{v}'")
        return v

    @field_validator("inferred", mode="before")
    @classmethod
    def _inferred_bool(cls, v: Any) -> bool:
        return _coerce_bool(v)

    @field_validator("method")
    @classmethod
    def _method(cls, v: str | None) -> str | None:
        if v is None:
            return v
        v = v.upper()
        if v not in {"GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"}:
            raise ValueError("unsupported HTTP method")
        return v

    @model_validator(mode="after")
    def _requirements(self) -> "TestStep":
        if self.action in LOCATOR_REQUIRED and self.locator is None:
            raise ValueError(f"action '{self.action}' requires a locator")
        if self.action in VALUE_REQUIRED and (self.value is None or self.value == "") and self.action != "fill":
            raise ValueError(f"action '{self.action}' requires a value")
        if self.action == "fill" and self.value is None:
            self.value = ""
        return self


def _coerce_bool(v: Any) -> bool:
    """LLMs sometimes return lists/strings for booleans; interpret them conservatively."""
    if isinstance(v, bool):
        return v
    if v is None:
        return False
    if isinstance(v, (list, tuple, dict, set)):
        return len(v) > 0
    if isinstance(v, (int, float)):
        return v != 0
    return str(v).strip().lower() in {"true", "yes", "y", "1", "required"}


class TestSource(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: Literal["discovered", "requirement", "imported", "combination", "inferred", "regression", "api_spec", "manual"] = "discovered"
    page_refs: list[str] = Field(default_factory=list)
    element_refs: list[str] = Field(default_factory=list)
    requirement_refs: list[str] = Field(default_factory=list)
    journey_refs: list[str] = Field(default_factory=list)
    notes: str = ""


class Conflict(BaseModel):
    model_config = ConfigDict(extra="ignore")

    requirement_ref: str = ""
    requirement_says: str = ""
    observed_behavior: str = ""
    description: str = ""


class TestCaseSpec(BaseModel):
    """Structured test case (spec §6). test_id/status are assigned by the platform, never by the AI."""

    model_config = ConfigDict(extra="ignore")
    __test__ = False

    title: str = Field(min_length=3, max_length=500)
    test_condition: str = Field(default="", max_length=300)  # what is verified, e.g. "Verify email format validation"
    category: str = TestCategory.FUNCTIONAL.value
    priority: str = Priority.P2.value
    preconditions: list[str] = Field(default_factory=list)
    steps: list[TestStep] = Field(min_length=1, max_length=60)
    test_data: dict[str, Any] = Field(default_factory=dict)
    expected_result: str = Field(min_length=3, max_length=4000)
    target_url: str = ""
    risk: str = ""
    source: TestSource = Field(default_factory=TestSource)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    is_destructive: bool = False
    requires_auth: bool = False
    tags: list[str] = Field(default_factory=list)
    inferred_items: list[str] = Field(default_factory=list)
    conflicts: list[Conflict] = Field(default_factory=list)

    @field_validator("is_destructive", "requires_auth", mode="before")
    @classmethod
    def _bools(cls, v: Any) -> bool:
        return _coerce_bool(v)

    @field_validator("confidence", mode="before")
    @classmethod
    def _conf(cls, v: Any) -> float:
        try:
            f = float(str(v).strip().rstrip("%"))
        except (TypeError, ValueError):
            return 0.5
        return max(0.0, min(1.0, f / 100 if f > 1 else f))

    @field_validator("category")
    @classmethod
    def _category(cls, v: str) -> str:
        v = (v or "functional").strip().lower().replace("-", "_").replace(" ", "_")
        aliases = {"security_oriented": "security", "auth": "authentication", "validation_error": "validation",
                   "happy_path": "functional", "error": "error_handling", "viewport": "responsive",
                   "a11y": "accessibility", "wcag": "accessibility", "perf": "performance", "ui": "content",
                   "broken_links": "links", "link": "links", "metadata": "seo", "cross_browser": "responsive"}
        v = aliases.get(v, v)
        return v if v in TestCategory.values() else TestCategory.FUNCTIONAL.value

    @field_validator("priority")
    @classmethod
    def _priority(cls, v: str) -> str:
        v = (v or "P2").strip().upper()
        mapping = {"CRITICAL": "P0", "HIGH": "P1", "MEDIUM": "P2", "LOW": "P3"}
        v = mapping.get(v, v)
        return v if v in Priority.values() else Priority.P2.value

    @field_validator("preconditions", "tags", "inferred_items", mode="before")
    @classmethod
    def _str_list(cls, v: Any) -> list[str]:
        if v is None:
            return []
        if isinstance(v, str):
            return [v] if v.strip() else []
        return [str(x) for x in v if str(x).strip()]


class GeneratedSuite(BaseModel):
    model_config = ConfigDict(extra="ignore")

    test_cases: list[dict[str, Any]] = Field(default_factory=list)
    requirement_conflicts: list[Conflict] = Field(default_factory=list)
    coverage_notes: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------------------
# Execution result (spec §9) — machine readable, before rendering to a report
# --------------------------------------------------------------------------------------


class EvidenceRef(BaseModel):
    artifact_id: str
    kind: str
    object_key: str = ""
    step_index: int | None = None


class ExecutionResult(BaseModel):
    run_id: str
    test_id: str
    test_version: int
    status: Literal["PASSED", "FAILED", "BLOCKED", "SKIPPED", "ENVIRONMENT"]
    duration_ms: int
    failed_step: str = ""
    expected: str = ""
    actual: str = ""
    error_type: str = ""
    severity: str = ""
    evidence: list[EvidenceRef] = Field(default_factory=list)
    evidence_unavailable_reason: str = ""
    confidence: float = 1.0
    timestamp: str
    environment: dict[str, Any] = Field(default_factory=dict)
    attempt: int = 1


# --------------------------------------------------------------------------------------
# AI analysis outputs (spec §10)
# --------------------------------------------------------------------------------------


class FailureAnalysisOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    summary: str = Field(min_length=3)
    expected_vs_actual: str = ""
    classification: str = FailureClassification.INCONCLUSIVE.value
    root_cause_hypothesis: str = ""
    evidence_refs: list[str] = Field(default_factory=list)
    developer_remediation: list[str] = Field(default_factory=list)
    qa_remediation: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.3, ge=0.0, le=1.0)
    is_uncertain: bool = True
    uncertainty_reason: str = ""

    @field_validator("classification")
    @classmethod
    def _cls(cls, v: str) -> str:
        v = (v or "").strip().lower().replace(" ", "_").replace("-", "_").replace("/", "_")
        aliases = {"application": "application_defect", "app_defect": "application_defect", "bug": "application_defect",
                   "product_defect": "application_defect", "test": "test_defect", "environment": "environment_issue",
                   "infrastructure": "environment_issue", "environment_infrastructure_issue": "environment_issue",
                   "authentication": "authentication_issue", "auth_issue": "authentication_issue",
                   "locator": "locator_issue", "unknown": "inconclusive"}
        v = aliases.get(v, v)
        return v if v in FailureClassification.values() else FailureClassification.INCONCLUSIVE.value

    @field_validator("developer_remediation", "qa_remediation", "evidence_refs", mode="before")
    @classmethod
    def _lst(cls, v: Any) -> list[str]:
        if v is None:
            return []
        if isinstance(v, str):
            return [v]
        return [str(x) for x in v]


class FailureCluster(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str
    test_ids: list[str] = Field(default_factory=list)
    common_root_cause: str = ""
    confidence: float = Field(default=0.3, ge=0.0, le=1.0)


class RecommendationOut(BaseModel):
    model_config = ConfigDict(extra="ignore")

    audience: Literal["developer", "qa"] = "developer"
    title: str
    detail: str = ""
    priority: Literal["critical", "high", "medium", "low"] = "medium"
    related_test_ids: list[str] = Field(default_factory=list)

    @field_validator("audience", mode="before")
    @classmethod
    def _aud(cls, v: Any) -> str:
        v = str(v or "developer").lower()
        return "qa" if "qa" in v or "test" in v else "developer"

    @field_validator("priority", mode="before")
    @classmethod
    def _prio(cls, v: Any) -> str:
        v = str(v or "medium").lower()
        return v if v in {"critical", "high", "medium", "low"} else "medium"


class RunAnalysisOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    overall_assessment: str = ""
    clusters: list[FailureCluster] = Field(default_factory=list)
    missing_coverage: list[str] = Field(default_factory=list)
    recommendations: list[RecommendationOut] = Field(default_factory=list)
    confidence: float = Field(default=0.3, ge=0.0, le=1.0)
    uncertain_conclusions: list[str] = Field(default_factory=list)


class DiscoveryInsights(BaseModel):
    model_config = ConfigDict(extra="ignore")

    application_summary: str = ""
    journeys: list[dict[str, Any]] = Field(default_factory=list)
    candidate_scenarios: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)


class ExploreDecision(BaseModel):
    """Guided exploration: ONE next action, on ONE element the platform listed (client delivery, part 2)."""

    model_config = ConfigDict(extra="ignore")

    action: Literal["click", "fill", "select", "press_enter", "done"]
    element: int | None = None
    value: str = Field(default="", max_length=120)
    reason: str = Field(default="", max_length=300)
