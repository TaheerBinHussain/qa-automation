"""Requirements, discovery, and test-case lifecycle (generate / regenerate / review / edit / approve / dedupe)."""
from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import ValidationError
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import Principal, get_principal, load_project
from app.db.session import get_db
from urllib.parse import urljoin

from app.models import (
    ApplicationPage,
    DiscoveryRun,
    Environment,
    Job,
    Organization,
    Requirement,
    Target,
    TestCase,
    TestCaseVersion,
    TestResult,
)
from app.models.enums import JobType, Role
from app.schemas.api import (
    BulkIdsIn,
    DiscoveryIn,
    DiscoveryOut,
    GenerateIn,
    JobOut,
    RequirementOut,
    RequirementTextIn,
    TestCaseIn,
    TestCaseOut,
    TestCaseUpdate,
)
from app.schemas.domain import TestCaseSpec
from app.services import jobs as jobsvc
from app.services.audit import audit
from app.services.generation.validator import dedupe, validate_test
from app.services.inputs.code_context import ZipRejected, analyze_zip
from app.services.inputs.manual_import import parse_manual_tests
from app.services.inputs.openapi import extract_endpoints, load_spec
from app.services.inputs.requirements import extract_text, parse_requirements, parse_structured
from app.services.scope import Scope
from app.services.storage import get_storage
from app.services.test_cases import create_test_case, existing_hashes, update_test_case
from app.services.usage import enforce_limit

router = APIRouter(tags=["test design"])
MAX_UPLOAD = 100 * 1024 * 1024


# ------------------------------------------------------------------ requirements (Mode B)
def _process_requirement(db: Session, req: Requirement, data: bytes, org_id: str, user_id: str | None) -> None:
    try:
        if req.kind == "openapi":
            spec = load_spec(req.filename, data)
            req.parsed = extract_endpoints(spec)
            req.extracted_text = f"API spec '{req.parsed.get('title', '')}' with {len(req.parsed['endpoints'])} endpoints"
        elif req.kind == "code_zip":
            req.parsed = analyze_zip(data)
            req.extracted_text = (f"Code context: frameworks={req.parsed['frameworks']}, routes={len(req.parsed['routes'])}, "
                                  f"fields={len(req.parsed['fields'])}")
        elif req.kind == "manual_tests":
            tests = parse_manual_tests(req.filename, data)
            created = _import_tests(db, req, tests, user_id)
            req.parsed = {"imported": created, "count": len(created)}
            req.extracted_text = f"Imported {len(created)} manual test case(s)"
        else:
            structured = parse_structured(req.filename, data)
            text = extract_text(req.filename, req.content_type, data)
            req.extracted_text = text[:400000]
            req.parsed = structured or parse_requirements(text)
        req.status = "processed"
    except (ZipRejected, ValueError, json.JSONDecodeError, KeyError) as exc:
        req.status, req.error = "failed", str(exc)[:1000]
    except Exception as exc:  # malformed documents must not 500 the upload
        req.status, req.error = "failed", f"Could not parse document: {str(exc)[:500]}"


def _import_tests(db: Session, req: Requirement, tests: list[dict], user_id: str | None) -> list[str]:
    target = db.scalars(select(Target).where(Target.project_id == req.project_id)).first()
    env = db.get(Environment, target.environment_id) if target else None
    scope = Scope(allowed_domains=target.allowed_domains if target else [])
    dr = db.scalars(select(DiscoveryRun).where(DiscoveryRun.project_id == req.project_id, DiscoveryRun.status == "completed")
                    .order_by(DiscoveryRun.created_at.desc())).first()
    app_map = dr.app_map if dr else {"pages": []}
    created = []
    for t in tests:
        t.setdefault("source", {})["requirement_refs"] = [f"DOC-{req.id[:8]}"]
        try:
            spec = TestCaseSpec.model_validate(t).model_dump()
        except ValidationError:
            # keep a non-executable placeholder so imported work is never silently dropped
            t["steps"] = [{"action": "screenshot", "description": "[NOT CONVERTED] invalid steps", "inferred": True}]
            spec = TestCaseSpec.model_validate(t).model_dump()
        spec, rep = validate_test(spec, app_map, scope, env.base_url if env else "",
                                  has_credentials=_has_credentials(db, req.project_id))
        tc = create_test_case(db, req.project_id, spec, origin="imported", report=rep, user_id=user_id,
                              reason=f"imported from {req.filename}")
        created.append(tc.test_key)
    return created


