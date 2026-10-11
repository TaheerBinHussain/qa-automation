"""Integration tests: API + database + pipeline handlers (no external LLM; browser only for PDF rendering)."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

pytestmark = pytest.mark.integration


@pytest.fixture(scope="session")
def db_ready():
    from alembic import command
    from alembic.config import Config

    from app.db.session import engine

    # Never drop a database that is not a test database, whatever configured the engine.
    if not (engine.url.database or "").endswith("_test"):
        pytest.exit(f"Refusing to reset database {engine.url.database!r}: not a test database", returncode=3)
    try:
        with engine.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"test database unavailable: {exc}")
    command.upgrade(Config("alembic.ini"), "head")
    yield


@pytest.fixture
def client(db_ready, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app
    from app.models.enums import JobStatus
    from app.services import jobs

    queued = []

    def fake_enqueue(db, job, countdown=0):  # keep jobs in the DB, don't hit the broker
        jobs.transition(job, JobStatus.QUEUED)
        db.commit()
        queued.append(job.id)
        return job

    monkeypatch.setattr(jobs, "enqueue", fake_enqueue)
    monkeypatch.setattr("app.services.webhooks.emit", lambda *a, **k: 0)
    monkeypatch.setattr("app.workers.handlers.emit", lambda *a, **k: 0)
    c = TestClient(app)
    c.queued = queued
    return c


def signup(client, email=None):
    email = email or f"u{uuid.uuid4().hex[:8]}@example.com"
    r = client.post("/api/v1/auth/signup", json={"email": email, "password": "Str0ng-Passw0rd!", "full_name": "T",
                                                 "organization_name": "Org"})
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}, r.json()


def make_project(client, h, url="http://localhost:8088/"):
    r = client.post("/api/v1/projects", json={"name": "Proj", "url": url}, headers=h)
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    target = client.get(f"/api/v1/projects/{pid}/targets", headers=h).json()[0]
    env = client.get(f"/api/v1/projects/{pid}/environments", headers=h).json()[0]
    return pid, target, env


# --------------------------------------------------------------------------------------------- auth / RBAC
def test_auth_refresh_rotation_and_reuse_detection(client):
    h, tok = signup(client)
    assert client.get("/api/v1/auth/me", headers=h).json()["role"] == "owner"
    r1 = client.post("/api/v1/auth/refresh", json={"refresh_token": tok["refresh_token"]})
    assert r1.status_code == 200
    # reusing the rotated token revokes the family
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": tok["refresh_token"]}).status_code == 401
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": r1.json()["refresh_token"]}).status_code == 401
    assert client.get("/api/v1/projects").status_code == 401


def test_rbac_viewer_and_api_keys(client):
    h, _ = signup(client)
    viewer_email = f"v{uuid.uuid4().hex[:6]}@example.com"
    r = client.post("/api/v1/org/members", json={"email": viewer_email, "role": "viewer"}, headers=h)
    temp = r.json()["temporary_password"]
    vt = client.post("/api/v1/auth/login", json={"email": viewer_email, "password": temp}).json()["access_token"]
    vh = {"Authorization": f"Bearer {vt}"}
    assert client.post("/api/v1/projects", json={"name": "Nope"}, headers=vh).status_code == 403
    assert client.get("/api/v1/projects", headers=vh).status_code == 200
    assert client.get("/api/v1/audit-logs", headers=vh).status_code == 403
    key = client.post("/api/v1/api-keys", json={"name": "ci", "role": "editor"}, headers=h).json()["key"]
    kh = {"X-API-Key": key}
    assert client.post("/api/v1/projects", json={"name": "Via key"}, headers=kh).status_code == 201
    assert client.post("/api/v1/api-keys", json={"name": "x", "role": "owner"}, headers=h).status_code == 403


# --------------------------------------------------------------------------------------------- security
def test_secrets_never_exposed(client):
    from app.db.session import SessionLocal
    from app.models import AuditLog, Credential, Secret

    h, _ = signup(client)
    pid, target, env = make_project(client, h)
    pw = "Sup3r-S3cret-Pw!"
    r = client.post(f"/api/v1/projects/{pid}/credentials", headers=h, json={
        "name": "u", "auth_type": "form_login", "username": "demo@example.com", "password": pw,
        "login_url": "http://localhost:8088/login", "environment_id": env["id"]})
    assert r.status_code == 201 and pw not in r.text
    assert pw not in client.get(f"/api/v1/projects/{pid}/credentials", headers=h).text
    with SessionLocal() as db:
        cred = db.get(Credential, r.json()["id"])
        assert pw not in json.dumps(cred.config) and cred.secret_ref.startswith("local:")
        assert all(pw not in s.ciphertext for s in db.scalars(select(Secret)))
        assert all(pw not in json.dumps(a.details) for a in db.scalars(select(AuditLog)))


def test_authorization_required_before_discovery(client):
    h, _ = signup(client)
    pid, target, _ = make_project(client, h)
    assert client.post(f"/api/v1/projects/{pid}/discovery", json={}, headers=h).status_code == 409
    r = client.post(f"/api/v1/targets/{target['id']}/authorize", headers=h,
                    json={"confirm": True, "statement": "I own this application and authorize testing."})
    assert r.status_code == 200 and r.json()["authorization_confirmed"]
    r = client.post(f"/api/v1/projects/{pid}/discovery", json={}, headers=h)
    assert r.status_code == 202 and r.json()["status"] == "QUEUED" and r.json()["correlation_id"]
    # widening the scope revokes authorization
    r = client.patch(f"/api/v1/targets/{target['id']}", headers=h, json={"allowed_domains": ["localhost", "127.0.0.1"]})
    assert r.json()["authorization_confirmed"] is False


def test_target_rejects_out_of_scope_and_metadata(client):
    h, _ = signup(client)
    r = client.post("/api/v1/projects", json={"name": "Meta", "url": "http://169.254.169.254/"}, headers=h)
    assert r.status_code == 422


# --------------------------------------------------------------------------------------------- pipeline
@pytest.fixture(autouse=True)
def _fake_model_has_a_price(monkeypatch):
    """The AI spend limit refuses models without a price; the fake model costs gpt-4o-mini rates."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "llm_prices", '{"fake-model": [0.15, 0.6]}')


class FakeLLM:
    provider, model, vision_model = "groq", "fake-model", ""

    def __init__(self, payload):
        self.payload = payload
        self.calls = 0

    def is_available(self):
        return True

    @property
    def supports_vision(self):
        return False

    def complete_json(self, system, user, **kw):
        from app.services.llm.client import LLMResponse

        self.calls += 1
        data = self.payload(system, user) if callable(self.payload) else self.payload
        return LLMResponse(data=data, raw_text=json.dumps(data), provider="groq", model="fake-model", tokens_in=100, tokens_out=50)


def _seed_project_with_map(client, app_map, functional_tests="ai_written", url="http://localhost:8088/"):
    """These pipeline tests check the AI-written mode with a fake model; guided exploration (the default, which opens
    a browser on the site) has its own test with a real fixture site."""
    from app.db.session import SessionLocal
    from app.models import DiscoveryRun, Project

    h, _ = signup(client)
    pid, target, env = make_project(client, h, url=url)
    client.post(f"/api/v1/targets/{target['id']}/authorize", headers=h, json={"confirm": True, "statement": "Authorized for tests."})
    with SessionLocal() as db:
        proj = db.get(Project, pid)
        proj.settings = {**(proj.settings or {}), "functional_tests": functional_tests}
        db.commit()
        dr = DiscoveryRun(project_id=pid, target_id=target["id"], status="completed", app_map=app_map,
                          pages_found=len(app_map["pages"]))
        db.add(dr)
        db.commit()
        org_id = db.get(Project, pid).org_id
    return h, pid, target, env, dr.id, org_id


def test_ai_generation_validation_pipeline(client, app_map, monkeypatch):
    from app.db.session import SessionLocal
    from app.models import AIGeneration, Job, TestCase
    from app.models.enums import JobType
    from app.services import jobs
    from app.workers.handlers import handle_generation, handle_validation

    good = {"title": "AI: login with valid credentials", "category": "authentication", "priority": "P0",
            "steps": [{"action": "goto", "value": "/login"},
                      {"action": "fill", "locator": {"strategy": "label", "value": "Email", "element_ref": "E-0012"}, "value": "{{credential.username}}"},
                      {"action": "click", "locator": {"strategy": "testid", "value": "does-not-exist"}},
                      {"action": "assert_url", "value": "/dashboard"}],
            "expected_result": "User lands on the dashboard", "confidence": 0.8,
            "source": {"type": "combination", "requirement_refs": ["R-001"]}}
    invalid = {"title": "bad", "steps": [{"action": "rm_rf"}], "expected_result": "boom"}
    payload = {"test_cases": [good, invalid], "coverage_notes": ["note"],
               "requirement_conflicts": [{"requirement_ref": "R-002", "requirement_says": "min 12 chars",
                                          "observed_behavior": "minlength=8", "description": "Password length differs"}]}
    fake = FakeLLM(payload)
    monkeypatch.setattr("app.services.generation.generator.get_llm", lambda: fake)
    monkeypatch.setattr("app.services.llm.records.get_llm", lambda: fake)
    h, pid, target, env, dr_id, org_id = _seed_project_with_map(client, app_map)
    with SessionLocal() as db:
        job = jobs.create_job(db, JobType.TEST_GENERATION, org_id=org_id, project_id=pid, input={"max_tests": 4})
        db.commit()
        out = handle_generation(db, job)
        db.commit()
        assert out["llm_used"] and out["rejected"] and out["conflicts"]
        vjob = db.scalars(select(Job).where(Job.parent_job_id == job.id)).one()
        vout = handle_validation(db, vjob)
        db.commit()
        tcs = db.scalars(select(TestCase).where(TestCase.project_id == pid)).all()
        ai = [t for t in tcs if t.origin == "ai_generated"]
        assert len(ai) == 1 and ai[0].status == "draft"
        assert any("does-not-exist" in i for i in ai[0].inferred_items)  # invented UI labelled as inferred
        assert any(t.origin == "heuristic" for t in tcs)  # baseline coverage
        gen = db.get(AIGeneration, ai[0].generation_id)
        assert gen.prompt_version.startswith("tg-") and gen.context_hash and gen.model == "fake-model"
        assert ai[0].versions[0].prompt_version == gen.prompt_version
        assert vout["conflicts"]


