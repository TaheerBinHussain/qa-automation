"""HTTP API request/response models. Secret material is write-only: it never appears in any response model."""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, HttpUrl, field_validator

from app.models.enums import AuthType, ProjectMode, Role


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------------- Auth ----------------
class SignupIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=10, max_length=200)
    full_name: str = Field(default="", max_length=200)
    organization_name: str = Field(min_length=2, max_length=200)

    @field_validator("password")
    @classmethod
    def _strength(cls, v: str) -> str:
        classes = sum([any(c.islower() for c in v), any(c.isupper() for c in v), any(c.isdigit() for c in v),
                       any(not c.isalnum() for c in v)])
        if classes < 3:
            raise ValueError("Password must mix at least three of: lowercase, uppercase, digits, symbols")
        return v


class LoginIn(BaseModel):
    email: EmailStr
    password: str
    org_id: str | None = None


class PasswordChangeIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=10, max_length=200)
    refresh_token: str | None = None  # API clients: the session to keep; every other session is signed out

    @field_validator("new_password")
    @classmethod
    def _strength(cls, v: str) -> str:
        return SignupIn._strength(v)


class RefreshIn(BaseModel):
    refresh_token: str


class TokenOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_at: datetime
    org_id: str
    role: str


class UserOut(ORM):
    id: str
    email: str
    full_name: str
    created_at: datetime


class MeOut(BaseModel):
    user: UserOut | None
    org: dict
    role: str
    memberships: list[dict]


# ---------------- Org / members / API keys ----------------
class OrgUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=200)
    retention_days: int | None = Field(default=None, ge=1, le=3650)


class MemberIn(BaseModel):
    email: EmailStr
    role: Role = Role.VIEWER
    full_name: str = ""


class MemberUpdate(BaseModel):
    role: Role


class ApiKeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    role: Role = Role.EDITOR
    expires_in_days: int | None = Field(default=None, ge=1, le=730)


# ---------------- Projects ----------------
class OriginRulesIn(BaseModel):
    """Which requests and console messages belong to the site under test (see services/execution/origin.py)."""

    model_config = ConfigDict(extra="forbid")

    platform: Literal["auto", "shopify", "none"] = "auto"
    first_party_hosts: list[str] = Field(default_factory=list, max_length=50)
    third_party_hosts: list[str] = Field(default_factory=list, max_length=200)
    telemetry_patterns: list[str] = Field(default_factory=list, max_length=100)
    ignore_console_patterns: list[str] = Field(default_factory=list, max_length=100)

    @field_validator("telemetry_patterns", "ignore_console_patterns")
    @classmethod
    def _valid_regexes(cls, v: list[str]) -> list[str]:
        for p in v:
            try:
                re.compile(p)
            except re.error as exc:
                raise ValueError(f"invalid regular expression {p!r}: {exc}") from exc
        return v


class SafeModeIn(BaseModel):
    """Limits for production targets (environment_type=production)."""

    model_config = ConfigDict(extra="forbid")

    max_form_submissions: int = Field(default=5, ge=0, le=200)
    # e.g. "qa@yourstore.com" (plus-addressed per execution) or "qa+{unique}@yourstore.com"
    test_email: str = Field(default="", max_length=200, pattern=r"^$|^[^\s@]+@[^\s@]+\.[A-Za-z]{2,}$")
    allow_login_attempts: bool = False
    # Completing purchases/payments: ignored on production targets; elsewhere an explicit admin decision.
    allow_purchases: bool = False
    allow_security_probes: bool = False
    allow_data_creation: bool = False
    allow_validation_submits: bool = False  # invalid or empty form submits may reach production


class ViewportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(default="", max_length=40)
    width: int = Field(ge=240, le=3840)
    height: int = Field(ge=240, le=2400)


class AuditsIn(BaseModel):
    """Which standard audits test generation adds (all on by default)."""
    model_config = ConfigDict(extra="forbid")
    accessibility: bool = True
    performance: bool = True
    seo: bool = True
    security: bool = True
    links: bool = True
    images: bool = True
    responsive: bool = True
    keyboard: bool = True


class CoverageIn(BaseModel):
    """What a run covers (Part 6). Anything not selected is listed under 'Not tested' in the report."""
    model_config = ConfigDict(extra="forbid")
    browsers: list[Literal["chromium", "firefox", "webkit"]] = Field(default_factory=lambda: ["chromium"], min_length=1)
    viewports: list[ViewportIn] = Field(default_factory=list, max_length=4)
    audits: AuditsIn = Field(default_factory=AuditsIn)
    accessibility_scope: Literal["key_pages", "per_template"] = "per_template"


class OverlaysIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dismiss: bool = True
    cookie_choice: Literal["reject", "accept"] = "reject"
    confirm_age_gate: bool = False
    click_selectors: list[str] = Field(default_factory=list, max_length=10)


class ProjectSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    screenshot_every_step: bool | None = None
    trace_on_failure: bool | None = None
    video_enabled: bool | None = None
    retries: int | None = Field(default=None, ge=0, le=5)
    retry_on: list[Literal["Timeout", "Environment", "Locator", "Application", "Assertion", "Unknown"]] | None = None
    workers: int | None = Field(default=None, ge=1, le=16)
    step_timeout_ms: int | None = Field(default=None, ge=1000, le=120000)
    test_timeout_ms: int | None = Field(default=None, ge=5000, le=1800000)
    navigation_timeout_ms: int | None = Field(default=None, ge=1000, le=120000)
    allow_destructive: bool | None = None
    # Generated tests are approved automatically ("auto-approved"). Turn this on to hold them for a person's approval.
    review_before_run: bool | None = None
    max_tests_per_generation: int | None = Field(default=None, ge=1, le=300)
    max_tests_per_condition: int | None = Field(default=None, ge=1, le=100)
    ai_enabled: bool | None = None  # False = AI turned off on purpose (rule-based tests and analysis only)
    auto_allow_asset_hosts: bool | None = None  # load fonts/styles/scripts/images from other hosts (GET only)
    auto_allow_site_hosts: bool | None = None  # the page's own requests to sister hosts of the same registered domain
    ai_budget_usd_per_run: float | None = Field(default=None, ge=0, le=100)  # 0 also turns AI off
    max_ai_tests_per_run: int | None = Field(default=None, ge=0, le=300)
    report_title: str | None = Field(default=None, max_length=120)
    overlays: OverlaysIn | None = None
    coverage: CoverageIn | None = None
    samples_per_template: int | None = Field(default=None, ge=1, le=50)
    discovery_max_seconds: int | None = Field(default=None, ge=60, le=7200)  # client-facing title; empty = project name
    auto_analyze: bool | None = None
    auto_report: bool | None = None
    origin_rules: OriginRulesIn | None = None
    environment_type: Literal["production", "staging", "development"] | None = None
    safe_mode: SafeModeIn | None = None
    session_spacing_ms: int | None = Field(default=None, ge=0, le=60000)
    user_agent_suffix: str | None = Field(default=None, max_length=100, pattern=r"^[\w ./;:()+-]*$")
    locale: str | None = Field(default=None, pattern=r"^[a-z]{2,3}(-[A-Z]{2})?$")


