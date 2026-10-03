"""End-to-end run against any authorized site (no login) or an uploaded website .zip.

    python scripts/e2e_site.py --url https://example.com/
    python scripts/e2e_site.py --zip my-site.zip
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
    ap.add_argument("--url")
    ap.add_argument("--zip")
    ap.add_argument("--max-tests", type=int, default=30)
    ap.add_argument("--out", default=".")
    a = ap.parse_args()
    c = httpx.Client(base_url=a.api, timeout=120)
    state: dict = {}

    def ok(r):
        if r.status_code == 401 and "expired" in r.text:
            t = c.post("/auth/refresh", json={"refresh_token": state["refresh"]}).json()
            state["refresh"] = t["refresh_token"]
            c.headers["Authorization"] = f"Bearer {t['access_token']}"
            r = c.send(c.build_request(r.request.method, r.request.url, content=r.request.content,
                                       headers={**r.request.headers, "Authorization": c.headers["Authorization"]}))
        if r.status_code >= 400:
            print("ERROR", r.request.method, r.request.url, r.status_code, r.text[:400])
            sys.exit(1)
        return r.json() if r.content else {}

    tok = ok(c.post("/auth/signup", json={"email": f"qa-{uuid.uuid4().hex[:6]}@example.com", "password": "Demo-Passw0rd!",
                                          "full_name": "QA", "organization_name": "QA Org"}))
    c.headers["Authorization"] = f"Bearer {tok['access_token']}"
    state["refresh"] = tok["refresh_token"]
    if a.zip:
        proj = ok(c.post("/projects", json={"name": "Uploaded site"}))
        with open(a.zip, "rb") as fh:
            up = ok(c.post(f"/projects/{proj['id']}/website-upload", files={"file": (a.zip.split("/")[-1], fh, "application/zip")}))
        print("hosted:", up["preview_url"], "root:", up["root"], "spa:", up["single_page_app"], up["notes"])
    else:
        proj = ok(c.post("/projects", json={"name": "Site QA", "url": a.url}))
        target = ok(c.get(f"/projects/{proj['id']}/targets"))[0]
        ok(c.post(f"/targets/{target['id']}/authorize", json={"confirm": True, "statement": "Owner-authorized automated testing."}))
    pid = proj["id"]
    ok(c.post(f"/projects/{pid}/discovery", json={"auto_generate": True, "max_tests": a.max_tests}))
    t0 = time.time()
    while True:
        jobs = {j["job_type"]: j for j in ok(c.get(f"/projects/{pid}/jobs"))}
        if any(j["status"] == "FAILED" for j in jobs.values()):
            print("job failed", {k: (v["status"], v["error"][:200]) for k, v in jobs.items()})
            return 1
        v = jobs.get("TEST_VALIDATION")
        if v and v["status"] == "SUCCEEDED":
            break
        time.sleep(5)
    print(f"design phase {time.time() - t0:.0f}s:", jobs["TEST_GENERATION"]["output"].get("candidates"), "candidates;",
          "llm_used:", jobs["TEST_GENERATION"]["output"].get("llm_used"), "rejected:", jobs["TEST_GENERATION"]["output"].get("rejected"))
    tests = ok(c.get(f"/projects/{pid}/tests"))
    by_origin: dict = {}
    for t in tests:
        by_origin[t["origin"]] = by_origin.get(t["origin"], 0) + 1
    checks = sum(1 for t in tests for s in t["steps"] if str(s["action"]).startswith(("assert_", "audit_")))
    print(f"{len(tests)} test cases in {len({t['test_condition'] for t in tests})} conditions, {checks} designed checks, origins {by_origin}")
    ok(c.post(f"/projects/{pid}/tests/approve", json={"test_case_ids": [t["id"] for t in tests if not t["is_destructive"]]}))
    run = ok(c.post(f"/projects/{pid}/runs", json={"workers": 2}))
    while True:
        r = ok(c.get(f"/runs/{run['id']}"))
        if r["status"] in ("completed", "partial", "failed", "cancelled"):
            break
        time.sleep(6)
    res = ok(c.get(f"/runs/{run['id']}/results"))
    print(f"run {r['run_key']} {r['status']}: {r['passed']} passed, {r['failed']} failed, {r['blocked']} blocked, {r['skipped']} skipped;",
          "checks", sum(x["checks_total"] for x in res), "passed", sum(x["checks_passed"] for x in res), "failed", sum(x["checks_failed"] for x in res))
    ins = ok(c.get(f"/runs/{run['id']}/insights"))
    print("score", ins["quality_score"]["score"], ins["quality_score"]["grade"], "|", ins["verdict"]["label"])
    for f in ins["key_findings"][:8]:
        print("  -", f["severity"], "|", f["headline"], "|", f["tests"], "| test issue" if f["likely_test_issue"] else "")
    reps = ok(c.get(f"/runs/{run['id']}/reports"))
    if reps:
        pdf = c.get(f"/reports/{reps[0]['id']}/download", params={"format": "pdf"})
        path = f"{a.out}/report-{r['run_key']}.pdf"
        open(path, "wb").write(pdf.content)
        print("saved", path, len(pdf.content), "bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