def test_run_normalization_analysis_report_and_immutability(client, app_map, monkeypatch):
    from app.db.session import SessionLocal
    from app.models import AIAnalysis, EvidenceArtifact, Report, TestCase, TestResult, TestRun
    from app.models.enums import JobType
    from app.services import jobs
    from app.workers.handlers import handle_analysis, handle_normalization, handle_report

    monkeypatch.setattr("app.services.analysis.analyzer.get_llm", lambda: FakeLLM(lambda s, u: (
        {"summary": "Registration endpoint returned 500", "classification": "application_defect",
         "root_cause_hypothesis": "Server error; the bug has been fixed already", "evidence_refs": ["network:POST /api/register 500"],
         "developer_remediation": ["Fix handler"], "qa_remediation": ["Re-run"], "confidence": 0.8, "is_uncertain": False}
        if "failure analyst" in s else
        {"overall_assessment": "One defect", "clusters": [], "missing_coverage": ["x"], "recommendations": [
            {"audience": "developer", "title": "Fix registration", "priority": "high", "related_test_ids": ["TC-0001"]}], "confidence": 0.7})))
    monkeypatch.setattr("app.services.llm.records.get_llm", lambda: FakeLLM({}))
    h, pid, target, env, dr_id, org_id = _seed_project_with_map(client, app_map)
    ids = []
    for title in ("Registration works", "Home loads", "Never executed"):
        r = client.post(f"/api/v1/projects/{pid}/tests", headers=h, json={
            "title": title, "expected_result": "Things work", "steps": [{"action": "goto", "value": "/"}, {"action": "assert_http_ok"}]})
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
        assert client.post(f"/api/v1/tests/{r.json()['id']}/approve", headers=h).status_code == 200
    r = client.post(f"/api/v1/projects/{pid}/runs", headers=h, json={})
    assert r.status_code == 202, r.text
    run_id = r.json()["id"]
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        run = db.get(TestRun, run_id)
        tcs = {t.id: t for t in db.scalars(select(TestCase).where(TestCase.id.in_(ids)))}
        planned = run.config["tests"]
        # simulate executed attempts for 2 of 3 tests (third "lost" => partial failure handling)
        failed = TestResult(run_id=run.id, test_case_id=planned[0]["test_case_id"], test_case_version_id=planned[0]["version_id"],
                            test_key=planned[0]["test_key"], test_version=1, status="FAILED", error_type="Application",
                            severity="High", error_message="HTTP error observed: POST /api/register -> 500",
                            network_failures=[{"method": "POST", "url": "http://localhost:8088/api/register", "status": 500}],
                            expected="ok", actual="500", failure_signature="abc", started_at=now, finished_at=now, finalized=True)
        passed = TestResult(run_id=run.id, test_case_id=planned[1]["test_case_id"], test_case_version_id=planned[1]["version_id"],
                            test_key=planned[1]["test_key"], test_version=1, status="PASSED", started_at=now, finished_at=now,
                            environment={"platform": "shopify"}, observations=[
                                {"kind": "request", "origin": "platform_telemetry", "method": "POST", "status": 503,
                                 "url": "http://localhost:8088/.well-known/shopify/monorail/unstable/produce_batch"},
                                {"kind": "console", "origin": "third_party", "type": "error", "text": "pixel failed"}],
                            finalized=True)
        db.add_all([failed, passed])
        db.flush()
        db.add(EvidenceArtifact(project_id=pid, run_id=run.id, test_result_id=failed.id, kind="console_log",
                                object_key="none.json", content_type="application/json"))
        db.commit()
        # --- immutability: raw facts cannot be modified once finalized
        with pytest.raises(DBAPIError):
            db.execute(text("UPDATE test_results SET status='PASSED' WHERE id=:i"), {"i": failed.id})
            db.commit()
        db.rollback()
        db.execute(text("UPDATE test_results SET is_final=false WHERE id=:i"), {"i": passed.id})  # superseding is allowed
        db.rollback()

        job = jobs.create_job(db, JobType.RESULT_NORMALIZATION, org_id=org_id, project_id=pid, run_id=run.id)
        db.commit()
        out = handle_normalization(db, job)
        db.commit()
        assert out["missing_filled"] == 1 and out["evidence_anomalies"] == []
        db.refresh(run)
        assert (run.total, run.passed, run.failed, run.blocked) == (3, 1, 1, 1)
        assert run.config["final_status"] == "partial"
        missing = db.scalars(select(TestResult).where(TestResult.run_id == run.id, TestResult.status == "BLOCKED")).one()
        assert missing.evidence_unavailable_reason  # explicit reason when no evidence exists

        ajob = jobs.create_job(db, JobType.FAILURE_ANALYSIS, org_id=org_id, project_id=pid, run_id=run.id,
                               input={"chain_report": False})
        db.commit()
        handle_analysis(db, ajob)
        db.commit()
        fa = db.scalars(select(AIAnalysis).where(AIAnalysis.run_id == run.id, AIAnalysis.scope == "failure")).all()
        assert len(fa) == 2  # FAILED + BLOCKED
        assert all("has been fixed" not in a.root_cause_hypothesis for a in fa)  # guardrail
        db.refresh(failed)
        assert failed.status == "FAILED"  # AI never overwrote the observed fact

        rjob = jobs.create_job(db, JobType.REPORT_GENERATION, org_id=org_id, project_id=pid, run_id=run.id)
        db.commit()
        rout = handle_report(db, rjob)
        db.commit()
        rep = db.get(Report, rout["report_id"])
        assert rep.json_key and rep.status in ("ready", "partial")
    data = client.get(f"/api/v1/reports/{rout['report_id']}", headers=h).json()["content"]
    assert data["result_summary"]["total"] == 3 and data["observed_facts"]["failures"]
    # Noise is visible in the report without counting as a failure.
    assert data["noise"]["total"] == 2 and data["noise"]["tests_with_noise"] == 1 and data["noise"]["platform"] == "shopify"
    assert data["result_summary"]["passed"] == 1
    from app.services.reports.builder import render_html

    html = render_html(data, include_images=False)
    assert "Background noise (recorded, not counted)" in html and "Platform analytics / telemetry beacons" in html
    assert data["ai_hypotheses"]["label"].startswith("AI-inferred") and data["ai_audit"]["tests"]
    assert data["ai_audit"]["approved_individually"] == len(data["ai_audit"]["tests"]) and data["ai_audit"]["approved_in_bulk"] == 0
    assert client.get(f"/api/v1/reports/{rout['report_id']}/download?format=json", headers=h).status_code == 200
    # Regression history uses the report's own outcome buckets, and the reported run is not shown as 'reporting'.
    cur = [t for t in data["regression_history"]["trend"] if t["is_current"]]
    assert cur and cur[0]["status"] != "reporting" and "defects" in cur[0] and "needs_review" in cur[0]
    assert cur[0]["defects"] == data["headline"]["by_bucket"]["application_defect"]
    # Client version: plain wording, nothing internal.
    full, client_html = render_html(data, include_images=False), render_html(data, include_images=False, audience="client")
    assert "AI usage" in full and "AI usage" not in client_html and "prompt " not in client_html
    assert "report schema" not in client_html
    if rep.status == "ready":
        r = client.get(f"/api/v1/reports/{rout['report_id']}/download?format=pdf&audience=client", headers=h)
        assert r.status_code == 200 and r.content.startswith(b"%PDF") and "-client.pdf" in r.headers["content-disposition"]
    assert client.get(f"/api/v1/reports/{rout['report_id']}/download?format=json&audience=client", headers=h).status_code == 400


def test_edit_creates_version_and_resets_approval(client, app_map):
    h, pid, *_ = _seed_project_with_map(client, app_map)
    r = client.post(f"/api/v1/projects/{pid}/tests", headers=h, json={
        "title": "Home loads", "expected_result": "Page renders", "steps": [{"action": "goto", "value": "/"}, {"action": "assert_http_ok"}]})
    tid = r.json()["id"]
    assert client.post(f"/api/v1/tests/{tid}/approve", headers=h).json()["status"] == "approved"
    r = client.patch(f"/api/v1/tests/{tid}", headers=h, json={"title": "Home page loads fine", "change_reason": "clarify"})
    assert r.json()["current_version"] == 2 and r.json()["status"] == "draft"
    versions = client.get(f"/api/v1/tests/{tid}/versions", headers=h).json()
    assert [v["version"] for v in versions] == [2, 1] and versions[1]["snapshot"]["title"] == "Home loads"
    # validation rejects scope escapes on edit
    r = client.patch(f"/api/v1/tests/{tid}", headers=h, json={"steps": [{"action": "goto", "value": "https://evil.example.org"}, {"action": "assert_http_ok"}]})
    assert any("outside" in i for i in r.json()["validation_issues"])
    assert client.post(f"/api/v1/tests/{tid}/approve", headers=h).status_code == 409


