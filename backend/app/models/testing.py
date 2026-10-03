"""Discovery, AI generation records, test cases and immutable test-case versions."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, IdMixin, TimestampMixin


class DiscoveryRun(IdMixin, TimestampMixin, Base):
    __tablename__ = "discovery_runs"

    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False)
    target_id: Mapped[str] = mapped_column(ForeignKey("targets.id", ondelete="CASCADE"), index=True, nullable=False)
    environment_id: Mapped[str | None] = mapped_column(ForeignKey("environments.id", ondelete="SET NULL"))
    job_id: Mapped[str | None] = mapped_column(String(36))
    status: Mapped[str] = mapped_column(String(20), default="queued", nullable=False)
    pages_found: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    elements_found: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    forms_found: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    journeys_found: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    app_map: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    app_map_key: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    ai_summary: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    errors: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    blocked_requests: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class ApplicationPage(IdMixin, TimestampMixin, Base):
    __tablename__ = "application_pages"

    discovery_run_id: Mapped[str] = mapped_column(ForeignKey("discovery_runs.id", ondelete="CASCADE"), index=True, nullable=False)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False)
    page_key: Mapped[str] = mapped_column(String(20), nullable=False)
    url: Mapped[str] = mapped_column(String(2000), nullable=False)
    route: Mapped[str] = mapped_column(String(2000), nullable=False)
    title: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    depth: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status_code: Mapped[int | None] = mapped_column(Integer)
    page_kinds: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    visible_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    headings: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    forms: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    links: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    console_errors: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    network_errors: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    api_calls: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    screenshot_key: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    requires_auth: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class ApplicationElement(IdMixin, TimestampMixin, Base):
    __tablename__ = "application_elements"

    page_id: Mapped[str] = mapped_column(ForeignKey("application_pages.id", ondelete="CASCADE"), index=True, nullable=False)
    discovery_run_id: Mapped[str] = mapped_column(ForeignKey("discovery_runs.id", ondelete="CASCADE"), index=True, nullable=False)
    element_key: Mapped[str] = mapped_column(String(30), nullable=False)
    element_type: Mapped[str] = mapped_column(String(40), nullable=False)
    tag: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    role: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    accessible_name: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    label: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    test_id: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    placeholder: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    input_type: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    field_name: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    css: Mapped[str] = mapped_column(Text, default="", nullable=False)
    xpath: Mapped[str] = mapped_column(Text, default="", nullable=False)
    locators: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    validation: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    options: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    form_key: Mapped[str] = mapped_column(String(30), default="", nullable=False)
    href: Mapped[str] = mapped_column(String(2000), default="", nullable=False)
    is_destructive: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    visible: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class AIGeneration(IdMixin, TimestampMixin, Base):
    """Reproducibility record for every LLM call: prompt version, model, context hash and stored context/output."""

    __tablename__ = "ai_generations"

    org_id: Mapped[str | None] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[str | None] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    purpose: Mapped[str] = mapped_column(String(40), nullable=False)
    provider: Mapped[str] = mapped_column(String(40), nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(40), nullable=False)
    prompt_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    context_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    context_key: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    output_key: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="succeeded", nullable=False)
    schema_valid: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    output_summary: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    job_id: Mapped[str | None] = mapped_column(String(36))
    run_id: Mapped[str | None] = mapped_column(String(36), index=True)  # set for analysis of a test run
    cost_usd: Mapped[float | None] = mapped_column(Float)  # estimate from token counts; None = price unknown
    cached: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)  # answered from the prompt cache
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class LLMCacheEntry(Base):
    """Answer to an identical prompt (same model, prompt version, input, image and output budget)."""

    __tablename__ = "llm_cache"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    purpose: Mapped[str] = mapped_column(String(40), nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    data: Mapped[dict] = mapped_column(JSONB, nullable=False)
    raw_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    hits: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TestCase(IdMixin, TimestampMixin, Base):
    """Current head of a test case. `test_key` (e.g. TC-0042) is the stable, immutable test_id."""

    __tablename__ = "test_cases"
    __table_args__ = (UniqueConstraint("project_id", "test_key", name="uq_test_case_key"),)
    __test__ = False  # not a pytest class

    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False)
    test_key: Mapped[str] = mapped_column(String(20), nullable=False)
    current_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    current_version_id: Mapped[str | None] = mapped_column(String(36))
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    # What is being verified (e.g. "Verify email format validation"); groups related test cases.
    test_condition: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    category: Mapped[str] = mapped_column(String(40), nullable=False)
    priority: Mapped[str] = mapped_column(String(4), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="draft", nullable=False)
    preconditions: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    steps: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    test_data: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    expected_result: Mapped[str] = mapped_column(Text, default="", nullable=False)
    target_url: Mapped[str] = mapped_column(String(2000), default="", nullable=False)
    risk: Mapped[str] = mapped_column(Text, default="", nullable=False)
    source: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    confidence: Mapped[float] = mapped_column(Float, default=0.5, nullable=False)
    origin: Mapped[str] = mapped_column(String(20), default="ai_generated", nullable=False)
    tags: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    is_destructive: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    requires_auth: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    inferred_items: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    validation_issues: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    conflicts: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    dedupe_hash: Mapped[str] = mapped_column(String(64), default="", index=True, nullable=False)
    duplicate_of: Mapped[str | None] = mapped_column(String(20))
    validated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # "individual" (approved on its own) or "bulk" (selected with others and approved in one action, not reviewed
    # one by one). Reports state which, instead of claiming every test was reviewed by a person.
    approval_mode: Mapped[str] = mapped_column(String(20), default="", nullable=False)
    discovery_run_id: Mapped[str | None] = mapped_column(ForeignKey("discovery_runs.id", ondelete="SET NULL"))
    generation_id: Mapped[str | None] = mapped_column(ForeignKey("ai_generations.id", ondelete="SET NULL"))
    derived_from_result_id: Mapped[str | None] = mapped_column(String(36))
    last_result_status: Mapped[str] = mapped_column(String(20), default="", nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    versions: Mapped[list["TestCaseVersion"]] = relationship(
        back_populates="test_case", cascade="all, delete-orphan", order_by="TestCaseVersion.version"
    )


class TestCaseVersion(IdMixin, Base):
    """Immutable snapshot. Every execution result references exactly one version."""

    __tablename__ = "test_case_versions"
    __table_args__ = (UniqueConstraint("test_case_id", "version", name="uq_test_case_version"),)
    __test__ = False

    test_case_id: Mapped[str] = mapped_column(ForeignKey("test_cases.id", ondelete="CASCADE"), index=True, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    change_reason: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_by_ai: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    generation_id: Mapped[str | None] = mapped_column(String(36))
    prompt_version: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    test_case: Mapped[TestCase] = relationship(back_populates="versions")
