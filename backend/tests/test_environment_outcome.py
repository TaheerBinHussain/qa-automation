"""ENVIRONMENT outcome: visible in counts, never a product failure (audit item 4)."""
from app.services.execution.normalizer import is_environment_error, normalize, severity_for
from app.services.reports.insights import quality_score, verdict


def _r(status, priority="P0", severity="", error_type=""):
    return {"status": status, "priority": priority, "severity": severity, "error_type": error_type,
            "check_failures": [], "ai": None, "audit": None}


def test_environment_results_have_no_severity():
    raw = normalize({"status": "ENVIRONMENT", "failure_kind": "environment",
                     "error_message": "Site refused the automated session: HTTP 429 Too Many Requests (rate limited)"},
                    priority="P0", category="functional", requires_auth=False)
    assert raw["error_type"] == "Environment" and raw["severity"] == "" and raw["failure_signature"]
    assert severity_for("P0", "ENVIRONMENT", "Environment", "security") == ""


def test_network_outages_are_environment_errors():
    assert is_environment_error("Navigation to https://x failed: net::ERR_CONNECTION_RESET")
    assert not is_environment_error("Expected page to contain 'Cart'")


def test_environment_results_do_not_affect_score_or_verdict():
    clean = [_r("PASSED") for _ in range(10)]
    noisy = clean + [_r("ENVIRONMENT", error_type="Environment") for _ in range(30)]
    assert quality_score(noisy)["score"] == quality_score(clean)["score"] == 100
    # Noise never lowers the score, but a run where most tests could not evaluate the product gets no verdict.
    v = verdict(quality_score(noisy), noisy)
    assert v["level"] == "unknown" and "Only 10 of 40" in v["reason"]
    some_noise = clean + [_r("ENVIRONMENT", error_type="Environment") for _ in range(3)]
    assert verdict(quality_score(some_noise), some_noise)["level"] == "ready"
    only_noise = [_r("ENVIRONMENT", error_type="Environment")]
    assert quality_score(only_noise)["score"] is None  # nothing evaluated: no score rather than a fake one


def test_noise_summary_groups_observations_by_origin_and_source():
    from app.services.reports.insights import noise_summary

    beacon = {"kind": "request", "origin": "platform_telemetry", "method": "POST", "status": 503,
              "url": "https://www.zahrun.com/.well-known/shopify/monorail/unstable/produce_batch"}
    pixel = {"kind": "console", "origin": "third_party", "type": "pageerror", "text": "TypeError:  e is undefined"}
    s = noise_summary([[beacon, pixel], [beacon], []], platform="shopify", environment_results=2)
    assert s["total"] == 3 and s["tests_with_noise"] == 2 and s["tests"] == 3 and s["environment_results"] == 2
    assert s["by_origin"][0] == {"origin": "platform_telemetry", "label": "Platform analytics / telemetry beacons", "count": 2}
    assert s["top_sources"][0] == {"source": "www.zahrun.com/.well-known/shopify/monorail/unstable/produce_batch",
                                   "origin": "platform_telemetry", "count": 2}
    assert s["top_sources"][1]["source"] == "TypeError: e is undefined"
    assert noise_summary([])["total"] == 0


def _defect(test_id, priority, audit=None, cluster="c1"):
    return {"test_id": test_id, "status": "FAILED", "priority": priority, "error_type": "Quality" if audit else "Assertion",
            "check_failures": [], "audit": audit, "title": test_id, "category": "accessibility" if audit else "functional",
            "ai": {"bucket": "application_defect", "cluster_key": cluster}, "verification": {"independent": "agreed"}}


def _pass(test_id, priority="P2"):
    return {"test_id": test_id, "status": "PASSED", "priority": priority, "error_type": "", "check_failures": [], "ai": None,
            "audit": None, "title": test_id, "category": "functional"}


HEADER = {"type": "accessibility", "violations": [
    {"id": "aria-valid-attr-value", "help": "ARIA attributes must have valid values", "samples": [{"target": ".js-drawer-open-cart"}]},
    {"id": "link-name", "help": "Links must have discernible text", "samples": [{"target": 'a[rel="nofollow"]'}]}]}


def test_score_counts_each_distinct_cause_once():
    from app.services.reports.summary import annotate, distinct_causes

    passes = [_pass(f"P{i}") for i in range(10)]
    one_page = annotate(passes + [_defect("A1", "P2", HEADER)])
    eight_pages = annotate(passes + [_defect(f"A{i}", "P2", HEADER) for i in range(8)])
    assert len(distinct_causes(eight_pages)) == 2  # the same two header problems, not sixteen
    assert quality_score(eight_pages)["score"] == quality_score(one_page)["score"]


def test_grade_and_verdict_agree():
    from app.services.reports.insights import align_grade
    from app.services.reports.summary import annotate

    # Low score: not ready, grade F (RUN-2026-000022 showed 'F' with 'release with caution').
    low = annotate([_pass("P1")] + [_defect(f"D{i}", "P2", cluster=f"c{i}") for i in range(6)])
    s = quality_score(low)
    v = verdict(s, low)
    assert s["grade"] == "F" and v["level"] == "blocked" and "below the release threshold" in v["reason"]
    # High score but a High-severity defect: caution, and the grade is capped at C.
    high = annotate([_pass(f"P{i}", "P1") for i in range(30)] + [_defect("D1", "P1")])
    s = quality_score(high)
    v = verdict(s, high)
    aligned = align_grade(s, v)
    assert s["grade"] in ("A", "B") and v["level"] == "caution" and aligned["grade"] == "C" and aligned["grade_capped"]
    clean = annotate([_pass(f"P{i}") for i in range(5)])
    assert align_grade(quality_score(clean), verdict(quality_score(clean), clean))["grade"] == "A"