def test_bulk_approval_is_labelled_and_never_waves_through_flagged_tests(client, app_map):
    h, pid, *_ = _seed_project_with_map(client, app_map)
    ok = client.post(f"/api/v1/projects/{pid}/tests", headers=h, json={
        "title": "About page loads", "expected_result": "Page renders",
        "steps": [{"action": "goto", "value": "/about"}, {"action": "assert_http_ok"}]}).json()
    # Expects a login redirect on a page discovery loaded publicly: a hypothesis (audit item 5).
    flagged = client.post(f"/api/v1/projects/{pid}/tests", headers=h, json={
        "title": "About page redirects anonymous users", "expected_result": "Redirected to login", "priority": "P0",
        "steps": [{"action": "goto", "value": "/about"}, {"action": "assert_url", "value": "/login"}]}).json()
    assert "needs-review" in flagged["tags"] and "hypothesis" in flagged["tags"] and flagged["priority"] == "P2"
    r = client.post(f"/api/v1/projects/{pid}/tests/approve", headers=h,
                    json={"test_case_ids": [ok["id"], flagged["id"]]}).json()
    assert r["approved"] == [ok["test_key"]]
    assert r["skipped"][0]["test_id"] == flagged["test_key"] and "needs individual review" in r["skipped"][0]["reason"]
    assert client.get(f"/api/v1/tests/{ok['id']}", headers=h).json()["approval_mode"] == "bulk"
    # A person can still approve it on its own, after looking at it.
    one = client.post(f"/api/v1/tests/{flagged['id']}/approve", headers=h).json()
    assert one["status"] == "approved" and one["approval_mode"] == "individual"


def test_cancel_run_closes_out_safely(client, app_map):
    from app.db.session import SessionLocal
    from app.models import Job

    h, pid, *_ = _seed_project_with_map(client, app_map)
    r = client.post(f"/api/v1/projects/{pid}/tests", headers=h, json={
        "title": "Home loads", "expected_result": "Page renders", "steps": [{"action": "goto", "value": "/"}, {"action": "assert_http_ok"}]})
    client.post(f"/api/v1/tests/{r.json()['id']}/approve", headers=h)
    run = client.post(f"/api/v1/projects/{pid}/runs", headers=h, json={}).json()
    r = client.post(f"/api/v1/runs/{run['id']}/cancel", headers=h)
    assert r.status_code == 200 and r.json()["cancel_requested"]
    with SessionLocal() as db:
        types = {j.job_type: j.status for j in db.scalars(select(Job).where(Job.run_id == run["id"]))}
    assert types["TEST_EXECUTION"] == "CANCELLED" and "RESULT_NORMALIZATION" in types


def test_failure_analysis_clusters_and_guards_ai_conclusions(client, app_map, monkeypatch):
    """Audit items 14-18: one conclusion per cluster, AI only where rules are not decisive, defects need evidence."""
    import json as _json

    from app.db.session import SessionLocal
    from app.models import AIAnalysis, Recommendation, StepResult, TestResult, TestRun
    from app.services.analysis.analyzer import analyze_failures

    def answer(system, user):
        ctx = _json.loads(user)
        rep = ctx["cluster"]["members"][0]["test_id"]
        if ctx["result"]["error_message"].startswith("Locator expected to have value"):
            return {"summary": "Sort selection is not kept", "classification": "application_defect",
                    "root_cause_hypothesis": "The sort dropdown resets after selection.",
                    "evidence_refs": ["Locator expected to have value 'price-ascending'"],
                    "developer_remediation": ["Inspect server logs for the collection request",
                                              "Fix the sort control in the collection template"],
                    "qa_remediation": [], "confidence": 0.8, "is_uncertain": False}
        return {"summary": f"{rep} is broken", "classification": "application_defect",
                "root_cause_hypothesis": "The backend is down.", "evidence_refs": ["network:GET /api/inventory 503"],
                "developer_remediation": ["Restart the backend"], "qa_remediation": [], "confidence": 0.9, "is_uncertain": False}

    fake = FakeLLM(answer)
    monkeypatch.setattr("app.services.analysis.analyzer.get_llm", lambda: fake)
    monkeypatch.setattr("app.services.llm.records.get_llm", lambda: fake)
    h, pid, target, env, dr_id, org_id = _seed_project_with_map(client, app_map)
    ids = []
    for title in ("Pause slideshow", "Sort products A", "Sort products B", "Banner text"):
        r = client.post(f"/api/v1/projects/{pid}/tests", headers=h, json={
            "title": title, "expected_result": "works", "steps": [{"action": "goto", "value": "/"}, {"action": "assert_http_ok"}]})
        ids.append(r.json()["id"])
        client.post(f"/api/v1/tests/{r.json()['id']}/approve", headers=h)
    run_id = client.post(f"/api/v1/projects/{pid}/runs", headers=h, json={}).json()["id"]
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        run = db.get(TestRun, run_id)
        planned = {p["test_case_id"]: p for p in run.config["tests"]}

        def result(i, **kw):
            p = planned[ids[i]]
            r = TestResult(run_id=run.id, test_case_id=ids[i], test_case_version_id=p["version_id"], test_key=p["test_key"],
                           test_version=1, status="FAILED", expected="works", started_at=now, finished_at=now, finalized=True,
                           environment={"platform": "shopify"}, failed_step_index=2, **kw)
            db.add(r)
            db.flush()
            return r

        loc = result(0, error_type="Locator", error_message="click failed: another element covers it",
                     failed_step="Step 2: Click Pause slideshow",
                     network_failures=[{"method": "POST", "url": "http://localhost:8088/cart/add.js", "status": 500}])
        db.add(StepResult(test_result_id=loc.id, step_index=2, action="click", status="failed", created_at=now,
                          details={"reason": "covered"}, locator_used={"used": "role=button[name='Pause slideshow']"}))
        sorts = [result(i, error_type="Assertion", error_message="Locator expected to have value 'price-ascending'",
                        actual="manual", url=f"http://localhost:8088/collections/{n}", failed_step="Step 2: Sort keeps value")
                 for i, n in ((1, "a"), (2, "b"))]
        banner = result(3, error_type="Assertion", error_message="Expected page to contain 'Welcome back'", actual="Hello")
        db.commit()
        out = analyze_failures(db, run, [loc, *sorts, banner], org_id=org_id, job_id=None)
        db.commit()
        by = {a.test_key: a for a in db.scalars(select(AIAnalysis).where(AIAnalysis.run_id == run.id))}
        k = {r.id: r.test_key for r in (loc, *sorts, banner)}

        assert len(out) == 4 and fake.calls == 2  # the locator failure is decided by rules; the two sorts are one cluster
        lo = by[k[loc.id]]
        assert lo.classification == "locator_issue" and lo.provider == "rules" and lo.details["bucket"] == "test_issue"
        a, b = by[k[sorts[0].id]], by[k[sorts[1].id]]
        assert a.cluster_key == b.cluster_key and a.classification == b.classification == "application_defect"
        assert a.details["developer_actions"] == ["Fix the sort control in the collection template"]  # server logs dropped
        bn = by[k[banner.id]]
        assert bn.classification == "inconclusive" and bn.details["bucket"] == "needs_review"  # evidence not in the run
        assert "without citing evidence" in bn.details["uncertainty_reason"]
        recs = list(db.scalars(select(Recommendation).where(Recommendation.run_id == run.id)))
        dev = [r for r in recs if r.audience == "developer"]
        assert [r.title for r in dev] == ["Fix the sort control in the collection template"]
        assert sorted(dev[0].related_test_keys) == sorted([k[sorts[0].id], k[sorts[1].id]])
        assert any(r.audience == "test" and k[loc.id] in r.related_test_keys for r in recs)
        assert not any("Restart the backend" in r.title for r in recs)


