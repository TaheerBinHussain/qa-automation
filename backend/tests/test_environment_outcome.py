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
