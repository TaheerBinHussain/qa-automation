"""Part 1: noise handling that does not depend on knowing the platform."""
import asyncio
from types import SimpleNamespace

import pytest

from app.services.analysis.rules import FailureFacts, classify
from app.services.execution.baseline import Baseline, console_signature, learn, request_signature
from app.services.execution.browser import PageTelemetry
from app.services.execution.origin import FIRST_PARTY, THIRD_PARTY, OriginClassifier, registrable_domain
from app.services.execution.playwright_adapter import needs_confirmation, reports_baseline
from app.services.reports.summary import defect_causes


@pytest.mark.parametrize("host,expected", [
    ("www.example.com.au", "example.com.au"), ("shop.example.co.uk", "example.co.uk"),
    ("someone.github.io", "someone.github.io"),  # a private suffix: each customer is its own site
    ("store.myshopify.com", "store.myshopify.com"), ("localhost", "localhost"), ("10.0.0.5", "10.0.0.5"),
])
def test_registrable_domain_uses_the_public_suffix_list(host, expected):
    assert registrable_domain(host) == expected


def test_subdomains_are_first_party_and_other_github_pages_are_not():
    c = OriginClassifier("https://someone.github.io/")
    assert c.classify_url("https://someone.github.io/app.js", "script") == FIRST_PARTY
    assert c.classify_url("https://other.github.io/app.js", "script") == THIRD_PARTY
    c = OriginClassifier("https://www.example.com.au/")
    assert c.classify_url("https://static.example.com.au/a.css", "stylesheet") == FIRST_PARTY


def test_brand_named_cdn_hosts_are_first_party_and_learned():
    c = OriginClassifier("https://www.gardenhub.com/")
    own = ["https://gardenhub.b-cdn.net/app.js", "https://res.cloudinary.com/gardenhub/image/upload/a.jpg",
           "https://gardenhub-static.com/site.css", "https://storage.googleapis.com/gardenhub-media/a.png"]
    other = ["https://res.cloudinary.com/othershop/a.jpg", "https://d1234.cloudfront.net/x.js",
             "https://gardenhubreviews.com/w.js", "https://fonts.googleapis.com/css2?family=Inter"]
    assert all(c.classify_url(u, "script") == FIRST_PARTY for u in own)
    assert all(c.classify_url(u, "script") == THIRD_PARTY for u in other)
    assert "gardenhub.b-cdn.net" in c.learned_hosts and "d1234.cloudfront.net" not in c.learned_hosts


# ---------------- baseline ----------------
def tel(entries, baseline=None, report=False, page="https://site.test/about"):
    t = PageTelemetry(classifier=OriginClassifier("https://site.test/"), baseline=baseline, report_baseline=report)
    t.last_document_url = page
    for e in entries:
        (t.requests_failed if "method" in e else t.console).append({"t_ms": 1, "page": page, **e})
    return t


THEME = {"type": "pageerror", "text": "TypeError: x is null", "stack": "at https://site.test/theme.js:1:2"}
FLAKY = {"type": "pageerror", "text": "Error: banner rotation failed", "stack": "at https://site.test/about:3:1"}
API = {"method": "GET", "url": "https://site.test/api/deals?ts=1696", "status": 500, "resource_type": "fetch"}


def test_learn_stable_and_flaky_from_two_plain_loads():
    first = {console_signature(THEME), console_signature(FLAKY), request_signature(API)}
    second = {console_signature(THEME), request_signature({**API, "url": "https://site.test/api/deals?ts=1777"})}
    b = learn(first, second)
    assert console_signature(THEME) in b["stable"] and request_signature(API) in b["stable"]  # cache-buster ignored
    assert b["flaky"] == [console_signature(FLAKY)]


def test_tests_judge_only_what_they_caused_and_never_fail_on_flaky_errors():
    b = Baseline({"/about": {"stable": [console_signature(THEME)], "flaky": [console_signature(FLAKY)]},
                  "/": {"stable": [console_signature(THEME)], "flaky": []}})
    acting = tel([THEME, FLAKY], baseline=b)
    assert acting.console_errors() == []
    assert {o.get("baseline") for o in acting.observations() if o["kind"] == "console"} == {"stable", "flaky"}
    smoke = tel([THEME, FLAKY], baseline=b, report=True)  # page-load test: reports the stable error, not the flaky one
    assert [c["text"] for c in smoke.console_errors()] == [THEME["text"]]
    # Site-wide: stable on every baselined page, so also on a page discovery never loaded plainly (after a form post).
    after_post = tel([THEME], baseline=b, page="https://site.test/comments")
    assert after_post.console_errors() == []
    new = tel([{"type": "pageerror", "text": "ReferenceError: cart is not defined", "stack": "at https://site.test/c.js:1:1"}],
              baseline=b)
    assert len(new.console_errors()) == 1  # anything new still fails