def _mixed_run_report(client, app_map):
    """A run with every outcome: load-only pass, behaviour pass, confirmed defect, test issue, needs review,
    environment, blocked, plus a hypothesis test. Analysed by rules and built into report data."""
    from app.db.session import SessionLocal
    from app.models import StepResult, TestCase, TestResult, TestRun
    from app.services.analysis.analyzer import analyze_failures
    from app.services.reports.builder import build_report_data

    h, pid, target, env, dr_id, org_id = _seed_project_with_map(client, app_map)
    specs = [
        ("Home loads", "P1", [{"action": "goto", "value": "/"}, {"action": "assert_http_ok"}]),
        ("Search shows results", "P1", [{"action": "goto", "value": "/search"}, {"action": "assert_text", "value": "Results"}]),
        ("Cart add works", "P0", [{"action": "goto", "value": "/products/1"}, {"action": "assert_http_ok"}]),
        ("Pause slideshow", "P0", [{"action": "goto", "value": "/"}, {"action": "click", "locator": {"strategy": "text", "value": "Pause"}},
                                   {"action": "assert_http_ok"}]),
        ("Duplicate signup message", "P2", [{"action": "goto", "value": "/"}, {"action": "assert_text", "value": "already subscribed"}]),
        ("About page loads", "P2", [{"action": "goto", "value": "/about"}, {"action": "assert_http_ok"}]),
        ("Login works", "P0", [{"action": "goto", "value": "/login"}, {"action": "assert_url", "value": "/dashboard"}]),
    ]
    ids = []
    for title, prio, steps in specs:
        r = client.post(f"/api/v1/projects/{pid}/tests", headers=h, json={"title": title, "priority": prio,
                                                                          "expected_result": "works", "steps": steps})
        ids.append(r.json()["id"])
        assert client.post(f"/api/v1/tests/{r.json()['id']}/approve", headers=h).status_code == 200
    run_id = client.post(f"/api/v1/projects/{pid}/runs", headers=h, json={}).json()["id"]
    now = datetime.now(timezone.utc)
    long_error = ("4 console error(s): Suppressed error while exporting metrics: TypeError: Failed to fetch at window2.fetch "
                  "(https://www.zahrun.com/cdn/shopifycloud/storefront/assets/shop_events_listener-4e26a9ce.js:1:7379)"
                  "_https://www.zahrun.com/cdn/shopifycloud/storefront/assets/very/long/path/without/any/spaces/" + "x" * 300)
    with SessionLocal() as db:
        run = db.get(TestRun, run_id)
        planned = {p["test_case_id"]: p for p in run.config["tests"]}

        def res(i, status, steps, **kw):
            p = planned[ids[i]]
            r = TestResult(run_id=run.id, test_case_id=ids[i], test_case_version_id=p["version_id"], test_key=p["test_key"],
                           test_version=1, status=status, expected="works", started_at=now, finished_at=now, finalized=True,
                           environment={"platform": "shopify", "verification": {"independent": "agreed"}}, **kw)
            db.add(r)
            db.flush()
            for n, (action, st, err, details) in enumerate(steps, start=1):
                db.add(StepResult(test_result_id=r.id, step_index=n, action=action, status=st, error=err, details=details or {},
                                  description=f"{action} {{{{unique.email}}}}" if n == 1 else action, created_at=now))
            return r

        res(0, "PASSED", [("goto", "passed", "", None), ("assert_http_ok", "passed", "", None)], checks_total=1, checks_passed=1)
        res(1, "PASSED", [("goto", "passed", "", None), ("assert_text", "passed", "", None)], checks_total=1, checks_passed=1)
        failed = [
            res(2, "FAILED", [("goto", "passed", "", None), ("assert_http_ok", "failed", "HTTP error observed: POST http://localhost:8088/cart/add.js -> 500", None)],
                error_type="Application", error_message="HTTP error observed: POST http://localhost:8088/cart/add.js -> 500",
                failed_step_index=2, checks_total=1, checks_failed=1, severity="Critical", url="http://localhost:8088/products/1",
                network_failures=[{"method": "POST", "url": "http://localhost:8088/cart/add.js", "status": 500}]),
            res(3, "FAILED", [("goto", "passed", "", None), ("click", "failed", long_error, {"reason": "covered"})],
                error_type="Locator", error_message="click failed: another element covers it", failed_step_index=2,
                severity="High", checks_total=1),
            res(4, "FAILED", [("goto", "passed", "", None), ("assert_text", "failed", "Unverified expectation: Expected page to contain 'already subscribed'", None)],
                error_type="Unverified", error_message="Unverified expectation (never observed during discovery): Expected page to contain 'already subscribed'",
                actual="Skip to content Pause slideshow FREE SHIPPING " * 20, failed_step_index=2, checks_total=1, checks_failed=1),
            res(5, "ENVIRONMENT", [("goto", "failed", "Site refused the automated session: HTTP 429", None)], error_type="Environment",
                error_message="Site refused the automated session: HTTP 429 Too Many Requests (rate limited)", failed_step_index=1),
            res(6, "BLOCKED", [("goto", "passed", "", None)], error_type="Environment", failed_step_index=2,
                error_message="Blocked by a CAPTCHA challenge (newassets.hcaptcha.com): automated browsers cannot pass human verification."),
        ]
        db.commit()
        analyze_failures(db, run, failed, org_id=org_id, job_id=None)
        db.commit()
        return build_report_data(db, run)


def test_report_numbers_come_from_one_source(client, app_map):
    """Audit items 19-22, 24, 25, 27, 29, 30."""
    from app.services.reports.builder import SECTIONS, render_html

    data = _mixed_run_report(client, app_map)
    hc = data["headline"]
    assert data["consistency_errors"] == []
    assert hc["total"] == 7 and hc["by_bucket"] == {"passed": 2, "application_defect": 1, "needs_review": 1, "test_issue": 1,
                                                     "not_checked": 0, "possible_issue": 0, "blocked": 1, "environment": 1, "skipped": 0}
    assert hc["smoke_only_passes"] == 1 and hc["critical_defects"] == 1 and hc["p0_defects"] == 1
    inv = {t["test_id"]: t for t in data["test_inventory"]}
    # Severity is derived: only the confirmed defect has one (the P0 locator failure stored 'High' and now has none).
    assert [t["severity"] for t in inv.values() if t["severity"]] == ["Critical"]
    # Key findings are confirmed defects only, and the verdict cites the same numbers.
    assert [f["tests"] for f in data["overview"]["key_findings"]] == [[t["test_id"] for t in inv.values() if t["bucket"] == "application_defect"]]
    assert data["overview"]["verdict"]["level"] == "blocked"
    assert "1 critical issue(s) and 1 P0 issue(s)" in data["overview"]["verdict"]["reason"]
    # Detailed cards only for the defect and the open question; ACTUAL is concise; placeholders are readable.
    cards = data["observed_facts"]["failures"]
    assert sorted(c["bucket"] for c in cards) == ["application_defect", "needs_review"]
    review = next(c for c in cards if c["bucket"] == "needs_review")
    assert len(review["actual"]) <= 230 and review["actual"].startswith("Not shown: 'already subscribed'")
    log = data["execution_log"]
    assert not any("{{" in st["description"] for t in log for st in t["step_log"])
    assert any("a unique test email address" in st["description"] for t in log for st in t["step_log"])
    # Logs are printed once in the appendix and referenced by id.
    assert data["logs"] and all(c["log_refs"] for c in cards if c["bucket"] == "application_defect")
    # The table of contents equals the body headings, in order.
    html = render_html(data, include_images=False)
    toc = html.split('<ul class="toc"', 1)[1].split("</ul>", 1)[0]
    import re as _re

    toc_items = [_re.sub(r"\s+", " ", x).strip() for x in _re.findall(r"<li>(.*?)</li>", toc, _re.S)]
    body = [_re.sub(r"<span.*", "", x).strip() for x in _re.findall(r"<h2>(.*?)</h2>", html, _re.S) if "Contents" not in x]
    unescape = lambda t: t.replace("&amp;", "&")
    assert [unescape(t) for t in toc_items] == [s["heading"] for s in SECTIONS] == [unescape(b) for b in body]


@pytest.mark.browser
def test_report_layout_never_clips_a_column(client, app_map):
    """Page 106 of the RUN-2026-000021 report: a long unbroken error pushed the RESULT column off the page."""
    import asyncio

    from playwright.async_api import async_playwright

    from app.services.reports.builder import render_html

    html = render_html(_mixed_run_report(client, app_map), include_images=False)

    async def overflow():
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            page = await b.new_page(viewport={"width": 794, "height": 1123})  # A4 at 96 dpi
            await page.set_content(html)
            out = await page.evaluate("""() => {
                const bad = [];
                for (const card of document.querySelectorAll('.card, .kf, section, .page')) {
                    const cr = card.getBoundingClientRect();
                    for (const cell of card.querySelectorAll('td, th')) {
                        const r = cell.getBoundingClientRect();
                        if (r.right > cr.right + 1) bad.push(cell.textContent.trim().slice(0, 60));
                    }
                }
                return {bad, docWidth: document.documentElement.scrollWidth};
            }""")
            await b.close()
            return out

    out = asyncio.run(overflow())
    assert out["bad"] == [] and out["docWidth"] <= 794


