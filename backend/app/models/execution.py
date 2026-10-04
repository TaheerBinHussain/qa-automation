"""Runs, results, step results, evidence, AI analyses, recommendations, reports."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, IdMixin, TimestampMixin


class TestRun(IdMixin, TimestampMixin, Base):
    __tablename__ = "test_runs"
    __test__ = False

    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False)
    run_key: Mapped[str] = mapped_column(String(30), unique=True, nullable=False)
    environment_id: Mapped[str | None] = mapped_column(ForeignKey("environments.id", ondelete="SET NULL"))
    target_id: Mapped[str | None] = mapped_column(ForeignKey("targets.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(20), default="queued", nullable=False)
    trigger: Mapped[str] = mapped_column(String(20), default="manual", nullable=False)
    parent_run_id: Mapped[str | None] = mapped_column(ForeignKey("test_runs.id", ondelete="SET NULL"))
    config: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    completed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    passed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    blocked: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    skipped: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    environment: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # ENVIRONMENT results
    progress_message: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    correlation_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    normalized_key: Mapped[str] = mapped_column(String(500), default="", nullable=False)


class TestResult(IdMixin, TimestampMixin, Base):
    """Observed execution fact. Once `finalized`, a DB trigger forbids modification (AI cannot overwrite)."""

    __tablename__ = "test_results"
    __table_args__ = (UniqueConstraint("run_id", "test_case_id", "profile", "attempt", name="uq_result_attempt"),)
    __test__ = False

    run_id: Mapped[str] = mapped_column(ForeignKey("test_runs.id", ondelete="CASCADE"), index=True, nullable=False)
    test_case_id: Mapped[str] = mapped_column(ForeignKey("test_cases.id", ondelete="CASCADE"), index=True, nullable=False)
    test_case_version_id: Mapped[str] = mapped_column(ForeignKey("test_case_versions.id", ondelete="CASCADE"), nullable=False)
    test_key: Mapped[str] = mapped_column(String(20), nullable=False)
    test_version: Mapped[int] = mapped_column(Integer, nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    # Browser/viewport profile ("firefox-375x812"); '' for the run's single default profile.
    profile: Mapped[str] = mapped_column(String(60), default="", server_default="", nullable=False)
    is_final: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_step: Mapped[str] = mapped_column(Text, default="", nullable=False)
    failed_step_index: Mapped[int | None] = mapped_column(Integer)
    expected: Mapped[str] = mapped_column(Text, default="", nullable=False)
    actual: Mapped[str] = mapped_column(Text, default="", nullable=False)
    error_type: Mapped[str] = mapped_column(String(20), default="", nullable=False)
    error_message: Mapped[str] = mapped_column(Text, default="", nullable=False)
    severity: Mapped[str] = mapped_column(String(10), default="", nullable=False)
    confidence: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    url: Mapped[str] = mapped_column(String(2000), default="", nullable=False)
    environment: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    console_errors: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    network_failures: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    # Recorded but not counted: telemetry, platform and third-party failures, console messages (see execution/origin.py).
    observations: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    blocked_requests: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    evidence_unavailable_reason: Mapped[str] = mapped_column(Text, default="", nullable=False)
    failure_signature: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    # Checks = individual verifications (assert_*/audit_* steps) performed inside this test case.
    checks_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    checks_passed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    checks_failed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    checks_not_run: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    check_failures: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finalized: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    steps: Mapped[list["StepResult"]] = relationship(cascade="all, delete-orphan", order_by="StepResult.step_index")


class StepResult(IdMixin, Base):
    __tablename__ = "step_results"

    test_result_id: Mapped[str] = mapped_column(ForeignKey("test_results.id", ondelete="CASCADE"), index=True, nullable=False)
    step_index: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(String(40), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    url: Mapped[str] = mapped_column(String(2000), default="", nullable=False)
    locator_used: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    details: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)  # audit findings / metrics
    screenshot_artifact_id: Mapped[str | None] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class EvidenceArtifact(IdMixin, TimestampMixin, Base):
    __tablename__ = "evidence_artifacts"

    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False)
    run_id: Mapped[str | None] = mapped_column(ForeignKey("test_runs.id", ondelete="CASCADE"), index=True)
    test_result_id: Mapped[str | None] = mapped_column(ForeignKey("test_results.id", ondelete="CASCADE"), index=True)
    step_index: Mapped[int | None] = mapped_column(Integer)
    discovery_run_id: Mapped[str | None] = mapped_column(ForeignKey("discovery_runs.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    object_key: Mapped[str] = mapped_column(String(500), nullable=False)
    content_type: Mapped[str] = mapped_column(String(120), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    meta: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)


class ResultReview(IdMixin, TimestampMixin, Base):
    """A person's decision on a result the platform could not decide ("needs review"). The observed result stays
    unchanged; reports show the decision, who made it and when."""

    __tablename__ = "result_reviews"
    __table_args__ = (UniqueConstraint("test_result_id", name="uq_result_review"),)

    run_id: Mapped[str] = mapped_column(ForeignKey("test_runs.id", ondelete="CASCADE"), index=True, nullable=False)
    test_result_id: Mapped[str] = mapped_column(ForeignKey("test_results.id", ondelete="CASCADE"), nullable=False)
    decision: Mapped[str] = mapped_column(String(20), nullable=False)  # "defect" (site is wrong) | "test_issue"
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    decided_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class AIAnalysis(IdMixin, TimestampMixin, Base):
    """AI-inferred conclusions. Stored separately from observed facts; never mutates test_results."""

    __tablename__ = "ai_analyses"

    run_id: Mapped[str] = mapped_column(ForeignKey("test_runs.id", ondelete="CASCADE"), index=True, nullable=False)
    test_result_id: Mapped[str | None] = mapped_column(ForeignKey("test_results.id", ondelete="CASCADE"), index=True)
    scope: Mapped[str] = mapped_column(String(20), nullable=False)  # "failure" | "run"
    test_key: Mapped[str] = mapped_column(String(20), default="", nullable=False)
    classification: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    expected_vs_actual: Mapped[str] = mapped_column(Text, default="", nullable=False)
    root_cause_hypothesis: Mapped[str] = mapped_column(Text, default="", nullable=False)
    evidence_refs: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    confidence: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    is_uncertain: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    cluster_key: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    details: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    provider: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    model: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    generation_id: Mapped[str | None] = mapped_column(ForeignKey("ai_generations.id", ondelete="SET NULL"))


class Recommendation(IdMixin, TimestampMixin, Base):
    __tablename__ = "recommendations"

    run_id: Mapped[str] = mapped_column(ForeignKey("test_runs.id", ondelete="CASCADE"), index=True, nullable=False)
    analysis_id: Mapped[str | None] = mapped_column(ForeignKey("ai_analyses.id", ondelete="CASCADE"))
    audience: Mapped[str] = mapped_column(String(20), nullable=False)  # developer | qa
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    detail: Mapped[str] = mapped_column(Text, default="", nullable=False)
    priority: Mapped[str] = mapped_column(String(10), default="medium", nullable=False)
    related_test_keys: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    ai_inferred: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Report(IdMixin, TimestampMixin, Base):
    __tablename__ = "reports"

    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False)
    run_id: Mapped[str] = mapped_column(ForeignKey("test_runs.id", ondelete="CASCADE"), index=True, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    json_key: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    pdf_key: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    summary: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    generated_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    generated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
