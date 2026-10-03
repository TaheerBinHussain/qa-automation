"""End-to-end demo / smoke test of the full pipeline through the public HTTP API.

Usage:
    python scripts/e2e_demo.py [--api http://localhost:8000/api/v1] [--target http://localhost:8088/]

Signs up, creates a project for the target, confirms authorization, configures a form-login
credential, runs discovery -> AI generation -> validation, approves the tests, executes them,
waits for normalization/analysis/report, downloads the PDF/JSON report, re-runs failed tests and
prints the regression comparison.
"""
from __future__ import annotations

import argparse
import sys
import time
import uuid

import httpx


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8000/api/v1")
    ap.add_argument("--target", default="http://localhost:8088/")
    ap.add_argument("--login-url", default=None)
    ap.add_argument("--username", default="demo@example.com")
    ap.add_argument("--password", default="demo1234")
    ap.add_argument("--out", default=".")
    a = ap.parse_args()
    c = httpx.Client(base_url=a.api, timeout=60)
    state: dict = {}

    def ok(r: httpx.Response) -> dict:
        if r.status_code == 401 and "expired" in r.text:  # access tokens last 15 min; refresh and retry once
            t = c.post("/auth/refresh", json={"refresh_token": state["refresh"]}).json()
            state["refresh"] = t["refresh_token"]
            c.headers["Authorization"] = f"Bearer {t['access_token']}"
            r = c.send(c.build_request(r.request.method, r.request.url, content=r.request.content,
                                       headers={**r.request.headers, "Authorization": c.headers["Authorization"]}))
        if r.status_code >= 400:
            print("ERROR", r.request.method, r.request.url, r.status_code, r.text[:500])
            sys.exit(1)
        return r.json() if r.content else {}

    email = f"qa-demo-{uuid.uuid4().hex[:6]}@example.com"
    tok = ok(c.post("/auth/signup", json={"email": email, "password": "Demo-Passw0rd!", "full_name": "Demo",
                                          "organization_name": "Demo Org"}))
    c.headers["Authorization"] = f"Bearer {tok['access_token']}"
    state["refresh"] = tok["refresh_token"]
    print("signed up", email)

    proj = ok(c.post("/projects", json={"name": "DemoShop QA", "url": a.target}))
    pid = proj["id"]
    env = ok(c.get(f"/projects/{pid}/environments"))[0]
    target = ok(c.get(f"/projects/{pid}/targets"))[0]
    ok(c.post(f"/targets/{target['id']}/authorize", json={"confirm": True, "statement":
              "I am authorized by the application owner to run automated tests against this environment."}))
    login_url = a.login_url or a.target.rstrip("/") + "/login"
    ok(c.post(f"/projects/{pid}/credentials", json={"name": "demo user", "auth_type": "form_login", "username": a.username,
                                                    "password": a.password, "login_url": login_url,
                                                    "environment_id": env["id"]}))
    print("project", pid, "target authorized; credential stored")

    job = ok(c.post(f"/projects/{pid}/discovery", json={"auto_generate": True, "max_tests": 40}))
    print("discovery job", job["id"])
    deadline = time.time() + 900
    while time.time() < deadline:
        jobs = ok(c.get(f"/projects/{pid}/jobs"))
        by_type = {j["job_type"]: j for j in jobs}
        val = by_type.get("TEST_VALIDATION")
        failed = [j for j in jobs if j["status"] == "FAILED"]
        print("  ", {k: f"{v['status']} {v['progress']}%" for k, v in by_type.items()})
        if failed:
            print("job failed:", failed[0]["job_type"], failed[0]["error"])
            return 1
        if val and val["status"] == "SUCCEEDED":
            break
        time.sleep(4)
    tests = ok(c.get(f"/projects/{pid}/tests"))
    print(f"generated {len(tests)} tests;", sum(t["is_destructive"] for t in tests), "destructive (disabled)")
    ids = [t["id"] for t in tests if not t["is_destructive"]]
    res = ok(c.post(f"/projects/{pid}/tests/approve", json={"test_case_ids": ids}))
    print("approved", len(res["approved"]), "skipped", len(res["skipped"]))

    run = ok(c.post(f"/projects/{pid}/runs", json={}))
    print("run", run["run_key"], "tests", run["total"])

    def wait_run(run_id: str) -> dict:
        while True:
            pr = ok(c.get(f"/runs/{run_id}/progress"))
            r = pr["run"]
            print(f"   {r['status']:<11} {pr['pct']:>3}%  passed={r['passed']} failed={r['failed']} "
                  f"blocked={r['blocked']} skipped={r['skipped']}  {r['progress_message'][:60]}")
            if r["status"] in ("completed", "partial", "failed", "cancelled"):
                return r
            time.sleep(5)

    r = wait_run(run["id"])
    reports = ok(c.get(f"/runs/{run['id']}/reports"))
    if reports:
        rep = reports[0]
        for fmt in ("pdf", "json"):
            resp = c.get(f"/reports/{rep['id']}/download", params={"format": fmt})
            if resp.status_code == 200:
                path = f"{a.out}/qa-report-{r['run_key']}.{fmt}"
                open(path, "wb").write(resp.content)
                print("saved", path, len(resp.content), "bytes")
    analysis = ok(c.get(f"/runs/{run['id']}/analysis"))
    for an in analysis:
        if an["scope"] == "failure":
            print(f"   AI[{an['provider']}] {an['test_key']}: {an['classification']} ({an['confidence']:.2f})")

    if r["failed"] or r["blocked"]:
        rerun = ok(c.post(f"/runs/{run['id']}/rerun", json={"mode": "failed"}))
        print("rerun of failed tests:", rerun["run_key"], rerun["total"])
        wait_run(rerun["id"])
        cmp = ok(c.get(f"/runs/{rerun['id']}/compare"))
        print("comparison:", cmp["summary"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