def test_llm_layer_validates_caches_logs_cost_and_reports_failures(client, app_map, monkeypatch):
    """Phase 5: schema validation with one repair, prompt cache, per-run cost logging, failures shown in the report."""
    import uuid as _uuid

    from app.core.config import settings
    from app.db.session import SessionLocal
    from app.models import AIGeneration, TestResult, TestRun
    from app.services.analysis.analyzer import analyze_failures
    from app.services.llm.client import LLMResponse, LLMUnavailable
    from app.services.llm.prompts import FAILURE_ANALYSIS
    from app.services.llm.records import run_llm
    from app.services.reports.builder import build_report_data, render_html

    class Model:
        provider, model, vision_model = "openai", "gpt-4o-mini", ""
        calls = 0

        def is_available(self):
            return True

        supports_vision = False

        def for_task(self, task):
            return self

        def complete_json(self, system, user, **kw):
            Model.calls += 1
            assert kw["schema"]["title"] == "FailureAnalysisOutput"  # the stage's schema is sent
            data = {"classification": "test_defect"} if "did not match the required schema" not in user else \
                {"summary": "Fixed answer", "classification": "test_defect", "confidence": 0.8}
            return LLMResponse(data=data, raw_text=json.dumps(data), provider="openai", model="gpt-4o-mini",
                               tokens_in=1000, tokens_out=200)

    monkeypatch.setattr(settings, "llm_cache_enabled", True)
    marker = _uuid.uuid4().hex  # a prompt no earlier test run has cached
    with SessionLocal() as db:
        resp, gen = run_llm(db, template=FAILURE_ANALYSIS, context={"case": marker}, org_id=None, project_id=None,
                            run_id="run-x", llm=Model())
        assert resp.data["summary"] == "Fixed answer" and Model.calls == 2  # one repair round
        assert gen.status == "succeeded" and gen.run_id == "run-x" and gen.tokens_in == 2000
        assert gen.cost_usd == round(2000 / 1e6 * 0.15 + 400 / 1e6 * 0.60, 6)
        assert any("schema repair" in n for n in gen.output_summary["notes"])
        again, gen2 = run_llm(db, template=FAILURE_ANALYSIS, context={"case": marker}, org_id=None, project_id=None,
                              llm=Model())
        assert Model.calls == 2 and gen2.cached and gen2.cost_usd == 0.0 and again.data["summary"] == "Fixed answer"
        db.commit()

    # A failing provider: recorded, the undecided cluster stays open, and the report says so.
    class Down(Model):
        def complete_json(self, system, user, **kw):
            raise LLMUnavailable("LLM call failed after 3 attempts: 503 Service Unavailable")

    monkeypatch.setattr("app.services.analysis.analyzer.get_llm", lambda: Down())
    monkeypatch.setattr("app.services.llm.records.get_llm", lambda: Down())
    h, pid, target, env, dr_id, org_id = _seed_project_with_map(client, app_map)
    r = client.post(f"/api/v1/projects/{pid}/tests", headers=h, json={
        "title": "Banner text", "expected_result": "works", "steps": [{"action": "goto", "value": "/"}, {"action": "assert_http_ok"}]})
    client.post(f"/api/v1/tests/{r.json()['id']}/approve", headers=h)
    run_id = client.post(f"/api/v1/projects/{pid}/runs", headers=h, json={}).json()["id"]
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        run = db.get(TestRun, run_id)
        p = run.config["tests"][0]
        res = TestResult(run_id=run.id, test_case_id=p["test_case_id"], test_case_version_id=p["version_id"],
                         test_key=p["test_key"], test_version=1, status="FAILED", error_type="Assertion",
                         error_message="Expected page to contain 'Welcome back'", actual="Hello", expected="works",
                         started_at=now, finished_at=now, finalized=True, failed_step_index=2)
        db.add(res)
        db.commit()
        (a,) = analyze_failures(db, run, [res], org_id=org_id, job_id=None)
        db.commit()
        assert a.details["bucket"] == "needs_review" and a.classification == "inconclusive"
        assert a.details["ai_status"].startswith("failed") and "provisional verdict" in a.root_cause_hypothesis
        failed = db.scalars(select(AIGeneration).where(AIGeneration.run_id == run.id, AIGeneration.status == "failed")).all()
        assert len(failed) == 1 and "503" in failed[0].error
        data = build_report_data(db, run)
    assert data["ai_usage"]["failed_calls"] == 1 and data["headline"]["by_bucket"]["needs_review"] == 1
    html = render_html(data, include_images=False)
    assert "Failed AI calls" in html and "Nothing fell back silently" in html


def test_safe_mode_settings_reach_the_run(client, app_map):
    h, pid, *_ = _seed_project_with_map(client, app_map)
    assert client.get(f"/api/v1/projects/{pid}", headers=h).json()["settings"]["environment_type"] == "production"
    r = client.patch(f"/api/v1/projects/{pid}", headers=h, json={"settings": {"safe_mode": {
        "max_form_submissions": 3, "test_email": "qa@zahrun.com", "allow_data_creation": True}}})
    assert r.status_code == 200, r.text  # the owner may opt in
    assert client.patch(f"/api/v1/projects/{pid}", headers=h, json={"settings": {"safe_mode": {"test_email": "not an email"}}}).status_code == 422
    t = client.post(f"/api/v1/projects/{pid}/tests", headers=h, json={
        "title": "Home loads", "expected_result": "Page loads", "steps": [{"action": "goto", "value": "/"}, {"action": "assert_http_ok"}]}).json()
    assert "id" in t, t
    client.post(f"/api/v1/tests/{t['id']}/approve", headers=h)
    run = client.post(f"/api/v1/projects/{pid}/runs", headers=h, json={}).json()
    assert run["config"]["environment_type"] == "production"
    assert run["config"]["safe_mode"]["test_email"] == "qa@zahrun.com" and run["config"]["safe_mode"]["max_form_submissions"] == 3


def test_ai_spend_per_run_pays_for_generation_once(client, app_map):
    """A run's AI spend: its own analysis plus the generation that produced its tests, the first time they run."""
    from app.db.session import SessionLocal
    from app.models import AIGeneration, Project, TestCase, TestResult, TestRun
    from app.models.enums import JobType
    from app.services import jobs
    from app.services.llm.budget import run_budget

    h, pid, target, env, dr_id, org_id = _seed_project_with_map(client, app_map)
    r = client.post(f"/api/v1/projects/{pid}/tests", headers=h, json={
        "title": "Home page loads", "expected_result": "Things work", "steps": [{"action": "goto", "value": "/"},
                                                                            {"action": "assert_http_ok"}]})
    assert r.status_code == 201, r.text
    tc_id = r.json()["id"]
    assert client.post(f"/api/v1/tests/{tc_id}/approve", headers=h).status_code == 200
    run_ids = []
    for _ in range(2):
        r = client.post(f"/api/v1/projects/{pid}/runs", headers=h, json={})
        assert r.status_code == 202, r.text
        run_ids.append(r.json()["id"])
        with SessionLocal() as db:  # one run at a time per project
            db.get(TestRun, run_ids[-1]).status = "completed"
            db.commit()
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        gjob = jobs.create_job(db, JobType.TEST_GENERATION, org_id=org_id, project_id=pid)
        db.flush()

        def gen(cost, **kw):
            g = AIGeneration(org_id=org_id, project_id=pid, provider="openai", model="gpt-4o-mini", prompt_version="v",
                             prompt_hash="h", context_hash="c", cost_usd=cost, **kw)
            db.add(g)
            db.flush()
            return g

        g1 = gen(0.04, purpose="test_generation", job_id=gjob.id)
        gen(0.01, purpose="test_generation", job_id=gjob.id)
        db.get(TestCase, tc_id).generation_id = g1.id
        gen(0.003, purpose="failure_analysis", run_id=run_ids[0])
        gen(0.002, purpose="failure_analysis", run_id=run_ids[1])
        for rid in run_ids:
            p = db.get(TestRun, rid).config["tests"][0]
            db.add(TestResult(run_id=rid, test_case_id=tc_id, test_case_version_id=p["version_id"], test_key=p["test_key"],
                              test_version=1, status="PASSED", started_at=now, finished_at=now, finalized=True))
        db.commit()
        project = db.get(Project, pid)
        first, second = run_budget(db, project, db.get(TestRun, run_ids[0])), run_budget(db, project, db.get(TestRun, run_ids[1]))
        assert first.spent_usd == pytest.approx(0.053) and first.limit_usd == 0.25
        assert second.spent_usd == pytest.approx(0.002)  # the generation was paid by the first run


def test_ai_cannot_confirm_a_defect_in_an_ai_written_test_without_independent_evidence(client, app_map, monkeypatch):
    """RUN-2026-000026: gpt-4o-mini confirmed three 'defects' that were the AI-written tests' own wrong expectations."""
    from app.db.session import SessionLocal
    from app.models import TestCase, TestResult, TestRun
    from app.services.analysis.analyzer import analyze_failures

    says_defect = FakeLLM({"summary": "Cart counter not updated", "classification": "application_defect",
                           "root_cause_hypothesis": "The cart update logic is broken", "evidence_refs": ["page: /", "actual: Cart"],
                           "developer_remediation": ["Fix the cart"], "qa_remediation": [], "confidence": 0.8,
                           "is_uncertain": False})
    monkeypatch.setattr("app.services.analysis.analyzer.get_llm", lambda: says_defect)
    monkeypatch.setattr("app.services.llm.records.get_llm", lambda: says_defect)
    h, pid, target, env, dr_id, org_id = _seed_project_with_map(client, app_map)
    ids = []
    for title in ("Cart counter updates", "Add to cart request succeeds"):
        r = client.post(f"/api/v1/projects/{pid}/tests", headers=h, json={
            "title": title, "expected_result": "Counter shows 1", "steps": [{"action": "goto", "value": "/"},
                                                                         {"action": "assert_text", "value": "Basket 1"}]})
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
        assert client.post(f"/api/v1/tests/{ids[-1]}/approve", headers=h).status_code == 200
    run_id = client.post(f"/api/v1/projects/{pid}/runs", headers=h, json={}).json()["id"]
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        for i in ids:
            db.get(TestCase, i).origin = "ai_generated"
        run = db.get(TestRun, run_id)
        results = []
        for n, p in enumerate(run.config["tests"]):
            r = TestResult(run_id=run.id, test_case_id=p["test_case_id"], test_case_version_id=p["version_id"],
                           test_key=p["test_key"], test_version=1, status="FAILED", error_type="Assertion",
                           error_message=f"Expected page to contain '{('Basket count', 'Order total')[n]}'", expected="Counter shows 1", actual="Cart",
                           failure_signature=f"sig-{n}", started_at=now, finished_at=now, finalized=True,
                           network_failures=[{"method": "POST", "url": "http://localhost:8088/cart/add.js", "status": 500}] if n else [])
            db.add(r)
            results.append(r)
        db.flush()
        out = {a.test_key: a for a in analyze_failures(db, run, results, org_id=org_id, job_id=None)}
        own_only, with_http = out[results[0].test_key], out[results[1].test_key]
        assert own_only.details["bucket"] == "needs_review" and own_only.details["ai_classification"] == "application_defect"
        assert "Written by AI and failed only its own expectation" in own_only.root_cause_hypothesis
        assert own_only.details["developer_actions"] == []
        assert with_http.details["bucket"] == "application_defect"  # a first-party 500 is evidence of its own
        db.rollback()



