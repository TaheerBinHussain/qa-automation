"""Fixture-site harness: the whole QA pipeline in-process, against a local site, without a database or AI.

discovery -> rule-based generation -> validation -> bulk-approval rules -> safe mode -> execution (real Chromium)
-> rule-engine classification -> outcome buckets, causes and verdict exactly as the report computes them.

Each fixture site declares what is planted (defects, noise) and what must come out; `check()` compares.
"""
from __future__ import annotations

import asyncio
import importlib
import socket
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlparse


# ---------------------------------------------------------------------------------------------------- serving
@contextmanager
def serve(app) -> Any:
    import uvicorn

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        t.join(timeout=5)


# ---------------------------------------------------------------------------------------------------- expectations
@dataclass
class Planted:
    """A defect the site contains on purpose. `cause` is matched against the report's cause keys/labels."""

    kind: str  # "a11y" (rule id), "seo" (issue text), "link" (href part), "script" (message part), "http" (path)
    match: str
    page: str = ""  # path the finding must include ("" = any)


@dataclass
class Expect:
    defects: list[Planted] = field(default_factory=list)
    verdicts: tuple[str, ...] = ("ready", "caution", "blocked")  # acceptable verdict levels
    # Results that must not be confirmed defects even though something on the page looks wrong (planted noise).
    notes: str = ""


