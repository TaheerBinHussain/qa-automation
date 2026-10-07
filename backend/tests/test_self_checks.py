"""Self-checks: run validity, pass verification and independent confirmation (release bar, Part 1)."""
from app.services.execution.verification import failure_kind, unchecked_pass_reason
from app.services.reports.insights import run_validity
from app.services.reports.summary import DEFECT, NOT_CHECKED, PASSED, outcome_bucket

MAP = {"pages": [{"route": "/", "url": "https://x.test/", "page_kinds": ["home"]},
                 {"route": "/login", "url": "https://x.test/login", "page_kinds": ["login"]},
                 {"route": "/app", "url": "https://x.test/app", "page_kinds": ["dashboard"]}],
       "crawl": {"pages_found": 3}}


def _row(i, **kw):
    r = {"test_id": f"T{i}", "bucket": "passed", "category": "functional", "requires_auth": False,
         "url": f"https://x.test/p{i}", "target_url": f"/p{i}", "error_type": ""}
    return r | kw


def test_a_run_that_was_signed_out_is_not_valid():
    rows = [_row(i, requires_auth=True, url="https://x.test/login", target_url=f"/app/{i}") for i in range(4)]
    assert any("not signed in" in r for r in run_validity(rows, MAP))
    assert run_validity([_row(i) for i in range(6)], MAP) == []  # a normal run


def test_a_run_whose_tests_never_reached_their_pages_is_not_valid():
    rows = [_row(i, url="https://x.test/maintenance") for i in range(6)]
    assert any("did not reach their page" in r for r in run_validity(rows, MAP))


def test_failing_hosts_slow_networks_redaction_and_empty_discovery_make_a_run_not_valid():
    assert any("did not answer normally" in r for r in run_validity([_row(i, bucket="environment") for i in range(6)], MAP))
    assert any("too slow" in r for r in run_validity([_row(i, error_type="Timeout", bucket="needs_review")
                                                      for i in range(6)], MAP))
    assert any("redacted" in r for r in run_validity([_row(1, url="[REDACTED]/x")] + [_row(i) for i in range(2, 6)], MAP))
    session_ids = [_row(1, url="https://x.test/billpay.htm;jsessionid=[REDACTED]")] + [_row(i) for i in range(2, 6)]
    assert not any("redacted" in r for r in run_validity(session_ids, MAP))  # release bar: ParaBank
    assert any("no pages" in r for r in run_validity([_row(1)], {"pages": []}))
    blocked = {"pages": [], "access": {"blocked": True}}
    assert run_validity([], blocked) == []  # bot protection has its own "No verdict"


def test_a_pass_that_observed_nothing_is_not_checked():
    steps = [{"action": "goto", "value": "/"}, {"action": "audit_images"}]
    results = [{"status": "passed"}, {"status": "passed", "description": "Every image loads",
                                      "details": {"type": "images", "checks": {"total": 0}}}]
    assert "no images" in unchecked_pass_reason(steps, results, requires_auth=False, on_login_page=False)
    ok = [{"status": "passed"}, {"status": "passed", "details": {"checks": {"total": 3}}}]
    assert unchecked_pass_reason(steps, ok, requires_auth=False, on_login_page=False) == ""
    assert "login page" in unchecked_pass_reason(steps, ok, requires_auth=True, on_login_page=True)
    assert outcome_bucket({"status": "PASSED", "verification": {"pass_checked": False}}) == NOT_CHECKED
    assert outcome_bucket({"status": "PASSED"}) == PASSED


def test_a_defect_counts_only_when_an_independent_check_agrees():
    base = {"status": "FAILED", "ai": {"bucket": DEFECT}}
    assert outcome_bucket(base | {"verification": {"independent": "agreed"}}) == DEFECT
    assert outcome_bucket(base | {"verification": {"independent": "disagreed"}}) == NOT_CHECKED
    assert outcome_bucket(base | {"verification": {"independent": "not_possible"}}) == NOT_CHECKED
    decided = base | {"verification": {"independent": "not_possible"}, "review": {"decision": "defect"}}
    assert outcome_bucket(decided) == DEFECT  # a person's decision stands


def test_each_failure_kind_has_its_second_way():
    links = {"steps": [{"details": {"type": "links", "broken": [{"href": "/x", "status": 404}]}}], "failed_step_index": 1}
    assert failure_kind(links)[0] == "links"
    assert failure_kind({"error_message": "1 uncaught first-party script error(s): boom"})[0] == "script"
    assert failure_kind({"error_message": "HTTP error observed: main document returned HTTP 500"})[0] == "document"
    assert failure_kind({"steps": [{"details": {"type": "accessibility"}}], "failed_step_index": 1})[0] == "audit"
    assert failure_kind({"error_message": "Expected page to contain 'Saved'"})[0] == "functional"


def test_a_pass_whose_checks_were_true_before_the_action_is_not_checked():
    """Release bar site 2 (books.toscrape): "Filter books by category" clicked Mystery and checked the page contains
    "Mystery", which is always in the menu: it passed whether or not the click worked."""
    import asyncio

    import pytest
    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse

    from app.services.execution.adapter import ExecutableTest, ExecutionContext, ExecutionSettings
    from app.services.execution.playwright_adapter import PlaywrightAdapter
    from app.services.scope import Scope
    from tests.sites.harness import serve

    pytest.importorskip("playwright")
    app = FastAPI()
    menu = '<nav><a href="/travel">Travel</a> <a id="m" href="/mystery">Mystery</a></nav>'

    @app.get("/travel", response_class=HTMLResponse)
    def travel():
        return f"<html><body>{menu}<h1>Travel</h1></body></html>"

    @app.get("/mystery", response_class=HTMLResponse)
    def mystery():
        return f"<html><body>{menu}<h1>Mystery</h1><p>12 results</p></body></html>"

    def t(key, expect):
        steps = [{"action": "goto", "value": "/travel"},
                 {"action": "click", "description": "Open Mystery", "locator": {"strategy": "css", "value": "#m"}},
                 {"action": "assert_text", "value": expect}]
        return ExecutableTest(key, key, key, 1, "Filter books by category", "functional", "P2", steps, {}, "x", "/travel",
                              False, False)

    results = []

    async def ev(*a):
        return {"artifact_id": "x", "kind": a[2]}

    async def sink(test, raw):
        results.append(raw)

    with serve(app) as base:
        ctx = ExecutionContext("r", "RUN-T", base, Scope(["127.0.0.1"], allow_private=True),
                               ExecutionSettings(retries=0, workers=2, session_spacing_ms=0, trace_on_failure=False),
                               ev, sink, lambda: False)
        asyncio.run(PlaywrightAdapter().execute([t("WEAK", "Mystery"), t("STRONG", "12 results")], ctx))
    by = {r["test_id"]: r for r in results if r["is_final"]}
    assert by["WEAK"]["status"] == "PASSED" and by["WEAK"]["environment"]["verification"]["pass_checked"] is False
    assert by["STRONG"]["status"] == "PASSED" and "verification" not in by["STRONG"]["environment"]


def test_a_run_whose_test_login_failed_is_not_valid():
    """Release bar site 4 (OrangeHRM): the login failed, only the login page was tested, and the run was scored."""
    m = dict(MAP, authentication={"status": "failed", "reason": "Login failed: Timeout 30000ms exceeded."})
    assert any("signing in with the test account failed" in r for r in run_validity([_row(i) for i in range(6)], m))
