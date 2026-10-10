"""Test case persistence with stable IDs and immutable versions (acceptance criteria §24)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models import Project, TestCase, TestCaseVersion
from app.services.generation.validator import ValidationReport, title_key

VERSIONED_FIELDS = ("title", "test_condition", "category", "priority", "preconditions", "steps", "test_data", "expected_result",
                    "target_url", "risk", "source", "confidence", "is_destructive", "requires_auth", "tags",
                    "inferred_items", "conflicts", "validation_issues")

RUNNABLE_STATUSES = ("approved", "executing", "passed", "failed", "blocked", "skipped")


CONDITION_BY_CATEGORY = {
    "functional": "Verify core functionality", "validation": "Verify input validation", "negative": "Verify handling of invalid input",
    "boundary": "Verify input limits and boundary values", "navigation": "Verify navigation", "security": "Verify security controls",
    "regression": "Verify previously failing behaviour", "authentication": "Verify login and authentication",
    "session": "Verify session and logout behaviour", "error_handling": "Verify error handling", "responsive": "Verify responsive layout",
    "api": "Verify API behaviour", "accessibility": "Verify accessibility (WCAG 2.1 AA)", "performance": "Verify page performance",
    "seo": "Verify SEO metadata", "content": "Verify content and media", "links": "Verify links",
}


def condition_for(spec: dict) -> str:
    return CONDITION_BY_CATEGORY.get(spec.get("category", ""), "Verify application behaviour")


def allocate_test_key(db: Session, project_id: str) -> str:
    # Atomic counter increment; keys are never reused, even after deletion.
    counter = db.execute(
        update(Project).where(Project.id == project_id).values(test_counter=Project.test_counter + 1)
        .returning(Project.test_counter)
    ).scalar_one()
    return f"TC-{counter:04d}"


def snapshot(tc: TestCase) -> dict[str, Any]:
    return {f: getattr(tc, f) for f in VERSIONED_FIELDS} | {"test_id": tc.test_key}


def _add_version(db: Session, tc: TestCase, *, reason: str, user_id: str | None, by_ai: bool,
                 generation_id: str | None, prompt_version: str = "") -> TestCaseVersion:
    v = TestCaseVersion(test_case_id=tc.id, version=tc.current_version, snapshot=snapshot(tc), change_reason=reason[:300],
                        created_by=user_id, created_by_ai=by_ai, generation_id=generation_id,
                        prompt_version=prompt_version, created_at=datetime.now(timezone.utc))
    db.add(v)
    db.flush()
    tc.current_version_id = v.id
    return v


def create_test_case(db: Session, project_id: str, spec: dict, *, origin: str, report: ValidationReport | None,
                     generation_id: str | None = None, discovery_run_id: str | None = None, user_id: str | None = None,
                     prompt_version: str = "", reason: str = "created") -> TestCase:
    key = allocate_test_key(db, project_id)
    tc = TestCase(
        project_id=project_id, test_key=key, current_version=1, title=spec["title"][:500], category=spec["category"],
        test_condition=(spec.get("test_condition") or condition_for(spec))[:300],
        priority=report.priority if report else spec.get("priority", "P2"), status="draft",
        preconditions=spec.get("preconditions", []), steps=spec["steps"], test_data=spec.get("test_data", {}),
        expected_result=spec.get("expected_result", ""), target_url=spec.get("target_url", ""), risk=spec.get("risk", ""),
        source=spec.get("source", {}), confidence=report.confidence if report else float(spec.get("confidence", 0.5)),
        origin=origin, tags=spec.get("tags", []), is_destructive=bool(report.is_destructive if report else spec.get("is_destructive")),
        requires_auth=bool(spec.get("requires_auth")), inferred_items=report.inferred_items if report else spec.get("inferred_items", []),
        validation_issues=report.issues if report else [], conflicts=spec.get("conflicts", []),
        dedupe_hash=report.dedupe_hash if report else "", validated_at=datetime.now(timezone.utc) if report else None,
        discovery_run_id=discovery_run_id, generation_id=generation_id,
    )
    # Destructive tests are disabled by default; blocking validation issues also disable.
    tc.is_enabled = not tc.is_destructive and not (report and report.blocking)
    db.add(tc)
    db.flush()
    _add_version(db, tc, reason=reason, user_id=user_id, by_ai=origin in ("ai_generated", "ai_explored"), generation_id=generation_id,
                 prompt_version=prompt_version)
    return tc


def update_test_case(db: Session, tc: TestCase, changes: dict, *, user_id: str | None, reason: str,
                     report: ValidationReport | None = None) -> TestCase:
    """Apply edits and create a new immutable version. Editing an approved test returns it to draft."""
    for k, v in changes.items():
        if k in VERSIONED_FIELDS and v is not None:
            setattr(tc, k, v)
    if report is not None:
        tc.inferred_items = report.inferred_items
        tc.validation_issues = report.issues
        tc.dedupe_hash = report.dedupe_hash
        tc.confidence = report.confidence
        tc.priority = report.priority
        tc.validated_at = datetime.now(timezone.utc)
        # Review flags always reflect the latest validation.
        tc.tags = [t for t in (tc.tags or []) if t not in ("needs-review", "hypothesis")] + report.tags
        if report.is_destructive:
            tc.is_destructive = True
    tc.current_version += 1
    if tc.status in RUNNABLE_STATUSES:
        tc.status = "draft"
        tc.approved_at = None
        tc.approved_by = None
        tc.approval_mode = ""
    _add_version(db, tc, reason=reason, user_id=user_id, by_ai=False, generation_id=None)
    return tc


def existing_hashes(db: Session, project_id: str) -> tuple[dict[str, str], dict[str, str]]:
    rows = db.execute(select(TestCase.dedupe_hash, TestCase.title, TestCase.test_key)
                      .where(TestCase.project_id == project_id, TestCase.deleted_at.is_(None))).all()
    return ({r.dedupe_hash: r.test_key for r in rows if r.dedupe_hash},
            {title_key(r.title): r.test_key for r in rows})


def approve(db: Session, tc: TestCase, *, mode: str = "individual", user_id: str | None = None) -> tuple[bool, str]:
    """Approve a test so it can run. (approved, reason if not). `mode`: "individual" (a person approved this test),
    "bulk" (a person approved several in one action) or "auto" (approved by the platform after validation, with no
    person involved; shown as "auto-approved" wherever the approval is shown). A test flagged for review is never
    approved in bulk or automatically."""
    from urllib.parse import urljoin

    from app.models import Environment, Target
    from app.services.scope import Scope

    if tc.deleted_at:
        return False, "deleted"
    if mode in ("bulk", "auto") and "needs-review" in (tc.tags or []):
        # A hypothesis or a test that cannot act as written must be looked at on its own, never waved through.
        reasons = [i.removeprefix("Needs review: ") for i in tc.validation_issues if i.startswith("Needs review: ")]
        return False, "needs individual review: " + ("; ".join(reasons) or "flagged during validation")
    if tc.validated_at is None:
        return False, "not validated"
    blocking = [i for i in tc.validation_issues if "no assertion" in i or "excluded path" in i or "does not start" in i]
    # Scope is checked again now, not taken from validation time: a DNS failure then must not block the test forever,
    # and a URL outside the allowlist must block it whatever the stored wording.
    target = db.scalars(select(Target).where(Target.project_id == tc.project_id).order_by(Target.created_at)).first()
    if target is not None:
        sc = Scope(allowed_domains=target.allowed_domains, excluded_paths=target.excluded_paths)
        env = db.get(Environment, target.environment_id) if target.environment_id else None
        base = (env.base_url if env else "") or target.url
        for st in tc.steps or []:
            v = str(st.get("value") or "")
            if st.get("action") in ("goto", "api_request") and v and "{{" not in v:
                url = urljoin(base, v)
                if not sc.is_url_allowed(url):
                    blocking.append(f"{v}: {sc.explain(url) or 'outside the allowed scope'}")
                    break
    if blocking:
        return False, "; ".join(blocking)
    if any("[NOT CONVERTED]" in (s.get("description") or "") for s in tc.steps):
        return False, "contains unconverted imported steps; edit them first"
    if mode == "auto" and (tc.is_destructive or not tc.is_enabled):
        return False, "destructive or disabled tests are never approved automatically"
    tc.status = "approved"
    tc.approved_by = user_id
    tc.approved_at = datetime.now(timezone.utc)
    tc.approval_mode = mode
    if not tc.is_destructive:
        tc.is_enabled = True
    return True, ""


def review_before_run(project_settings: dict | None) -> bool:
    """The optional per-project review switch (off by default): generated tests then wait for a person's approval."""
    return bool((project_settings or {}).get("review_before_run", False))