@dataclass
class SiteRun:
    base_url: str
    app_map: dict
    specs: list[dict]
    refused: list[dict]
    results: dict[str, dict]
    rows: list[dict]
    insights: dict
    headline: dict
    duration_s: float
    plan_flags: dict = field(default_factory=dict)  # test key -> what safe mode saw it do

    @property
    def verdict(self) -> str:
        return self.insights["verdict"]["level"]

    def defects(self) -> list[dict]:
        return [r for r in self.rows if r["bucket"] == "application_defect"]

    def summary(self) -> str:
        hc = self.headline
        lines = [f"{len(self.rows)} tests in {self.duration_s:.0f}s; buckets {hc['by_bucket']}; verdict {self.verdict}: "
                 f"{self.insights['verdict']['reason']}"]
        for f in self.insights["key_findings"]:
            lines.append(f"  cause [{f['severity']}] {f['key']} on {[page_id(p) for p in f['pages']]}")
        for r in self.rows:
            if r["bucket"] not in ("passed", "skipped"):
                lines.append(f"  {r['bucket']:<18} {r['test_id']} {r['title'][:60]} :: {r.get('error_message', '')[:140]}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------------------------------- pipeline
def run_site(base_url: str, *, environment_type: str = "staging", safe_mode: dict | None = None, max_pages: int = 25,
             workers: int = 4, auth=None, has_credentials: bool = False, origin_rules: dict | None = None,
             crawl_overrides: dict | None = None, exec_overrides: dict | None = None, before_execution=None,
             coverage: dict | None = None) -> SiteRun:
    from app.services.discovery.crawler import Crawler, DiscoveryConfig
    from app.services.execution.adapter import ExecutableTest, ExecutionContext, ExecutionSettings
    from app.services.execution.playwright_adapter import PlaywrightAdapter
    from app.services.execution.safety import SafetyPolicy, plan_run
    from app.services.generation.heuristic import generate_heuristic
    from app.services.generation.validator import PRIORITY_ORDER, build_index, cap_per_condition, dedupe, validate_test
    from app.services.reports.insights import build_insights
    from app.services.reports.summary import annotate, headline_counts
    from app.services.scope import Scope
    from app.services.test_cases import condition_for

    started = time.monotonic()
    host = urlparse(base_url).hostname
    # 'localhost' is the fixtures' third party (kit.py): allowed to load, like a widget host on a real allowlist.
    cfg = DiscoveryConfig(start_url=base_url + "/", allowed_domains=[host, "localhost"], max_pages=max_pages, max_depth=3,
                          capture_screenshots=False, auth=auth, origin_rules=origin_rules or {},
                          **(crawl_overrides or {}))
    app_map = asyncio.run(Crawler(cfg).run())

    scope = Scope([host, "localhost"], allow_private=True)
    idx = build_index(app_map)
    raw = generate_heuristic(app_map, has_credentials=has_credentials, max_tests=300, coverage=coverage)
    validated = []
    for i, spec in enumerate(raw):
        spec, rep = validate_test(spec, app_map, scope, base_url, indexes=idx, has_credentials=has_credentials)
        validated.append((f"c{i}", spec, rep))
    validated.sort(key=lambda v: (-v[2].confidence, PRIORITY_ORDER.get(v[2].priority, 2)))
    dups = dedupe([(tid, rep) for tid, _, rep in validated])
    kept = [v for v in validated if v[0] not in dups]
    over = cap_per_condition([(tid, spec.get("test_condition") or condition_for(spec), rep) for tid, spec, rep in kept], 8)
    kept = [v for v in kept if v[0] not in over]
    # Bulk approval: tests flagged for review or with blocking issues are not approved (routes/design.py:_approve).
    approved, refused = [], []
    for tid, spec, rep in kept:
        if rep.blocking or "needs-review" in (spec.get("tags") or []):
            refused.append({"title": spec["title"], "issues": rep.issues})
        else:
            approved.append((spec, rep))

    specs, tests = [], []
    for n, (spec, rep) in enumerate(sorted(approved, key=lambda v: PRIORITY_ORDER.get(v[1].priority, 2)), start=1):
        key = f"TC-{n:04d}"
        spec = {**spec, "test_id": key, "priority": rep.priority, "inferred_items": rep.inferred_items,
                "validation_issues": rep.issues, "test_condition": spec.get("test_condition") or condition_for(spec)}
        specs.append(spec)
        tests.append(ExecutableTest(test_case_id=key, version_id=key, test_key=key, version=1, title=spec["title"],
                                    category=spec["category"], priority=rep.priority, steps=spec["steps"],
                                    test_data=spec.get("test_data") or {}, expected_result=spec.get("expected_result", ""),
                                    target_url=spec.get("target_url", ""), requires_auth=bool(spec.get("requires_auth")),
                                    is_destructive=bool(rep.is_destructive), tags=list(spec.get("tags") or [])))
    policy = SafetyPolicy.from_settings(environment_type, safe_mode or {})
    plan = plan_run(tests, policy, app_map=app_map)
    for t in tests:
        t.safety_skip = plan.skip.get(t.test_key, "")
        t.no_retry = t.test_key in plan.no_retry

    results: dict[str, dict] = {}

    async def ev(*a):
        return {"artifact_id": "x", "kind": a[2]}

    async def rs(t, r):
        if r.get("is_final", True):
            results[t.test_key] = r

    from app.services.execution.baseline import Baseline

    settings = ExecutionSettings(**({"retries": 1, "workers": workers, "session_spacing_ms": 0, "trace_on_failure": False,
                                     "origin_rules": origin_rules or {}, "test_email": policy.test_email,
                                     "baseline": Baseline.from_app_map(app_map).as_dict(),
                                     "environment_type": environment_type}
                                    | (exec_overrides or {})))
    if before_execution:
        before_execution()
    storage_state, auth_error = None, ""
    if auth is not None and auth.auth_type in ("form_login", "storage_state"):
        # As the execution handler does (credentials.get_session_state): sign in once, share the session.
        from app.services.credentials import _login_storage_state

        if auth.auth_type == "storage_state":
            storage_state = auth.storage_state
        else:
            storage_state, auth_error = asyncio.run(_login_storage_state(auth, scope))
            auth_error = "" if storage_state else auth_error
    ctx = ExecutionContext("r", "RUN-FIXTURE", base_url, scope, settings, ev, rs, lambda: False, auth=auth,
                           auth_storage_state=storage_state, auth_error=auth_error)
    asyncio.run(PlaywrightAdapter().execute(tests, ctx))

    rows = [_row(spec, results.get(spec["test_id"])) for spec in specs]
    annotate(rows)
    headline = headline_counts(rows)
    insights = build_insights(rows, counts=headline, pages_discovered=len(app_map.get("pages", [])))
    from app.services.reports.insights import access_verdict

    insights["verdict"] = access_verdict(app_map, insights["verdict"])
    from app.services.reports.insights import invalid_verdict, run_validity

    invalid = run_validity(rows, app_map)
    if invalid:
        insights["verdict"] = invalid_verdict(invalid)
    return SiteRun(base_url, app_map, specs, refused, results, rows, insights, headline, time.monotonic() - started,
                   plan_flags=plan.flags)


def _row(spec: dict, raw: dict | None) -> dict:
    """One report row, built the way reports/builder.py builds it, with the rule engine's verdict as `ai`."""
    from app.services.analysis.analyzer import facts_for
    from app.services.analysis.rules import classify

    raw = raw or {"status": "BLOCKED", "error_type": "Environment", "error_message": "no result", "steps": []}
    steps = [SimpleNamespace(step_index=s["step_index"], status=s["status"], action=s["action"],
                             locator_used=s.get("locator_used") or {}, details=s.get("details") or {},
                             description=s.get("description", ""), error=s.get("error", ""), url=s.get("url", ""))
             for s in raw.get("steps", [])]
    result = SimpleNamespace(**{k: raw.get(k, d) for k, d in (
        ("status", ""), ("error_type", ""), ("error_message", ""), ("actual", ""), ("expected", ""), ("failed_step", ""),
        ("failed_step_index", None), ("check_failures", []), ("url", ""), ("environment", {}), ("network_failures", []),
        ("console_errors", []))}, test_key=spec["test_id"])
    test = SimpleNamespace(steps=spec["steps"], category=spec["category"], test_condition=spec["test_condition"],
                           title=spec["title"], tags=spec.get("tags") or [], validation_issues=spec.get("validation_issues") or [],
                           inferred_items=spec.get("inferred_items") or [], target_url=spec.get("target_url", ""))
    ai = None
    if raw["status"] in ("FAILED", "BLOCKED", "ENVIRONMENT"):
        v = classify(facts_for(result, test, steps, {"steps": spec["steps"]}))
        ai = {"bucket": v.bucket, "classification": v.classification, "evidence": v.evidence, "cluster_key": v.cluster_key,
              "hypothesis": v.reason, "developer_actions": v.developer_actions, "test_actions": v.test_actions,
              "security_finding": v.security_finding}
    found = [s.details for s in steps if s.details and s.details.get("type")]
    failed = [s.details for s in steps if s.status == "failed" and s.details]
    return {"test_id": spec["test_id"], "title": spec["title"], "category": spec["category"], "priority": spec["priority"],
            "status": raw["status"], "error_type": raw.get("error_type", ""), "error_message": raw.get("error_message", ""),
            "url": raw.get("url", ""), "target_url": spec.get("target_url", ""), "risk": spec.get("risk", ""),
            "verification": (raw.get("environment") or {}).get("verification"),
            "requires_auth": bool(spec.get("requires_auth")),
            "audit": (failed or found or [{}])[0], "check_failures": raw.get("check_failures", []),
            "step_log": [{"action": s.action, "is_check": s.action.startswith(("assert_", "audit_"))} for s in steps],
            "test_condition": spec["test_condition"], "origin": "heuristic", "ai": ai, "signature": raw.get("failure_signature", "")}


# ---------------------------------------------------------------------------------------------------- checking
def page_id(url: str) -> str:
    """Path, plus the client-side route of a single-page app (/#/pricing)."""
    u = urlparse(url)
    return (u.path or "/") + (f"#{u.fragment}" if u.fragment.startswith(("/", "!/")) else "")


def _cause_matches(p: Planted, finding: dict) -> bool:
    key, pages = finding["key"], [page_id(x) for x in finding["pages"]]
    if p.page and not any(pg.rstrip("/") == p.page.rstrip("/") or (pg or "/") == p.page for pg in pages):
        return False
    prefix = {"a11y": "a11y|", "seo": "seo|", "security": "security|", "link": "links|", "image": "images|",
              "perf": "perf|"}.get(p.kind)
    if p.kind == "link" and key.startswith("http|document ") and p.match.lower() in key.lower():
        return True  # the dead page a link points at is reported once, as the page (also when a test opened it)
    if prefix:
        return key.startswith(prefix) and p.match.lower() in key.lower()
    text = (finding.get("headline", "") + " " + finding.get("what_happened", "") + " " + key).lower()
    return p.match.lower() in text


def check(run: SiteRun, expect: Expect) -> list[str]:
    """Problems: planted defects not found, confirmed causes nobody planted (false failures), wrong verdict."""
    problems = []
    findings = run.insights["key_findings"]
    for p in expect.defects:
        if not any(_cause_matches(p, f) for f in findings):
            problems.append(f"missed planted defect {p}")
    for f in findings:
        if not any(_cause_matches(p, f) for p in expect.defects):
            problems.append(f"false failure: {f['key']} ({f['headline']}) on {f['pages']}")
    if run.verdict not in expect.verdicts:
        problems.append(f"verdict {run.verdict} not in {expect.verdicts}: {run.insights['verdict']['reason']}")
    problems += empty_passes(run)
    problems += unverified_defects(run)
    return problems


def empty_passes(run: SiteRun) -> list[str]:
    """Final goal, part B: a result counted as a pass must carry recorded evidence of what it observed. This fails the
    build for every fixture site if a pass without evidence is ever counted."""
    out = []
    for r in run.rows:
        if r["bucket"] != "passed":
            continue
        ev = ((run.results.get(r["test_id"]) or {}).get("environment") or {}).get("evidence") or []
        if not ev or not all(e.get("observed") for e in ev):
            out.append(f"pass without evidence: {r['test_id']} {r['title'][:80]}")
    return out


def unverified_defects(run: SiteRun) -> list[str]:
    """Final goal, part A: a confirmed defect must have been reproduced by its independent verifier."""
    out = []
    for r in run.rows:
        if r["bucket"] == "application_defect" and (r.get("verification") or {}).get("independent") != "agreed":
            out.append(f"confirmed without verification: {r['test_id']} {r['title'][:80]}")
    return out


def load_site(name: str):
    return importlib.import_module(f"tests.sites.{name}")