class ProjectIn(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    description: str = Field(default="", max_length=5000)
    mode: ProjectMode = ProjectMode.DISCOVER_AND_TEST
    url: HttpUrl | None = None  # convenience: creates default environment + target
    environment_name: str = "default"


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    mode: ProjectMode | None = None
    settings: ProjectSettings | None = None
    retention_days: int | None = Field(default=None, ge=1, le=3650)
    archived: bool | None = None


class ProjectOut(ORM):
    id: str
    name: str
    description: str
    mode: str
    settings: dict
    retention_days: int | None
    archived: bool
    created_at: datetime
    updated_at: datetime


class ProjectMemberIn(BaseModel):
    user_id: str
    role: Role


# ---------------- Environments / targets ----------------
class EnvironmentIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    base_url: HttpUrl
    browser: Literal["chromium", "firefox", "webkit"] = "chromium"
    viewport_width: int = Field(default=1366, ge=320, le=3840)
    viewport_height: int = Field(default=768, ge=480, le=2160)
    is_default: bool = False
    credential_id: str | None = None
    variables: dict[str, str] = Field(default_factory=dict)


class EnvironmentUpdate(BaseModel):
    name: str | None = None
    base_url: HttpUrl | None = None
    browser: Literal["chromium", "firefox", "webkit"] | None = None
    viewport_width: int | None = Field(default=None, ge=320, le=3840)
    viewport_height: int | None = Field(default=None, ge=480, le=2160)
    is_default: bool | None = None
    credential_id: str | None = None
    variables: dict[str, str] | None = None


class EnvironmentOut(ORM):
    id: str
    project_id: str
    name: str
    base_url: str
    browser: str
    viewport_width: int
    viewport_height: int
    is_default: bool
    credential_id: str | None
    variables: dict


class TargetIn(BaseModel):
    environment_id: str
    url: HttpUrl
    target_type: Literal["public_url", "private_url"] = "public_url"
    allowed_domains: list[str] = Field(default_factory=list, max_length=50)
    excluded_paths: list[str] = Field(default_factory=list, max_length=100)
    max_pages: int = Field(default=25, ge=1, le=500)
    max_depth: int = Field(default=3, ge=0, le=10)
    respect_robots: bool = True
    allow_form_probing: bool = True
    allow_destructive_discovery: bool = False


class TargetUpdate(BaseModel):
    url: HttpUrl | None = None
    target_type: Literal["public_url", "private_url"] | None = None
    allowed_domains: list[str] | None = Field(default=None, max_length=50)
    excluded_paths: list[str] | None = Field(default=None, max_length=100)
    max_pages: int | None = Field(default=None, ge=1, le=500)
    max_depth: int | None = Field(default=None, ge=0, le=10)
    respect_robots: bool | None = None
    allow_form_probing: bool | None = None
    allow_destructive_discovery: bool | None = None


class AuthorizeIn(BaseModel):
    confirm: bool
    statement: str = Field(min_length=10, max_length=2000)


class TargetOut(ORM):
    id: str
    project_id: str
    environment_id: str
    url: str
    target_type: str
    allowed_domains: list
    excluded_paths: list
    max_pages: int
    max_depth: int
    respect_robots: bool
    allow_form_probing: bool
    allow_destructive_discovery: bool
    authorization_confirmed: bool
    authorization_statement: str
    authorization_confirmed_by: str | None
    authorization_confirmed_at: datetime | None
    verification_token: str
    verified_at: datetime | None
    created_at: datetime


# ---------------- Credentials ----------------
class CredentialIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    auth_type: AuthType
    # write-only secret material
    username: str | None = Field(default=None, max_length=500)
    password: str | None = Field(default=None, max_length=2000)
    token: str | None = Field(default=None, max_length=8000)
    cookies: list[dict[str, Any]] | None = None
    storage_state: dict[str, Any] | None = None
    # non-secret configuration
    login_url: str | None = Field(default=None, max_length=2000)
    username_selector: str | None = Field(default=None, max_length=500)
    password_selector: str | None = Field(default=None, max_length=500)
    submit_selector: str | None = Field(default=None, max_length=500)
    success_url_contains: str | None = Field(default=None, max_length=500)
    success_selector: str | None = Field(default=None, max_length=500)
    # A page only signed-in users can see; a saved session is checked against it before tests use it.
    check_url: str | None = Field(default=None, max_length=2000)
    header_name: str | None = Field(default=None, max_length=100)
    environment_id: str | None = None  # attach to environment on creation


class CredentialOut(ORM):
    id: str
    project_id: str
    name: str
    auth_type: str
    config: dict
    has_secret: bool = True
    rotated_at: datetime | None
    last_verified_at: datetime | None
    last_verification_status: str
    created_at: datetime


# ---------------- Requirements ----------------
class RequirementOut(ORM):
    id: str
    project_id: str
    kind: str
    title: str
    filename: str
    content_type: str
    size_bytes: int
    status: str
    error: str
    is_active: bool
    parsed: dict
    created_at: datetime


class RequirementTextIn(BaseModel):
    kind: Literal["prd", "user_stories", "other"] = "user_stories"
    title: str = Field(min_length=1, max_length=300)
    text: str = Field(min_length=10, max_length=400000)


# ---------------- Discovery ----------------
class DiscoveryIn(BaseModel):
    target_id: str | None = None
    auto_generate: bool = False
    # With auto_generate: start a run of the approved tests as soon as they are ready (no manual step in between).
    auto_run: bool = False
    max_tests: int | None = Field(default=None, ge=1, le=300)


class DiscoveryOut(ORM):
    id: str
    project_id: str
    target_id: str
    job_id: str | None
    status: str
    pages_found: int
    elements_found: int
    forms_found: int
    journeys_found: int
    blocked_requests: int
    errors: list
    ai_summary: dict
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime


# ---------------- Tests ----------------
class GenerateIn(BaseModel):
    discovery_run_id: str | None = None
    max_tests: int | None = Field(default=None, ge=1, le=300)
    include_baseline: bool = True
    focus: str = Field(default="", max_length=1000)
    replace_drafts: bool = False


class TestCaseIn(BaseModel):
    __test__ = False
    title: str = Field(min_length=3, max_length=500)
    test_condition: str = Field(default="", max_length=300)
    category: str = "functional"
    priority: str = "P2"
    preconditions: list[str] = Field(default_factory=list)
    steps: list[dict[str, Any]] = Field(min_length=1)
    test_data: dict[str, Any] = Field(default_factory=dict)
    expected_result: str = Field(min_length=3)
    target_url: str = ""
    risk: str = ""
    requires_auth: bool = False
    is_destructive: bool = False
    tags: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.9, ge=0, le=1)


class TestCaseUpdate(BaseModel):
    __test__ = False
    title: str | None = Field(default=None, min_length=3, max_length=500)
    test_condition: str | None = Field(default=None, max_length=300)
    category: str | None = None
    priority: str | None = None
    preconditions: list[str] | None = None
    steps: list[dict[str, Any]] | None = None
    test_data: dict[str, Any] | None = None
    expected_result: str | None = None
    target_url: str | None = None
    risk: str | None = None
    requires_auth: bool | None = None
    is_destructive: bool | None = None
    tags: list[str] | None = None
    change_reason: str = Field(default="edited", max_length=300)


