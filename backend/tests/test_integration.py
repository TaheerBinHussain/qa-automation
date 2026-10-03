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


def _seed_project_with_map(client, app_map):
    from app.db.session import SessionLocal
    from app.models import DiscoveryRun, Project

    h, _ = signup(client)
    pid, target, env = make_project(client, h)
    client.post(f"/api/v1/targets/{target['id']}/authorize", headers=h, json={"confirm": True, "statement": "Authorized for tests."})
    with SessionLocal() as db:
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