def test_which_tests_report_baseline_errors():
    assert reports_baseline(SimpleNamespace(tags=["smoke"], category="navigation"))
    assert reports_baseline(SimpleNamespace(tags=[], category="regression"))
    acts = [{"action": "goto", "value": "/"}, {"action": "click", "description": "Open menu"}]
    assert not reports_baseline(SimpleNamespace(tags=[], category="functional", steps=acts))
    # Only opens a page and checks it: a page-load test however it was written (RUN-2026-000030).
    looks = [{"action": "goto", "value": "/javascript_error"}, {"action": "assert_no_console_errors"}]
    assert reports_baseline(SimpleNamespace(tags=[], category="error_handling", steps=looks))


def test_old_discoveries_without_a_baseline_change_nothing():
    assert not Baseline.from_app_map({"pages": [{"route": "/", "console_errors": []}]})
    assert len(tel([THEME]).console_errors()) == 1


# ---------------- one cause per error ----------------
def test_the_same_script_error_seen_by_several_tests_is_one_cause():
    rows = [{"bucket": "application_defect", "test_id": t, "error_message":
             "1 uncaught first-party script error(s): TypeError: Cannot read properties of null (reading 'classList')"}
            for t in ("TC-1", "TC-2")]
    assert defect_causes(rows[0]) == defect_causes(rows[1])
    http = {"bucket": "application_defect", "test_id": "TC-3",
            "error_message": "HTTP error observed: POST https://site.test/api/cart -> 500"}
    assert defect_causes(http)[0][0] == "http|POST /api/cart 500"


# ---------------- confirm before reporting ----------------
def _ctx(confirm=True):
    return SimpleNamespace(settings=SimpleNamespace(confirm_failures=confirm), is_cancelled=lambda: False)


def test_failures_are_re_run_once_before_they_can_be_confirmed():
    t = SimpleNamespace(no_retry=False, steps=[{"action": "goto"}, {"action": "assert_text"}])
    assert needs_confirmation({"status": "FAILED", "error_type": "Assertion"}, t, _ctx())
    assert needs_confirmation({"status": "FAILED", "error_type": "Quality"}, t, _ctx())
    assert not needs_confirmation({"status": "FAILED", "error_type": "Locator"}, t, _ctx())  # a test issue
    assert not needs_confirmation({"status": "PASSED", "error_type": ""}, t, _ctx())
    assert not needs_confirmation({"status": "FAILED", "error_type": "Assertion"}, t, _ctx(confirm=False))
    submits = SimpleNamespace(no_retry=True, steps=t.steps)  # safe mode: forms, logins, data changes never repeat
    assert not needs_confirmation({"status": "FAILED", "error_type": "Application"}, submits, _ctx())
    perf = SimpleNamespace(no_retry=False, steps=[{"action": "goto"}, {"action": "audit_performance"}])
    assert not needs_confirmation({"status": "FAILED", "error_type": "Quality"}, perf, _ctx())  # median of 3 instead


def test_an_intermittent_failure_needs_review_and_is_never_a_defect():
    v = classify(FailureFacts(test_key="TC-1", status="FAILED", error_type="Intermittent",
                              error_message="Intermittent: failed, then passed when re-run to confirm. First failure: x"))
    assert v.bucket == "needs_review" and v.classification == "inconclusive"


# ---------------- page speed: median of three ----------------
class FakePage:
    url = "https://site.test/"

    def __init__(self, loads):
        self.loads = list(loads)

    async def wait_for_load_state(self, *a, **k):
        pass

    async def reload(self, **k):
        self.loads.pop(0)

    async def evaluate(self, js, *a):
        lcp = self.loads[0]
        return {"resource_urls": [], "ttfb_ms": 100, "dcl_ms": lcp - 200, "load_ms": lcp + 100, "lcp_ms": lcp,
                "weight_kb": 500, "document_kb": 40, "requests": 10, "by_type_kb": {}, "largest": []}


def test_one_slow_load_does_not_become_a_finding():
    from app.services.execution.audits import audit_performance

    ok, msg, d = asyncio.run(audit_performance(FakePage([2100, 3900, 2200]), None))
    assert ok and d["metrics"]["lcp_ms"] == 2200 and d["metrics"]["timing_samples"]["lcp_ms"] == [2100, 3900, 2200]
    ok, msg, d = asyncio.run(audit_performance(FakePage([3100, 3900, 3200]), None))
    assert not ok and d["metrics"]["lcp_ms"] == 3200  # consistently slow is still a finding


def test_a_form_test_that_failed_before_acting_may_be_retried():
    from app.services.execution.playwright_adapter import failed_before_acting

    t = SimpleNamespace(steps=[{"action": "goto", "value": "/form"}, {"action": "fill", "value": "x"},
                               {"action": "click"}, {"action": "assert_text", "value": "ok"}])
    assert failed_before_acting(t, {"failed_step_index": 1})  # the page never loaded: nothing was sent
    assert failed_before_acting(t, {"failed_step_index": 2})
    assert not failed_before_acting(t, {"failed_step_index": 4})  # after the submit: never resend
    assert not failed_before_acting(t, {})