class TestCaseOut(ORM):
    __test__ = False
    id: str
    project_id: str
    test_key: str
    current_version: int
    title: str
    test_condition: str = ""
    category: str
    priority: str
    status: str
    preconditions: list
    steps: list
    test_data: dict
    expected_result: str
    target_url: str
    risk: str
    source: dict
    confidence: float
    origin: str
    tags: list
    is_destructive: bool
    is_enabled: bool
    requires_auth: bool
    inferred_items: list
    validation_issues: list
    conflicts: list
    duplicate_of: str | None
    validated_at: datetime | None
    approved_by: str | None
    approved_at: datetime | None
    approval_mode: str = ""
    generation_id: str | None
    last_result_status: str
    created_at: datetime
    updated_at: datetime


class BulkIdsIn(BaseModel):
    test_case_ids: list[str] = Field(min_length=1, max_length=1000)


# ---------------- Runs ----------------
class RunIn(BaseModel):
    environment_id: str | None = None
    test_case_ids: list[str] | None = None  # default: all approved & enabled
    include_destructive: bool = False
    workers: int | None = Field(default=None, ge=1, le=16)
    retries: int | None = Field(default=None, ge=0, le=5)
    screenshot_every_step: bool | None = None
    video_enabled: bool | None = None
    browser: Literal["chromium", "firefox", "webkit"] | None = None


class RerunIn(BaseModel):
    mode: Literal["failed", "selected", "all"] = "failed"
    test_case_ids: list[str] | None = None
    use_latest_versions: bool = True


class RunOut(ORM):
    id: str
    project_id: str
    run_key: str
    environment_id: str | None
    status: str
    trigger: str
    parent_run_id: str | None
    config: dict
    total: int
    completed: int
    passed: int
    failed: int
    blocked: int
    skipped: int
    environment: int = 0
    progress_message: str
    cancel_requested: bool
    error: str
    started_at: datetime | None
    finished_at: datetime | None
    duration_ms: int
    created_at: datetime


class StepResultOut(ORM):
    step_index: int
    action: str
    description: str
    status: str
    duration_ms: int
    error: str
    url: str
    locator_used: dict
    details: dict = {}
    screenshot_artifact_id: str | None


class EvidenceOut(ORM):
    id: str
    kind: str
    content_type: str
    size_bytes: int
    sha256: str
    step_index: int | None
    meta: dict
    test_result_id: str | None
    created_at: datetime


class ResultOut(ORM):
    id: str
    run_id: str
    test_case_id: str
    test_case_version_id: str
    test_key: str
    test_version: int
    attempt: int
    is_final: bool
    status: str
    duration_ms: int
    failed_step: str
    expected: str
    actual: str
    error_type: str
    error_message: str
    severity: str
    confidence: float
    url: str
    environment: dict
    console_errors: list
    network_failures: list
    blocked_requests: list
    evidence_unavailable_reason: str
    failure_signature: str
    checks_total: int = 0
    checks_passed: int = 0
    checks_failed: int = 0
    checks_not_run: int = 0
    check_failures: list = []
    started_at: datetime | None
    finished_at: datetime | None


class AnalysisOut(ORM):
    id: str
    run_id: str
    test_result_id: str | None
    scope: str
    test_key: str
    classification: str
    summary: str
    expected_vs_actual: str
    root_cause_hypothesis: str
    evidence_refs: list
    confidence: float
    is_uncertain: bool
    cluster_key: str
    details: dict
    provider: str
    model: str
    prompt_version: str
    created_at: datetime


class RecommendationOut(ORM):
    id: str
    analysis_id: str | None
    audience: str
    title: str
    detail: str
    priority: str
    related_test_keys: list
    ai_inferred: bool


class ReportOut(ORM):
    id: str
    project_id: str
    run_id: str
    version: int
    status: str
    summary: dict
    error: str
    has_pdf: bool = False
    has_json: bool = False
    generated_at: datetime | None
    created_at: datetime


class JobOut(ORM):
    id: str
    job_type: str
    status: str
    correlation_id: str
    attempts: int
    max_attempts: int
    progress: int
    progress_message: str
    error: str
    output: dict
    input: dict
    parent_job_id: str | None
    run_id: str | None
    discovery_run_id: str | None
    cancel_requested: bool
    history: list
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


# ---------------- Integrations ----------------
class WebhookIn(BaseModel):
    name: str = Field(default="", max_length=120)
    url: HttpUrl
    events: list[str] = Field(default_factory=list)
    project_id: str | None = None
    secret: str | None = Field(default=None, min_length=16, max_length=200)


class WebhookOut(ORM):
    id: str
    name: str
    url: str
    events: list
    project_id: str | None
    is_active: bool
    last_status: str
    created_at: datetime