def test_a_run_over_two_browsers_keeps_results_per_profile_and_counts_a_defect_once(client, app_map):
    from app.db.session import SessionLocal
    from app.models import Project, TestResult, TestRun
    from app.models.enums import JobType
    from app.services import jobs
    from app.services.reports.builder import build_report_data
    from app.workers.handlers import handle_normalization

    h, pid, target, env, dr_id, org_id = _seed_project_with_map(client, app_map)
    r = client.patch(f"/api/v1/projects/{pid}", headers=h, json={"settings": {"coverage": {"browsers": ["chromium", "firefox"]}}})
    assert r.status_code == 200, r.text
    ids = []
    for title in ("Home loads", "Cart loads"):
        r = client.post(f"/api/v1/projects/{pid}/tests", headers=h, json={
            "title": title, "expected_result": "Things work", "steps": [{"action": "goto", "value": "/"}, {"action": "assert_http_ok"}]})
        ids.append(r.json()["id"])
        assert client.post(f"/api/v1/tests/{ids[-1]}/approve", headers=h).status_code == 200
    run_id = client.post(f"/api/v1/projects/{pid}/runs", headers=h, json={}).json()["id"]
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        run = db.get(TestRun, run_id)
        assert run.total == 4 and [p["browser"] for p in run.config["profiles"]] == ["chromium", "firefox"]
        planned = run.config["tests"]
        for prof in run.config["profiles"]:  # the same server error seen in both browsers; the second test never ran
            p = planned[0]
            db.add(TestResult(run_id=run.id, test_case_id=p["test_case_id"], test_case_version_id=p["version_id"],
                              test_key=p["test_key"], test_version=1, profile=prof["key"], status="FAILED",
                              error_type="Application", error_message="HTTP error observed: GET http://localhost:8088/api/cart -> 500",
                              expected="ok", actual="500", started_at=now, finished_at=now, finalized=True))
        db.commit()
        job = jobs.create_job(db, JobType.RESULT_NORMALIZATION, org_id=org_id, project_id=pid, run_id=run.id)
        db.commit()
        out = handle_normalization(db, job)
        db.commit()
        assert out["missing_filled"] == 2  # the second test in both browsers
        db.refresh(run)
        data = build_report_data(db, run)
    ids_in_report = [t["test_id"] for t in data["test_inventory"]]
    assert len(ids_in_report) == 4 and any("[firefox-" in i for i in ids_in_report)
    assert data["headline"]["distinct_defect_causes"] <= 1  # one cause, whatever the number of browsers
    assert any("2 browser and screen-size combination(s)" in n for n in data["not_tested"])


def test_coverage_table_counts_tests_safe_mode_skipped_as_not_run(client, app_map):
    from app.db.session import SessionLocal
    from app.models import TestResult, TestRun
    from app.services.reports.builder import build_report_data

    h, pid, target, env, dr_id, org_id = _seed_project_with_map(client, app_map)
    ids = []
    for title in ("Home loads", "Contact form sends a message"):
        r = client.post(f"/api/v1/projects/{pid}/tests", headers=h, json={
            "title": title, "expected_result": "Things work", "steps": [{"action": "goto", "value": "/"}, {"action": "assert_http_ok"}]})
        ids.append(r.json()["id"])
        assert client.post(f"/api/v1/tests/{ids[-1]}/approve", headers=h).status_code == 200
    run_id = client.post(f"/api/v1/projects/{pid}/runs", headers=h, json={}).json()["id"]
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        run = db.get(TestRun, run_id)
        for p, status in zip(run.config["tests"], ("PASSED", "SKIPPED")):
            db.add(TestResult(run_id=run.id, test_case_id=p["test_case_id"], test_case_version_id=p["version_id"],
                              test_key=p["test_key"], test_version=1, status=status, started_at=now, finished_at=now,
                              error_message="Safe mode: this test would create data" if status == "SKIPPED" else "",
                              finalized=True))
        db.commit()
        data = build_report_data(db, run)
    cov = data["coverage"]
    assert cov["executed_tests"] == 1 and cov["not_run_tests"] == 1
    cat = next(iter(cov["by_category"].values()))
    assert cat["executed"] + cat["not_run"] == 2 and cat["not_run"] == 1


def test_a_person_decides_a_needs_review_result_from_the_dashboard(client, app_map):
    from app.db.session import SessionLocal
    from app.models import TestResult, TestRun
    from app.services.reports.builder import build_report_data

    h, pid, target, env, dr_id, org_id = _seed_project_with_map(client, app_map)
    ids = []
    for title in ("Search shows results", "Home loads"):
        r = client.post(f"/api/v1/projects/{pid}/tests", headers=h, json={
            "title": title, "expected_result": "Things work", "steps": [{"action": "goto", "value": "/"}, {"action": "assert_http_ok"}]})
        ids.append(r.json()["id"])
        assert client.post(f"/api/v1/tests/{ids[-1]}/approve", headers=h).status_code == 200
    run_id = client.post(f"/api/v1/projects/{pid}/runs", headers=h, json={}).json()["id"]
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        run = db.get(TestRun, run_id)
        p0, p1 = run.config["tests"]
        db.add(TestResult(run_id=run.id, test_case_id=p0["test_case_id"], test_case_version_id=p0["version_id"],
                          test_key=p0["test_key"], test_version=1, status="FAILED", error_type="Unverified",
                          error_message="Unverified expectation: results text was never observed", started_at=now,
                          finished_at=now, finalized=True))
        db.add(TestResult(run_id=run.id, test_case_id=p1["test_case_id"], test_case_version_id=p1["version_id"],
                          test_key=p1["test_key"], test_version=1, status="PASSED", started_at=now, finished_at=now,
                          finalized=True))
        db.commit()
    outcomes = client.get(f"/api/v1/runs/{run_id}/outcomes", headers=h).json()
    review = next(o for o in outcomes if o["bucket"] == "needs_review")
    passed = next(o for o in outcomes if o["bucket"] == "passed")
    assert client.post(f"/api/v1/results/{passed['result_id']}/review", headers=h,
                       json={"decision": "defect"}).status_code == 409  # only "needs review" results take a decision
    r = client.post(f"/api/v1/results/{review['result_id']}/review", headers=h,
                    json={"decision": "defect", "note": "Search really shows nothing for an existing product"})
    assert r.status_code == 200
    after = next(o for o in client.get(f"/api/v1/runs/{run_id}/outcomes", headers=h).json() if o["result_id"] == review["result_id"])
    assert after["bucket"] == "application_defect" and after["platform_bucket"] == "needs_review" and after["review"]["by"]
    with SessionLocal() as db:
        data = build_report_data(db, db.get(TestRun, run_id))
    assert data["headline"]["by_bucket"]["application_defect"] == 1 and data["headline"]["by_bucket"]["needs_review"] == 0
    f = data["overview"]["key_findings"][0]
    assert any("Confirmed as a defect by" in e for e in f["evidence"])
    assert client.delete(f"/api/v1/results/{review['result_id']}/review", headers=h).status_code == 204
    again = next(o for o in client.get(f"/api/v1/runs/{run_id}/outcomes", headers=h).json() if o["result_id"] == review["result_id"])
    assert again["bucket"] == "needs_review" and again["review"] is None


def test_rule_based_tests_a_new_discovery_no_longer_produces_are_retired(client, app_map):
    """Pilot 2 (the-internet): re-generating kept every older rule-based test, e.g. regression tests for dead pages."""
    from types import SimpleNamespace

    from app.db.session import SessionLocal
    from app.models import DiscoveryRun, TestCase
    from app.services.generation.validator import ValidationReport
    from app.workers.handlers import retire_outdated_rule_tests

    h, pid, target, env, dr_id, org_id = _seed_project_with_map(client, app_map)
    made = {}
    for title in ("Regression guard: /about/ has no failing resources", "No broken links: Home", "Hand-written check"):
        r = client.post(f"/api/v1/projects/{pid}/tests", headers=h, json={
            "title": title, "expected_result": "No errors", "steps": [{"action": "goto", "value": "/"}, {"action": "assert_http_ok"}]})
        assert r.status_code == 201, r.text
        made[title] = r.json()["id"]
    with SessionLocal() as db:
        from app.services.test_cases import create_test_case

        for title in ("Regression guard: /about/ has no failing resources", "No broken links: Home"):
            db.get(TestCase, made[title]).deleted_at = datetime.now(timezone.utc)  # replaced by a generator-made copy
            tc = create_test_case(db, pid, {"title": title, "category": "links", "expected_result": "No errors",
                                            "steps": [{"action": "goto", "value": "/"}, {"action": "assert_http_ok"}]},
                                  origin="heuristic", report=ValidationReport(), reason="generated (heuristic)")
            tc.status = "approved"
            made[title] = tc.id
        db.commit()
        rep = ValidationReport()
        retired = retire_outdated_rule_tests(db, pid, [("c1", {"title": "No broken links: Home"}, rep, "heuristic", None)],
                                             db.get(DiscoveryRun, dr_id))
        db.commit()
        state = {t: (db.get(TestCase, i).is_enabled, "outdated" in db.get(TestCase, i).tags) for t, i in made.items()}
    assert len(retired) == 1
    assert state["Regression guard: /about/ has no failing resources"] == (False, True)
    assert state["No broken links: Home"] == (True, False)
    assert state["Hand-written check"] == (True, False)  # a person's test is never retired

    # The same rule-based check built differently now: refreshed with the new steps as a new version.
    new_steps = [{"action": "goto", "value": "/"}, {"action": "audit_links", "value": None}]
    rep2 = ValidationReport()
    rep2.dedupe_hash = "new-hash"
    with SessionLocal() as db:
        retire_outdated_rule_tests(db, pid, [("c1", {"title": "No broken links: Home", "steps": new_steps}, rep2,
                                              "heuristic", None)], db.get(DiscoveryRun, dr_id))
        db.commit()
        t = db.get(TestCase, made["No broken links: Home"])
        assert t.steps == new_steps and t.current_version == 2 and "refreshed" in t.tags


