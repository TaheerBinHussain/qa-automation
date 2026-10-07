"""Enumerations shared by models, schemas and services."""
from __future__ import annotations

from enum import Enum


class StrEnum(str, Enum):
    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.value

    @classmethod
    def values(cls) -> list[str]:
        return [m.value for m in cls]


class Role(StrEnum):
    OWNER = "owner"
    ADMIN = "admin"
    EDITOR = "editor"
    VIEWER = "viewer"


ROLE_RANK = {Role.VIEWER: 1, Role.EDITOR: 2, Role.ADMIN: 3, Role.OWNER: 4}


class Plan(StrEnum):
    FREE = "free"
    PRO = "pro"
    ENTERPRISE = "enterprise"


class ProjectMode(StrEnum):
    DISCOVER_AND_TEST = "discover_and_test"  # Mode A
    REQUIREMENTS_CONTEXT = "requirements_context"  # Mode B


class TargetType(StrEnum):
    PUBLIC_URL = "public_url"
    PRIVATE_URL = "private_url"


class AuthType(StrEnum):
    NONE = "none"
    FORM_LOGIN = "form_login"
    HTTP_BASIC = "http_basic"
    BEARER_TOKEN = "bearer_token"
    COOKIES = "cookies"
    STORAGE_STATE = "storage_state"
    RECORDED = "recorded"  # signed in once by a person in the dashboard (Record login)


class RequirementKind(StrEnum):
    PRD = "prd"
    USER_STORIES = "user_stories"
    OPENAPI = "openapi"
    MANUAL_TESTS = "manual_tests"
    CODE_ZIP = "code_zip"
    OTHER = "other"


class JobType(StrEnum):
    DISCOVERY = "DISCOVERY"
    TEST_GENERATION = "TEST_GENERATION"
    TEST_VALIDATION = "TEST_VALIDATION"
    TEST_EXECUTION = "TEST_EXECUTION"
    RESULT_NORMALIZATION = "RESULT_NORMALIZATION"
    FAILURE_ANALYSIS = "FAILURE_ANALYSIS"
    REPORT_GENERATION = "REPORT_GENERATION"
    REQUIREMENT_PROCESSING = "REQUIREMENT_PROCESSING"
    RETENTION_CLEANUP = "RETENTION_CLEANUP"


class JobStatus(StrEnum):
    PENDING = "PENDING"
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    RETRYING = "RETRYING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLING = "CANCELLING"
    CANCELLED = "CANCELLED"


TERMINAL_JOB_STATUSES = {JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED}

# Allowed transitions of the job state machine.
JOB_TRANSITIONS: dict[JobStatus, set[JobStatus]] = {
    JobStatus.PENDING: {JobStatus.QUEUED, JobStatus.CANCELLED, JobStatus.FAILED},
    JobStatus.QUEUED: {JobStatus.RUNNING, JobStatus.CANCELLED, JobStatus.FAILED, JobStatus.CANCELLING},
    JobStatus.RUNNING: {JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.RETRYING, JobStatus.CANCELLING, JobStatus.CANCELLED},
    JobStatus.RETRYING: {JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.FAILED, JobStatus.CANCELLED, JobStatus.CANCELLING},
    JobStatus.CANCELLING: {JobStatus.CANCELLED, JobStatus.FAILED, JobStatus.SUCCEEDED},
    JobStatus.SUCCEEDED: set(),
    JobStatus.FAILED: {JobStatus.QUEUED},  # explicit manual retry
    JobStatus.CANCELLED: {JobStatus.QUEUED},  # explicit resume
}


class TestCategory(StrEnum):
    FUNCTIONAL = "functional"
    VALIDATION = "validation"
    NEGATIVE = "negative"
    BOUNDARY = "boundary"
    NAVIGATION = "navigation"
    SECURITY = "security"
    REGRESSION = "regression"
    AUTHENTICATION = "authentication"
    SESSION = "session"
    ERROR_HANDLING = "error_handling"
    RESPONSIVE = "responsive"
    API = "api"
    ACCESSIBILITY = "accessibility"
    PERFORMANCE = "performance"
    SEO = "seo"
    CONTENT = "content"
    LINKS = "links"


class Priority(StrEnum):
    P0 = "P0"
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"


class TestCaseStatus(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"
    EXECUTING = "executing"
    PASSED = "passed"
    FAILED = "failed"
    BLOCKED = "blocked"
    SKIPPED = "skipped"
    REJECTED = "rejected"


class TestOrigin(StrEnum):
    AI_GENERATED = "ai_generated"
    AI_EXPLORED = "ai_explored"  # guided exploration: built from observed steps, kept after two replays
    HEURISTIC = "heuristic"
    MANUAL = "manual"
    IMPORTED = "imported"
    API_SPEC = "api_spec"


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    NORMALIZING = "normalizing"
    ANALYZING = "analyzing"
    REPORTING = "reporting"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLING = "cancelling"
    CANCELLED = "cancelled"


class ResultStatus(StrEnum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    SKIPPED = "SKIPPED"
    # Could not be evaluated because the environment interfered (rate limiting, bot protection, network outage).
    # Visible in every count, never a product failure.
    ENVIRONMENT = "ENVIRONMENT"


class StepStatus(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"


class ErrorType(StrEnum):
    APPLICATION = "Application"
    ASSERTION = "Assertion"
    ENVIRONMENT = "Environment"
    LOCATOR = "Locator"
    TIMEOUT = "Timeout"
    AUTHENTICATION = "Authentication"
    SCOPE = "Scope"
    QUALITY = "Quality"  # objective audit finding (accessibility, performance, SEO, security headers, links, layout)
    UNVERIFIED = "Unverified"  # only soft expectations (never observed on the site) failed: needs review, not a defect
    INTERMITTENT = "Intermittent"  # failed, then passed when re-run to confirm: needs review, not a confirmed defect
    UNKNOWN = "Unknown"


class Severity(StrEnum):
    CRITICAL = "Critical"
    HIGH = "High"
    MEDIUM = "Medium"
    LOW = "Low"


class FailureClassification(StrEnum):
    APPLICATION_DEFECT = "application_defect"
    TEST_DEFECT = "test_defect"
    ENVIRONMENT_ISSUE = "environment_issue"
    AUTHENTICATION_ISSUE = "authentication_issue"
    LOCATOR_ISSUE = "locator_issue"
    INCONCLUSIVE = "inconclusive"


class EvidenceKind(StrEnum):
    SCREENSHOT = "screenshot"
    TRACE = "trace"
    VIDEO = "video"
    CONSOLE_LOG = "console_log"
    NETWORK_LOG = "network_log"
    DOM_SNAPSHOT = "dom_snapshot"
    RAW_RESULT = "raw_result"
    APP_MAP = "app_map"
    REPORT_PDF = "report_pdf"
    REPORT_JSON = "report_json"
    AI_CONTEXT = "ai_context"
    REQUIREMENT = "requirement"


class UsageKind(StrEnum):
    RUN = "run"
    DISCOVERY = "discovery"
    AI_TOKENS = "ai_tokens"
    AI_CALLS = "ai_calls"
    EXECUTION_MS = "execution_ms"
    TESTS_EXECUTED = "tests_executed"


class WebhookEvent(StrEnum):
    DISCOVERY_COMPLETED = "discovery.completed"
    GENERATION_COMPLETED = "generation.completed"
    RUN_STARTED = "run.started"
    RUN_COMPLETED = "run.completed"
    RUN_FAILED = "run.failed"
    REPORT_READY = "report.ready"
