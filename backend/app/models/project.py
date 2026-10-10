"""Projects, environments, targets, credentials, secrets, requirements."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, IdMixin, TimestampMixin

DEFAULT_PROJECT_SETTINGS: dict = {
    "screenshot_every_step": False,
    "trace_on_failure": True,
    "video_enabled": False,
    "retries": 1,
    "retry_on": ["Timeout", "Environment"],
    "workers": 2,
    "session_spacing_ms": 1500,
    "step_timeout_ms": 10000,
    "test_timeout_ms": 120000,
    "navigation_timeout_ms": 45000,
    "allow_destructive": False,
    # Generated tests are approved by the platform ("auto-approved") so a run needs no manual step. True: hold them for
    # a person's approval instead.
    "review_before_run": False,
    "browsers": ["chromium"],
    "viewports": [{"name": "desktop", "width": 1366, "height": 768}],
    "max_tests_per_generation": 40,
    "max_tests_per_condition": 8,
    # AI cost controls: spend ceiling per run (generation + analysis, USD) and AI-generated tests per generation.
    "ai_enabled": True,
    "auto_allow_asset_hosts": True,
    "auto_allow_site_hosts": True,
    "ai_budget_usd_per_run": 0.25,
    "max_ai_tests_per_run": 30,
    # Safe by default: a target is treated as a live production site unless the project says otherwise.
    "environment_type": "production",
    "safe_mode": {"max_form_submissions": 5, "test_email": "", "allow_login_attempts": False,
                  "allow_security_probes": False, "allow_data_creation": False,
                  "allow_validation_submits": False},
    "auto_analyze": True,
    "auto_report": True,
}


class Project(IdMixin, TimestampMixin, Base):
    __tablename__ = "projects"

    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    mode: Mapped[str] = mapped_column(String(40), default="discover_and_test", nullable=False)
    settings: Mapped[dict] = mapped_column(JSONB, default=lambda: dict(DEFAULT_PROJECT_SETTINGS), nullable=False)
    retention_days: Mapped[int | None] = mapped_column(Integer)
    test_counter: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    archived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    environments: Mapped[list["Environment"]] = relationship(cascade="all, delete-orphan", back_populates="project")
    targets: Mapped[list["Target"]] = relationship(cascade="all, delete-orphan", back_populates="project")


class ProjectMember(IdMixin, TimestampMixin, Base):
    __tablename__ = "project_members"
    __table_args__ = (UniqueConstraint("project_id", "user_id", name="uq_project_member"),)

    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)


class Environment(IdMixin, TimestampMixin, Base):
    __tablename__ = "environments"

    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    base_url: Mapped[str] = mapped_column(String(2000), nullable=False)
    browser: Mapped[str] = mapped_column(String(20), default="chromium", nullable=False)
    viewport_width: Mapped[int] = mapped_column(Integer, default=1366, nullable=False)
    viewport_height: Mapped[int] = mapped_column(Integer, default=768, nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    credential_id: Mapped[str | None] = mapped_column(ForeignKey("credentials.id", ondelete="SET NULL"))
    variables: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)  # non-secret variables only

    project: Mapped[Project] = relationship(back_populates="environments")


class Target(IdMixin, TimestampMixin, Base):
    """A URL under test plus its testing scope and client authorization record."""

    __tablename__ = "targets"

    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False)
    environment_id: Mapped[str] = mapped_column(ForeignKey("environments.id", ondelete="CASCADE"), index=True, nullable=False)
    url: Mapped[str] = mapped_column(String(2000), nullable=False)
    target_type: Mapped[str] = mapped_column(String(30), default="public_url", nullable=False)
    allowed_domains: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    excluded_paths: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    max_pages: Mapped[int] = mapped_column(Integer, default=25, nullable=False)
    max_depth: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    respect_robots: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    allow_form_probing: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    allow_destructive_discovery: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Explicit client authorization (required before any discovery/execution).
    authorization_confirmed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    authorization_statement: Mapped[str] = mapped_column(Text, default="", nullable=False)
    authorization_confirmed_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    authorization_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    authorization_ip: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    # Optional ownership verification via /.well-known/qa-platform-verification.txt
    verification_token: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    project: Mapped[Project] = relationship(back_populates="targets")


class Secret(IdMixin, TimestampMixin, Base):
    """Local secret-store backend. Values are Fernet-encrypted; rows are never serialized to the API."""

    __tablename__ = "secrets"

    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True, nullable=False)
    ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Credential(IdMixin, TimestampMixin, Base):
    """Credential metadata. Secret material lives in the secret store, referenced by `secret_ref`."""

    __tablename__ = "credentials"

    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    auth_type: Mapped[str] = mapped_column(String(30), nullable=False)
    secret_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    config: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)  # non-secret: login_url, selectors
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_verification_status: Mapped[str] = mapped_column(String(40), default="", nullable=False)


class AuthSession(IdMixin, TimestampMixin, Base):
    """Short-lived authenticated browser storage state (cookies/localStorage), encrypted in the secret store."""

    __tablename__ = "auth_sessions"

    credential_id: Mapped[str] = mapped_column(ForeignKey("credentials.id", ondelete="CASCADE"), index=True, nullable=False)
    environment_id: Mapped[str | None] = mapped_column(ForeignKey("environments.id", ondelete="CASCADE"))
    secret_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Requirement(IdMixin, TimestampMixin, Base):
    __tablename__ = "requirements"

    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    title: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    filename: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    content_type: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    object_key: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    extracted_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    parsed: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