def test_generated_tests_are_auto_approved_and_a_run_can_follow_without_a_manual_step(client, app_map, monkeypatch):
    """Final goal, part D: generated tests are approved by the platform and labelled "auto" (shown as auto-approved);
    flagged tests are never waved through; a project can hold tests for review instead (off by default)."""
    from app.db.session import SessionLocal
    from app.models import Job, Project, TestCase, TestRun
    from app.models.enums import JobType
    from app.services import jobs
    from app.workers.handlers import handle_generation, handle_validation

    fake = FakeLLM({"test_cases": [], "coverage_notes": [], "requirement_conflicts": []})
    monkeypatch.setattr("app.services.generation.generator.get_llm", lambda: fake)
    monkeypatch.setattr("app.services.llm.records.get_llm", lambda: fake)

    def generate(pid, org_id, auto_run):
        with SessionLocal() as db:
            job = jobs.create_job(db, JobType.TEST_GENERATION, org_id=org_id, project_id=pid,
                                  input={"max_tests": 12, "auto_run": auto_run})
            db.commit()
            handle_generation(db, job)
            db.commit()
            vjob = db.scalars(select(Job).where(Job.parent_job_id == job.id)).one()
            assert vjob.input.get("auto_run") is auto_run
            out = handle_validation(db, vjob)
            db.commit()
            tcs = [(t.test_key, t.status, t.approval_mode, t.approved_by, list(t.tags or []), t.is_destructive, t.is_enabled)
                   for t in db.scalars(select(TestCase).where(TestCase.project_id == pid))]
            runs = [(r.trigger, r.total) for r in db.scalars(select(TestRun).where(TestRun.project_id == pid))]
        return out, tcs, runs

    h, pid, target, env, dr_id, org_id = _seed_project_with_map(client, app_map)
    assert client.get(f"/api/v1/projects/{pid}", headers=h).json()["settings"].get("review_before_run") is False
    out, tcs, runs = generate(pid, org_id, auto_run=True)
    approved = [t for t in tcs if t[1] == "approved"]
    assert approved and out["auto_approved"] == len(approved) and out["held_for_review"] is False
    assert all(mode == "auto" and by is None for _, _, mode, by, _, _, _ in approved)  # no person is named as approver
    assert not any("needs-review" in tags or destructive or not enabled for _, _, _, _, tags, destructive, enabled in approved)
    left = [t for t in tcs if t[1] != "approved"]
    assert all(t[1] == "draft" and t[2] == "" for t in left) and len(out["left_for_review"]) == len(left)
    assert out["auto_run"]["started"] is True and runs == [("automatic", len(approved))], (out["auto_run"], runs)
    listed = client.get(f"/api/v1/projects/{pid}/tests", headers=h).json()
    listed = listed["items"] if isinstance(listed, dict) else listed
    assert {t["approval_mode"] for t in listed if t["status"] == "approved"} == {"auto"}

    # The optional review switch: tests wait as drafts for a person, and no run starts by itself.
    h2, pid2, _, _, _, org2 = _seed_project_with_map(client, app_map)
    r = client.patch(f"/api/v1/projects/{pid2}", headers=h2, json={"settings": {"review_before_run": True}})
    assert r.status_code == 200, r.text
    out2, tcs2, runs2 = generate(pid2, org2, auto_run=True)
    assert tcs2 and all(t[1] == "draft" for t in tcs2) and out2["auto_approved"] == 0 and out2["held_for_review"] is True
    assert out2["auto_run"]["started"] is False and "approval" in out2["auto_run"]["reason"] and runs2 == []


def test_password_change(client):
    """Final goal, part E: a signed-in person changes their own password; other sessions are signed out."""
    h, tok = signup(client)
    email = client.get("/api/v1/auth/me", headers=h).json()["user"]["email"]
    old, new = "Str0ng-Passw0rd!", "An0ther-Str0ng-One!"
    other = client.post("/api/v1/auth/login", json={"email": email, "password": old}).json()  # a second session

    def change(body, headers=h):
        return client.post("/api/v1/auth/password", headers=headers, json=body)

    assert change({"current_password": old, "new_password": new}, headers={}).status_code == 401
    assert change({"current_password": "wrong-password", "new_password": new}).status_code == 400
    assert change({"current_password": old, "new_password": "short"}).status_code == 422
    assert change({"current_password": old, "new_password": "alllowercaseletters"}).status_code == 422  # too weak
    assert change({"current_password": old, "new_password": old}).status_code == 400  # must differ
    assert client.post("/api/v1/auth/login", json={"email": email, "password": old}).status_code == 200  # nothing changed yet
    r = change({"current_password": old, "new_password": new, "refresh_token": tok["refresh_token"]})
    assert r.status_code == 204, r.text
    assert client.post("/api/v1/auth/login", json={"email": email, "password": old}).status_code == 401
    assert client.post("/api/v1/auth/login", json={"email": email, "password": new}).status_code == 200
    # The session that changed it keeps working; the other one can no longer be renewed.
    client.cookies.clear()
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": tok["refresh_token"]}).status_code == 200
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": other["refresh_token"]}).status_code == 401
    # An API key is not a person: it cannot change anyone's password.
    key = client.post("/api/v1/api-keys", headers=h, json={"name": "k", "role": "admin"})
    assert key.status_code == 201, key.text
    secret = key.json()["key"]
    assert change({"current_password": new, "new_password": old}, headers={"X-API-Key": secret}).status_code == 403
    from app.db.session import SessionLocal
    from app.models import AuditLog

    with SessionLocal() as db:
        acts = set(db.scalars(select(AuditLog.action).where(AuditLog.entity_id == tok.get("user_id", ""))).all()) or \
            set(db.scalars(select(AuditLog.action).where(AuditLog.action.like("auth.password%"))).all())
    assert {"auth.password_changed", "auth.password_change_failed"} <= acts


def test_sign_up_is_by_invitation_only(client, monkeypatch):
    """Final goal, part E: after the first account, nobody can sign up; an admin adds members, who then sign in with
    the one-time password and change it."""
    from app.core.config import settings

    h, _ = signup(client)  # an installation with at least one account
    monkeypatch.setattr(settings, "open_signup", False)
    assert client.get("/api/v1/auth/signup-status").json() == {"open": False}
    r = client.post("/api/v1/auth/signup", json={"email": f"x{uuid.uuid4().hex[:8]}@example.com", "password": "Str0ng-Passw0rd!",
                                                 "full_name": "X", "organization_name": "Other"})
    assert r.status_code == 403 and "invitation" in r.json()["detail"], r.text
    # Only an admin can invite.
    email = f"m{uuid.uuid4().hex[:8]}@example.com"
    invited = client.post("/api/v1/org/members", headers=h, json={"email": email, "role": "viewer", "full_name": "M"})
    assert invited.status_code == 201 and invited.json()["temporary_password"], invited.text
    temp = invited.json()["temporary_password"]
    member = client.post("/api/v1/auth/login", json={"email": email, "password": temp})
    assert member.status_code == 200
    mh = {"Authorization": f"Bearer {member.json()['access_token']}"}
    client.cookies.clear()
    r = client.post("/api/v1/org/members", headers=mh, json={"email": f"n{uuid.uuid4().hex[:8]}@example.com", "role": "viewer"})
    assert r.status_code == 403  # a viewer cannot invite
    # The invited member replaces the one-time password.
    assert client.post("/api/v1/auth/password", headers=mh, json={"current_password": temp,
                                                                 "new_password": "My-0wn-Passw0rd!"}).status_code == 204
    assert client.post("/api/v1/auth/login", json={"email": email, "password": temp}).status_code == 401