@router.get("/projects/{project_id}/requirements", response_model=list[RequirementOut])
def list_requirements(project_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    project = load_project(db, project_id, p)
    return db.scalars(select(Requirement).where(Requirement.project_id == project.id).order_by(Requirement.created_at.desc())).all()


@router.post("/projects/{project_id}/requirements", response_model=RequirementOut, status_code=201)
async def upload_requirement(project_id: str, kind: str = Form(...), title: str = Form(""), file: UploadFile = File(...),
                             p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    project = load_project(db, project_id, p, Role.EDITOR)
    if kind not in ("prd", "user_stories", "openapi", "manual_tests", "code_zip", "other"):
        raise HTTPException(422, "Unsupported requirement kind")
    data = await file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "File too large (max 100 MB)")
    req = Requirement(project_id=project.id, kind=kind, title=title or file.filename or kind, filename=file.filename or "upload",
                      content_type=file.content_type or "", size_bytes=len(data), created_by=p.user_id)
    db.add(req)
    db.flush()
    req.object_key = get_storage().put(f"projects/{project.id}/requirements/{req.id}/{req.filename}", data,
                                       req.content_type or "application/octet-stream").key
    _process_requirement(db, req, data, project.org_id, p.user_id)
    if project.mode == "discover_and_test" and kind in ("prd", "user_stories", "openapi"):
        project.mode = "requirements_context"
    needs_conversion = kind == "manual_tests" and req.status == "processed" and any(
        "needs_conversion" in (t.tags or []) for t in db.scalars(select(TestCase).where(
            TestCase.project_id == project.id, TestCase.test_key.in_((req.parsed or {}).get("imported", []) or [""]))))
    audit(db, action="requirement.uploaded", actor=p.actor(), org_id=p.org_id, project_id=project.id,
          entity_type="requirement", entity_id=req.id, details={"kind": kind, "filename": req.filename, "status": req.status,
                                                                 "size": len(data)})
    db.commit()
    if needs_conversion:
        jobsvc.create_and_enqueue(db, JobType.REQUIREMENT_PROCESSING, org_id=project.org_id, project_id=project.id,
                                  input={"reason": f"convert tests imported from {req.filename}"}, created_by=p.user_id)
    return req


@router.post("/projects/{project_id}/website-upload", status_code=201)
async def upload_website(project_id: str, request: Request, file: UploadFile = File(...), p: Principal = Depends(get_principal),
                         db: Session = Depends(get_db)):
    """Test a website before it is deployed: host the uploaded code (static site or build output) in the isolated
    preview sandbox, analyse its source, and point a new default environment/target at it."""
    from app.api.deps import client_ip
    from app.core.config import settings
    from app.services.sandbox import SandboxError, host_zip

    project = load_project(db, project_id, p, Role.EDITOR)
    if not (file.filename or "").lower().endswith(".zip"):
        raise HTTPException(422, "Upload a .zip archive of the website (source or build output)")
    data = await file.read(150 * 1024 * 1024 + 1)
    try:
        site = host_zip(data, file.filename or "website.zip")
    except SandboxError as exc:
        raise HTTPException(422, str(exc))
    # Keep the archive + code analysis as project context (routes, fields, validation rules).
    req = Requirement(project_id=project.id, kind="code_zip", title=f"Website code: {file.filename}", filename=file.filename or "site.zip",
                      content_type="application/zip", size_bytes=len(data), created_by=p.user_id)
    db.add(req)
    db.flush()
    req.object_key = get_storage().put(f"projects/{project.id}/requirements/{req.id}/{req.filename}", data, "application/zip").key
    _process_requirement(db, req, data, project.org_id, p.user_id)
    req.parsed = {**(req.parsed or {}), "hosted_site": {"site_id": site.site_id, "public_url": site.public_url}}
    for e in db.scalars(select(Environment).where(Environment.project_id == project.id)):
        e.is_default = False
    env = Environment(project_id=project.id, name=f"Uploaded code · {file.filename}"[:100], base_url=site.internal_url.rstrip("/"),
                      is_default=True, variables={"hosted_site_id": site.site_id, "public_url": site.public_url})
    db.add(env)
    db.flush()
    target = Target(project_id=project.id, environment_id=env.id, url=site.internal_url, target_type="hosted_preview",
                    allowed_domains=[settings.preview_internal_host], max_pages=40, max_depth=4, respect_robots=False,
                    authorization_confirmed=True, authorization_confirmed_by=p.user_id,
                    authorization_confirmed_at=datetime.now(timezone.utc), authorization_ip=client_ip(request),
                    authorization_statement=f"Source code uploaded by {p.label} and hosted in the platform's isolated preview sandbox.")
    db.add(target)
    db.flush()
    audit(db, action="website.uploaded", actor=p.actor(), org_id=p.org_id, project_id=project.id, entity_type="target",
          entity_id=target.id, details={"filename": file.filename, "files": site.files, "root": site.root, "spa": site.spa,
                                        "site_id": site.site_id})
    db.commit()
    return {"site_id": site.site_id, "preview_url": site.public_url, "internal_url": site.internal_url, "environment_id": env.id,
            "target_id": target.id, "root": site.root or "/", "single_page_app": site.spa, "files": site.files,
            "notes": site.notes, "code_analysis": {"status": req.status, "frameworks": (req.parsed or {}).get("frameworks", []),
                                                    "routes": len((req.parsed or {}).get("routes", []))}}


@router.post("/projects/{project_id}/requirements/text", response_model=RequirementOut, status_code=201)
def add_requirement_text(project_id: str, body: RequirementTextIn, p: Principal = Depends(get_principal),
                         db: Session = Depends(get_db)):
    project = load_project(db, project_id, p, Role.EDITOR)
    data = body.text.encode()
    req = Requirement(project_id=project.id, kind=body.kind, title=body.title, filename=f"{body.title[:80]}.txt",
                      content_type="text/plain", size_bytes=len(data), created_by=p.user_id)
    db.add(req)
    db.flush()
    req.object_key = get_storage().put(f"projects/{project.id}/requirements/{req.id}/text.txt", data, "text/plain").key
    _process_requirement(db, req, data, project.org_id, p.user_id)
    project.mode = "requirements_context"
    audit(db, action="requirement.added", actor=p.actor(), org_id=p.org_id, project_id=project.id,
          entity_type="requirement", entity_id=req.id, details={"kind": body.kind})
    db.commit()
    return req


@router.patch("/requirements/{req_id}", response_model=RequirementOut)
def toggle_requirement(req_id: str, is_active: bool, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    req = db.get(Requirement, req_id)
    if not req:
        raise HTTPException(404, "Requirement not found")
    load_project(db, req.project_id, p, Role.EDITOR)
    req.is_active = is_active
    audit(db, action="requirement.toggled", actor=p.actor(), org_id=p.org_id, project_id=req.project_id,
          entity_type="requirement", entity_id=req.id, details={"is_active": is_active})
    db.commit()
    return req


@router.delete("/requirements/{req_id}", status_code=204)
def delete_requirement(req_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    req = db.get(Requirement, req_id)
    if not req:
        raise HTTPException(404, "Requirement not found")
    load_project(db, req.project_id, p, Role.EDITOR)
    get_storage().delete_prefix(f"projects/{req.project_id}/requirements/{req.id}/")
    audit(db, action="requirement.deleted", actor=p.actor(), org_id=p.org_id, project_id=req.project_id,
          entity_type="requirement", entity_id=req.id)
    db.delete(req)
    db.commit()


# ------------------------------------------------------------------ discovery
@router.post("/projects/{project_id}/discovery", response_model=JobOut, status_code=202)
def start_discovery(project_id: str, body: DiscoveryIn, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    project = load_project(db, project_id, p, Role.EDITOR)
    target = db.get(Target, body.target_id) if body.target_id else (db.scalars(
        select(Target).join(Environment, Environment.id == Target.environment_id)
        .where(Target.project_id == project.id, Environment.is_default.is_(True)).order_by(Target.created_at.desc())).first()
        or db.scalars(select(Target).where(Target.project_id == project.id).order_by(Target.created_at)).first())
    if not target or target.project_id != project.id:
        raise HTTPException(422, "Add a target URL first")
    if not target.authorization_confirmed:
        raise HTTPException(409, "Testing authorization for this target has not been confirmed")
    active = db.scalars(select(DiscoveryRun).where(DiscoveryRun.project_id == project.id,
                                                   DiscoveryRun.status.in_(["queued", "running"]))).first()
    if active:
        raise HTTPException(409, "A discovery run is already in progress")
    enforce_limit(db, db.get(Organization, project.org_id), "discovery")
    dr = DiscoveryRun(project_id=project.id, target_id=target.id, environment_id=target.environment_id, status="queued",
                      created_by=p.user_id)
    db.add(dr)
    db.flush()
    job = jobsvc.create_job(db, JobType.DISCOVERY, org_id=project.org_id, project_id=project.id, discovery_run_id=dr.id,
                            input={"auto_generate": body.auto_generate, "max_tests": body.max_tests}, created_by=p.user_id)
    dr.job_id = job.id
    audit(db, action="discovery.started", actor=p.actor(), org_id=p.org_id, project_id=project.id,
          entity_type="discovery_run", entity_id=dr.id, details={"target": target.url})
    jobsvc.enqueue(db, job)
    return job


@router.get("/projects/{project_id}/discovery", response_model=list[DiscoveryOut])
def list_discovery(project_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    project = load_project(db, project_id, p)
    return db.scalars(select(DiscoveryRun).where(DiscoveryRun.project_id == project.id)
                      .order_by(DiscoveryRun.created_at.desc()).limit(50)).all()


def _dr(db: Session, dr_id: str, p: Principal) -> DiscoveryRun:
    dr = db.get(DiscoveryRun, dr_id)
    if not dr:
        raise HTTPException(404, "Discovery run not found")
    load_project(db, dr.project_id, p)
    return dr


@router.get("/discovery/{dr_id}", response_model=DiscoveryOut)
def get_discovery(dr_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    return _dr(db, dr_id, p)


@router.get("/discovery/{dr_id}/app-map")
def get_app_map(dr_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """The normalized Application Map JSON artifact."""
    from app.services.scope import summarize_blocked

    m = dict(_dr(db, dr_id, p).app_map)
    if "blocked_hosts" not in m:  # maps created before this summary existed
        m["blocked_hosts"] = summarize_blocked(m.get("blocked_requests", []))
    return m


@router.get("/discovery/{dr_id}/pages")
def get_pages(dr_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    dr = _dr(db, dr_id, p)
    pages = db.scalars(select(ApplicationPage).where(ApplicationPage.discovery_run_id == dr.id).order_by(ApplicationPage.page_key))
    from app.models import EvidenceArtifact

    shots = {e.meta.get("page_key"): e.id for e in db.scalars(select(EvidenceArtifact).where(
        EvidenceArtifact.discovery_run_id == dr.id, EvidenceArtifact.kind == "screenshot"))}
    return [{"id": pg.id, "page_key": pg.page_key, "url": pg.url, "route": pg.route, "title": pg.title, "depth": pg.depth,
             "status_code": pg.status_code, "page_kinds": pg.page_kinds, "requires_auth": pg.requires_auth,
             "forms": len(pg.forms), "console_errors": len(pg.console_errors), "network_errors": len(pg.network_errors),
             "screenshot_evidence_id": shots.get(pg.page_key)} for pg in pages]


@router.post("/discovery/{dr_id}/cancel", response_model=JobOut)
def cancel_discovery(dr_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    dr = _dr(db, dr_id, p)
    load_project(db, dr.project_id, p, Role.EDITOR)
    job = db.get(Job, dr.job_id)
    jobsvc.request_cancel(db, job)
    if job.status == "CANCELLED":
        dr.status = "cancelled"
    audit(db, action="discovery.cancel_requested", actor=p.actor(), org_id=p.org_id, project_id=dr.project_id,
          entity_type="discovery_run", entity_id=dr.id)
    db.commit()
    return job


# ------------------------------------------------------------------ test generation
@router.post("/projects/{project_id}/tests/generate", response_model=JobOut, status_code=202)
def generate(project_id: str, body: GenerateIn, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    project = load_project(db, project_id, p, Role.EDITOR)
    running = db.scalars(select(Job).where(Job.project_id == project.id, Job.job_type.in_(
        [JobType.TEST_GENERATION.value, JobType.TEST_VALIDATION.value]), Job.status.in_(["PENDING", "QUEUED", "RUNNING", "RETRYING"]))).first()
    if running:
        raise HTTPException(409, "Test generation is already in progress")
    if body.replace_drafts:
        now = datetime.now(timezone.utc)
        for tc in db.scalars(select(TestCase).where(TestCase.project_id == project.id, TestCase.status == "draft",
                                                    TestCase.origin.in_(["ai_generated", "ai_explored", "heuristic"]),
                                                    TestCase.deleted_at.is_(None))):
            tc.deleted_at = now
    job = jobsvc.create_job(db, JobType.TEST_GENERATION, org_id=project.org_id, project_id=project.id,
                            input=body.model_dump(exclude={"replace_drafts"}), created_by=p.user_id)
    audit(db, action="tests.generation_requested", actor=p.actor(), org_id=p.org_id, project_id=project.id,
          entity_type="job", entity_id=job.id, details=body.model_dump())
    jobsvc.enqueue(db, job)
    return job


@router.post("/projects/{project_id}/tests/convert", response_model=JobOut, status_code=202)
def convert_imported(project_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Convert imported manual test cases (Test Case | Input | Expected Result) into executable steps with AI."""
    project = load_project(db, project_id, p, Role.EDITOR)
    job = jobsvc.create_job(db, JobType.REQUIREMENT_PROCESSING, org_id=project.org_id, project_id=project.id,
                            input={"reason": "manual request"}, created_by=p.user_id)
    audit(db, action="tests.conversion_requested", actor=p.actor(), org_id=p.org_id, project_id=project.id, entity_type="job",
          entity_id=job.id)
    jobsvc.enqueue(db, job)
    return job


@router.post("/projects/{project_id}/tests/regenerate", response_model=JobOut, status_code=202)
def regenerate(project_id: str, body: GenerateIn, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Regenerate: replaces un-approved machine-generated drafts; approved and human-edited tests are kept."""
    body.replace_drafts = True
    return generate(project_id, body, p, db)


# ------------------------------------------------------------------ test cases
@router.get("/projects/{project_id}/tests", response_model=list[TestCaseOut])
def list_tests(project_id: str, status: str | None = None, category: str | None = None, priority: str | None = None,
               origin: str | None = None, q: str | None = None, include_deleted: bool = False,
               limit: int = Query(500, le=2000), offset: int = 0,
               p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    project = load_project(db, project_id, p)
    stmt = select(TestCase).where(TestCase.project_id == project.id)
    if not include_deleted:
        stmt = stmt.where(TestCase.deleted_at.is_(None))
    for col, val in ((TestCase.status, status), (TestCase.category, category), (TestCase.priority, priority),
                     (TestCase.origin, origin)):
        if val:
            stmt = stmt.where(col == val)
    if q:
        stmt = stmt.where(or_(TestCase.title.ilike(f"%{q}%"), TestCase.test_key.ilike(f"%{q}%")))
    return db.scalars(stmt.order_by(TestCase.priority, TestCase.test_key).offset(offset).limit(limit)).all()


def _has_credentials(db: Session, project_id: str) -> bool:
    return db.scalar(select(Environment.id).where(Environment.project_id == project_id,
                                                  Environment.credential_id.is_not(None)).limit(1)) is not None


def _ctx(db: Session, project_id: str) -> tuple[dict, Scope, str, bool]:
    target = db.scalars(select(Target).join(Environment, Environment.id == Target.environment_id)
                        .where(Target.project_id == project_id, Environment.is_default.is_(True))
                        .order_by(Target.created_at.desc())).first() or \
        db.scalars(select(Target).where(Target.project_id == project_id).order_by(Target.created_at)).first()
    env = db.get(Environment, target.environment_id) if target else None
    dr = db.scalars(select(DiscoveryRun).where(DiscoveryRun.project_id == project_id,
                                               DiscoveryRun.status.in_(["completed", "partial"]))
                    .order_by(DiscoveryRun.created_at.desc())).first()
    return (dr.app_map if dr else {"pages": []}, Scope(allowed_domains=target.allowed_domains if target else [],
                                                       excluded_paths=target.excluded_paths if target else []),
            (env.base_url if env else (target.url if target else "")), _has_credentials(db, project_id))


def _validate_spec(raw: dict) -> dict:
    try:
        return TestCaseSpec.model_validate(raw).model_dump()
    except ValidationError as exc:
        raise HTTPException(422, json.loads(exc.json(include_url=False)))


@router.post("/projects/{project_id}/tests", response_model=TestCaseOut, status_code=201)
def create_manual_test(project_id: str, body: TestCaseIn, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    project = load_project(db, project_id, p, Role.EDITOR)
    spec = _validate_spec(body.model_dump() | {"source": {"type": "manual"}})
    app_map, scope, base, creds = _ctx(db, project.id)
    spec, rep = validate_test(spec, app_map, scope, base, has_credentials=creds)
    tc = create_test_case(db, project.id, spec, origin="manual", report=rep, user_id=p.user_id, reason="created manually")
    audit(db, action="test.created", actor=p.actor(), org_id=p.org_id, project_id=project.id, entity_type="test_case",
          entity_id=tc.test_key)
    db.commit()
    return tc


def _tc(db: Session, test_id: str, p: Principal, role: Role = Role.VIEWER) -> TestCase:
    tc = db.get(TestCase, test_id)
    if not tc:
        raise HTTPException(404, "Test case not found")
    load_project(db, tc.project_id, p, role)
    return tc


@router.get("/tests/{test_id}", response_model=TestCaseOut)
def get_test(test_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    return _tc(db, test_id, p)


@router.get("/tests/{test_id}/versions")
def test_versions(test_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    tc = _tc(db, test_id, p)
    rows = db.scalars(select(TestCaseVersion).where(TestCaseVersion.test_case_id == tc.id).order_by(TestCaseVersion.version.desc()))
    return [{"id": v.id, "version": v.version, "snapshot": v.snapshot, "change_reason": v.change_reason, "created_by": v.created_by,
             "created_by_ai": v.created_by_ai, "generation_id": v.generation_id, "prompt_version": v.prompt_version,
             "created_at": v.created_at} for v in rows]


@router.get("/tests/{test_id}/history")
def test_history(test_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    tc = _tc(db, test_id, p)
    from app.models import TestRun

    rows = db.execute(select(TestResult, TestRun.run_key).join(TestRun, TestRun.id == TestResult.run_id)
                      .where(TestResult.test_case_id == tc.id).order_by(TestResult.created_at.desc()).limit(50)).all()
    return [{"result_id": r.id, "run_id": r.run_id, "run_key": rk, "version": r.test_version, "attempt": r.attempt,
             "is_final": r.is_final, "status": r.status, "error_type": r.error_type, "created_at": r.created_at} for r, rk in rows]


@router.patch("/tests/{test_id}", response_model=TestCaseOut)
def edit_test(test_id: str, body: TestCaseUpdate, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    tc = _tc(db, test_id, p, Role.EDITOR)
    changes = body.model_dump(exclude_unset=True, exclude={"change_reason"})
    if not changes:
        return tc
    merged = {f: getattr(tc, f) for f in ("title", "test_condition", "category", "priority", "preconditions", "steps", "test_data",
                                          "expected_result", "target_url", "risk", "requires_auth", "is_destructive", "tags",
                                          "source", "confidence")} | changes
    merged["inferred_items"] = [i for i in tc.inferred_items if not i.startswith("Step ")]  # step-level ones are recomputed
    spec = _validate_spec(merged)
    app_map, scope, base, creds = _ctx(db, tc.project_id)
    spec, rep = validate_test(spec, app_map, scope, base, has_credentials=creds)
    if "is_destructive" in changes and not changes["is_destructive"] and rep.is_destructive:
        rep.issues.append("Marked non-destructive by a reviewer, but destructive actions were detected")
    update_test_case(db, tc, {k: spec[k] for k in spec if k in changes or k == "steps"}, user_id=p.user_id,
                     reason=body.change_reason, report=rep)
    if "is_destructive" in changes:
        tc.is_destructive = bool(changes["is_destructive"]) or rep.is_destructive
    tc.is_enabled = not rep.blocking and (not tc.is_destructive or tc.is_enabled)
    audit(db, action="test.edited", actor=p.actor(), org_id=p.org_id, project_id=tc.project_id, entity_type="test_case",
          entity_id=tc.test_key, details={"version": tc.current_version, "fields": list(changes)})
    db.commit()
    return tc


def _approve(db: Session, tc: TestCase, p: Principal, mode: str = "individual") -> tuple[bool, str]:
    if tc.deleted_at:
        return False, "deleted"
    if mode == "bulk" and "needs-review" in (tc.tags or []):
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
    tc.status = "approved"
    tc.approved_by = p.user_id
    tc.approved_at = datetime.now(timezone.utc)
    tc.approval_mode = mode
    if not tc.is_destructive:
        tc.is_enabled = True
    return True, ""


@router.post("/tests/{test_id}/approve", response_model=TestCaseOut)
def approve_test(test_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    tc = _tc(db, test_id, p, Role.EDITOR)
    ok, why = _approve(db, tc, p)
    if not ok:
        raise HTTPException(409, f"Cannot approve {tc.test_key}: {why}")
    audit(db, action="test.approved", actor=p.actor(), org_id=p.org_id, project_id=tc.project_id, entity_type="test_case",
          entity_id=tc.test_key, details={"version": tc.current_version})
    db.commit()
    return tc


@router.post("/projects/{project_id}/tests/approve")
def bulk_approve(project_id: str, body: BulkIdsIn, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    project = load_project(db, project_id, p, Role.EDITOR)
    approved, skipped = [], []
    for tc in db.scalars(select(TestCase).where(TestCase.project_id == project.id, TestCase.id.in_(body.test_case_ids))):
        ok, why = _approve(db, tc, p, mode="bulk")
        (approved if ok else skipped).append(tc.test_key if ok else {"test_id": tc.test_key, "reason": why})
    audit(db, action="tests.bulk_approved", actor=p.actor(), org_id=p.org_id, project_id=project.id, entity_type="project",
          entity_id=project.id, details={"approved": approved, "skipped": len(skipped)})
    db.commit()
    return {"approved": approved, "skipped": skipped}


@router.post("/tests/{test_id}/reject", response_model=TestCaseOut)
def reject_test(test_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    tc = _tc(db, test_id, p, Role.EDITOR)
    tc.status = "rejected"
    tc.is_enabled = False
    audit(db, action="test.rejected", actor=p.actor(), org_id=p.org_id, project_id=tc.project_id, entity_type="test_case",
          entity_id=tc.test_key)
    db.commit()
    return tc


@router.post("/tests/{test_id}/enable", response_model=TestCaseOut)
def enable_test(test_id: str, enabled: bool = True, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    tc = _tc(db, test_id, p, Role.EDITOR)
    if enabled and tc.is_destructive:
        # Destructive tests are disabled by default; enabling one requires admin rights and is audited.
        load_project(db, tc.project_id, p, Role.ADMIN)
    tc.is_enabled = enabled
    audit(db, action="test.enabled" if enabled else "test.disabled", actor=p.actor(), org_id=p.org_id,
          project_id=tc.project_id, entity_type="test_case", entity_id=tc.test_key, details={"destructive": tc.is_destructive})
    db.commit()
    return tc


@router.delete("/tests/{test_id}", status_code=204)
def delete_test(test_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    tc = _tc(db, test_id, p, Role.EDITOR)
    tc.deleted_at = datetime.now(timezone.utc)
    tc.is_enabled = False
    audit(db, action="test.deleted", actor=p.actor(), org_id=p.org_id, project_id=tc.project_id, entity_type="test_case",
          entity_id=tc.test_key)
    db.commit()


@router.post("/projects/{project_id}/tests/deduplicate")
def deduplicate(project_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    project = load_project(db, project_id, p, Role.EDITOR)
    app_map, scope, base, creds = _ctx(db, project.id)
    tests = db.scalars(select(TestCase).where(TestCase.project_id == project.id, TestCase.deleted_at.is_(None))
                       .order_by(TestCase.status != "approved", TestCase.confidence.desc(), TestCase.test_key)).all()
    reps = []
    for t in tests:
        _, rep = validate_test({"title": t.title, "steps": json.loads(json.dumps(t.steps)), "priority": t.priority,
                                "confidence": t.confidence, "category": t.category}, app_map, scope, base,
                               has_credentials=creds)
        reps.append((t.test_key, rep))
    dups = dedupe(reps)
    marked = []
    by_key = {t.test_key: t for t in tests}
    for key, dup_of in dups.items():
        t = by_key[key]
        if t.status == "approved":
            continue
        t.duplicate_of = dup_of
        t.status = "rejected"
        t.is_enabled = False
        marked.append({"test_id": key, "duplicate_of": dup_of})
    audit(db, action="tests.deduplicated", actor=p.actor(), org_id=p.org_id, project_id=project.id, entity_type="project",
          entity_id=project.id, details={"marked": len(marked)})
    db.commit()
    return {"duplicates": marked}


@router.post("/results/{result_id}/regression-test", response_model=TestCaseOut, status_code=201)
def regression_from_failure(result_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Derive a regression test from a previous failure (coverage strategy: regression scenarios)."""
    r = db.get(TestResult, result_id)
    if not r:
        raise HTTPException(404, "Result not found")
    tc = _tc(db, r.test_case_id, p, Role.EDITOR)
    v = db.get(TestCaseVersion, r.test_case_version_id)
    snap = dict(v.snapshot)
    spec = {k: snap[k] for k in ("steps", "test_data", "expected_result", "target_url", "preconditions", "requires_auth",
                                 "is_destructive") if k in snap}
    spec |= {"title": f"Regression: {snap['title']}"[:500], "category": "regression", "priority": tc.priority,
             "risk": f"Previously failed in run with error: {r.error_message[:200]}",
             "source": {"type": "regression", "notes": f"Derived from failure of {r.test_key} v{r.test_version}"},
             "confidence": snap.get("confidence", 0.7), "tags": list(set((snap.get("tags") or []) + ["regression"]))}
    spec["steps"] = list(spec["steps"]) + [{"action": "assert_http_ok", "description": "No HTTP errors (regression guard)"},
                                           {"action": "assert_no_console_errors", "description": "No console errors"}]
    spec = _validate_spec(spec)
    app_map, scope, base, creds = _ctx(db, tc.project_id)
    spec, rep = validate_test(spec, app_map, scope, base, has_credentials=creds)
    new = create_test_case(db, tc.project_id, spec, origin="manual", report=rep, user_id=p.user_id,
                           reason=f"regression from result {r.id}")
    new.derived_from_result_id = r.id
    audit(db, action="test.regression_created", actor=p.actor(), org_id=p.org_id, project_id=tc.project_id,
          entity_type="test_case", entity_id=new.test_key, details={"from": r.test_key})
    db.commit()
    return new


@router.get("/projects/{project_id}/generation-summary")
def generation_summary(project_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Latest generation/validation outcome: conflicts surfaced, duplicates removed, rejected AI output, notes."""
    project = load_project(db, project_id, p)
    job = db.scalars(select(Job).where(Job.project_id == project.id, Job.job_type == JobType.TEST_VALIDATION.value)
                     .order_by(Job.created_at.desc())).first()
    gen_job = db.scalars(select(Job).where(Job.project_id == project.id, Job.job_type == JobType.TEST_GENERATION.value)
                         .order_by(Job.created_at.desc())).first()
    counts = dict(db.execute(select(TestCase.origin, func.count()).where(TestCase.project_id == project.id,
                                                                         TestCase.deleted_at.is_(None))
                             .group_by(TestCase.origin)).all())
    return {"validation_job": JobOut.model_validate(job).model_dump() if job else None,
            "generation_job": JobOut.model_validate(gen_job).model_dump() if gen_job else None,
            "by_origin": counts}