def test_a_new_exploration_retires_explored_tests_it_did_not_produce_again(client, app_map):
    """Final goal, item 11 (Toolshop TC-0103): an explored test recorded before a fix kept its old expectation for ever."""
    from app.db.session import SessionLocal
    from app.models import Job, TestCase
    from app.models.enums import JobType
    from app.services import jobs
    from app.services.storage import get_storage
    from app.services.test_cases import create_test_case
    from app.workers.handlers import handle_validation

    h, pid, target, env, dr_id, org_id = _seed_project_with_map(client, app_map)
    step = lambda text: [{"action": "goto", "value": "/"}, {"action": "assert_text", "value": text}]  # noqa: E731
    old = {"title": "Explored: the home page shows the old banner", "category": "functional", "steps": step("Old banner"),
           "expected_result": "The old banner is shown"}
    kept = {"title": "Explored: the home page shows the welcome text", "category": "functional", "steps": step("Welcome"),
            "expected_result": "The welcome text is shown"}
    mine = {"title": "Explored, then edited by a person", "category": "functional", "steps": step("Mine"),
            "expected_result": "Mine is shown"}
    with SessionLocal() as db:
        from app.services.generation.validator import validate_test
        from app.services.scope import Scope

        keys = {}
        for name, spec in (("old", old), ("kept", kept), ("mine", mine)):
            spec, rep = validate_test(dict(spec), app_map, Scope(["localhost"], allow_private=True), "http://localhost:8088")
            tc = create_test_case(db, pid, spec, origin="ai_explored", report=rep)
            tc.status = "approved"
            keys[name] = tc.id
        db.commit()
    r = client.patch(f"/api/v1/tests/{keys['mine']}", headers=h, json={"title": "Explored, then edited by a person (v2)",
                                                                      "change_reason": "reviewed"})
    assert r.status_code == 200, r.text
    with SessionLocal() as db:
        fresh = {"title": "Explored: the home page shows the new banner", "category": "functional", "steps": step("New banner"),
                 "expected_result": "The new banner is shown"}
        payload = {"discovery_run_id": dr_id, "candidates": [{"spec": kept, "origin": "ai_explored", "generation_id": None},
                                                             {"spec": fresh, "origin": "ai_explored", "generation_id": None}]}
        obj = get_storage().put(f"projects/{pid}/generation/test/candidates.json", json.dumps(payload).encode(), "application/json")
        job = jobs.create_job(db, JobType.TEST_VALIDATION, org_id=org_id, project_id=pid, input={"candidates_key": obj.key})
        db.commit()
        out = handle_validation(db, job)
        db.commit()
        state = {name: (db.get(TestCase, i).is_enabled, list(db.get(TestCase, i).tags or [])) for name, i in keys.items()}
        titles = {t.title for t in db.scalars(select(TestCase).where(TestCase.project_id == pid, TestCase.is_enabled.is_(True)))}
    assert state["old"][0] is False and "outdated" in state["old"][1] and len(out["retired_outdated"]) == 1
    assert state["kept"][0] is True and state["mine"][0] is True  # produced again; edited by a person
    assert "Explored: the home page shows the new banner" in titles


def test_a_retired_explored_test_is_replaced_by_the_new_one_for_the_same_scenario(client, app_map):
    """Found when regenerating Toolshop: the new explored tests were dropped as duplicates of the tests being retired."""
    from app.db.session import SessionLocal
    from app.models import TestCase
    from app.models.enums import JobType
    from app.services import jobs
    from app.services.generation.validator import validate_test
    from app.services.scope import Scope
    from app.services.storage import get_storage
    from app.services.test_cases import create_test_case
    from app.workers.handlers import handle_validation

    h, pid, target, env, dr_id, org_id = _seed_project_with_map(client, app_map)
    spec = lambda text: {"title": "Explored: what the home page shows", "category": "functional", "expected_result": text,  # noqa: E731
                         "steps": [{"action": "goto", "value": "/"}, {"action": "assert_text", "value": text}]}
    with SessionLocal() as db:
        s0, rep = validate_test(spec("Old text"), app_map, Scope(["localhost"], allow_private=True), "http://localhost:8088")
        old_id = create_test_case(db, pid, s0, origin="ai_explored", report=rep).id
        db.commit()
        payload = {"discovery_run_id": dr_id, "candidates": [{"spec": spec("New text"), "origin": "ai_explored", "generation_id": None}]}
        obj = get_storage().put(f"projects/{pid}/generation/test2/candidates.json", json.dumps(payload).encode(), "application/json")
        job = jobs.create_job(db, JobType.TEST_VALIDATION, org_id=org_id, project_id=pid, input={"candidates_key": obj.key})
        db.commit()
        out = handle_validation(db, job)
        db.commit()
        live = [(t.expected_result, t.status) for t in db.scalars(select(TestCase).where(
            TestCase.project_id == pid, TestCase.origin == "ai_explored", TestCase.is_enabled.is_(True)))]
        assert db.get(TestCase, old_id).is_enabled is False
    assert len(out["created"]) == 1 and live == [("New text", "approved")], (out["duplicates"], live)


def test_a_retired_test_the_next_exploration_produces_again_is_switched_back_on(client, app_map):
    """Found when regenerating Toolshop a second time: tests retired by an exploration that had stopped early stayed
    off, and the same tests produced by the next exploration were dropped as their duplicates, leaving none."""
    from app.db.session import SessionLocal
    from app.models import TestCase
    from app.models.enums import JobType
    from app.services import jobs
    from app.services.generation.validator import validate_test
    from app.services.scope import Scope
    from app.services.storage import get_storage
    from app.services.test_cases import create_test_case
    from app.workers.handlers import handle_validation

    h, pid, target, env, dr_id, org_id = _seed_project_with_map(client, app_map)
    spec = lambda title, text: {"title": title, "category": "functional", "expected_result": text,  # noqa: E731
                                "steps": [{"action": "goto", "value": "/"}, {"action": "assert_text", "value": text}]}
    again, changed, new = spec("Explored: banner", "Banner"), spec("Explored: footer", "Old footer"), spec("Explored: footer", "New footer")

    def validate(db, n, candidates):
        payload = {"discovery_run_id": dr_id, "candidates": [{"spec": c, "origin": "ai_explored", "generation_id": None}
                                                             for c in candidates]}
        obj = get_storage().put(f"projects/{pid}/generation/back{n}/candidates.json", json.dumps(payload).encode(), "application/json")
        job = jobs.create_job(db, JobType.TEST_VALIDATION, org_id=org_id, project_id=pid, input={"candidates_key": obj.key})
        db.commit()
        out = handle_validation(db, job)
        db.commit()
        return out

    with SessionLocal() as db:
        ids = {}
        for name, sp in (("again", again), ("changed", changed), ("off", spec("Explored: switched off by a person", "Off"))):
            s0, rep = validate_test(dict(sp), app_map, Scope(["localhost"], allow_private=True), "http://localhost:8088")
            tc = create_test_case(db, pid, s0, origin="ai_explored", report=rep)
            tc.status = "approved"
            ids[name] = tc.id
        db.get(TestCase, ids["off"]).is_enabled = False
        db.commit()
        # An exploration that produced something else retires all of them...
        validate(db, 1, [spec("Explored: something else", "Else")])
        assert db.get(TestCase, ids["again"]).is_enabled is False and db.get(TestCase, ids["changed"]).is_enabled is False
        # ...and the next one produces the first again, and the second with a new expectation.
        out = validate(db, 2, [again, new])
        back, old, off = (db.get(TestCase, ids[k]) for k in ("again", "changed", "off"))
        live = sorted(t.expected_result for t in db.scalars(select(TestCase).where(
            TestCase.project_id == pid, TestCase.origin == "ai_explored", TestCase.is_enabled.is_(True))))
        assert back.is_enabled is True and "outdated" not in (back.tags or [])
        assert not [x for x in (back.validation_issues or []) if x.startswith("Retired:")]
        assert old.is_enabled is False and off.is_enabled is False
    assert out["reinstated"] == [back.test_key] and live == ["Banner", "New footer"], (out, live)


def test_the_run_page_and_the_report_put_a_verified_defect_in_the_same_bucket(client, app_map):
    """Final round 1: the run page (outcomes) left the verification out, so every confirmed defect of the report was
    shown there as a "possible issue"."""
    from app.db.session import SessionLocal
    from app.models import TestResult, TestRun
    from app.services.reports.builder import build_report_data

    h, pid, target, env, dr_id, org_id = _seed_project_with_map(client, app_map)
    for title in ("Security headers", "SEO metadata"):
        r = client.post(f"/api/v1/projects/{pid}/tests", headers=h, json={
            "title": title, "expected_result": "Things work", "steps": [{"action": "goto", "value": "/"}, {"action": "assert_http_ok"}]})
        assert client.post(f"/api/v1/tests/{r.json()['id']}/approve", headers=h).status_code == 200
    run_id = client.post(f"/api/v1/projects/{pid}/runs", headers=h, json={}).json()["id"]
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        run = db.get(TestRun, run_id)
        for t, env_ in zip(run.config["tests"], ({"verification": {"independent": "agreed", "method": "a plain request"}},
                                                 {"verification": {"independent": "disagreed", "method": "read the tag"}})):
            db.add(TestResult(run_id=run.id, test_case_id=t["test_case_id"], test_case_version_id=t["version_id"],
                              test_key=t["test_key"], test_version=1, status="FAILED", error_type="Quality",
                              error_message="Security issues: Missing X-Content-Type-Options: nosniff", started_at=now,
                              finished_at=now, finalized=True, environment=env_))
        db.commit()
        report = {r["test_id"]: r["bucket"] for r in build_report_data(db, db.get(TestRun, run_id))["execution_log"]}
    page = {o["test_key"]: o["bucket"] for o in client.get(f"/api/v1/runs/{run_id}/outcomes", headers=h).json()}
    assert page == report and sorted(page.values()) == ["application_defect", "possible_issue"], (page, report)
