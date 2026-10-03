"""Deterministic failure classification (the rule engine).

Order of evidence (audit items 13a, 14, 16, 17):
  1. the outcome itself (environment, blocked, unverified expectation, test flagged as a hypothesis);
  2. the failed step's own error (element not found / covered, URL or text assertion, first-party HTTP error,
     first-party script error, audit finding, security check);
  3. only then the logs, as supporting evidence.

A verdict is an `application_defect` only with direct evidence from the failing check. Everything else is a test
issue, an environment condition, a blocked run or "needs review" - never a default "application defect, 70%".
Identical failures get the same cluster key, so they get one conclusion.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from app.models.enums import FailureClassification as FC
from app.services.reports.summary import clip

BUCKET_DEFECT = "application_defect"
BUCKET_TEST = "test_issue"
BUCKET_ENV = "environment"
BUCKET_BLOCKED = "blocked"
BUCKET_REVIEW = "needs_review"

SECURITY_CHECKS = {"assert_no_script_execution", "audit_security"}
HOSTED_PLATFORMS = {"shopify"}  # merchants cannot change server code, routing or authentication there


@dataclass
class FailureFacts:
    """Observed facts about one failed/blocked result (no AI)."""

    test_key: str
    status: str
    error_type: str
    error_message: str = ""
    actual: str = ""
    expected: str = ""
    failed_action: str = ""
    failed_step: str = ""  # "Step 3: Click the Pause slideshow button"
    failed_step_index: int | None = None
    failed_step_details: dict = field(default_factory=dict)
    failed_step_soft: bool = False
    failed_locator: str = ""
    check_failures: list[dict] = field(default_factory=list)
    category: str = ""
    test_condition: str = ""
    title: str = ""
    tags: list[str] = field(default_factory=list)
    review_reasons: list[str] = field(default_factory=list)
    inferred_items: list[str] = field(default_factory=list)
    route: str = ""
    final_url: str = ""
    platform: str = ""
    network_failures: list[dict] = field(default_factory=list)  # first party only (see execution/origin.py)
    console_errors: list[dict] = field(default_factory=list)  # first-party uncaught exceptions only
    audit: dict = field(default_factory=dict)


def independent_evidence(f: FailureFacts) -> list[str]:
    """Evidence of a defect that does not come from the test's own expectation: a first-party HTTP error, an uncaught
    first-party script error, or an audit finding. An AI-written test's failed expectation alone proves nothing."""
    out = []
    for n in f.network_failures[:3]:
        out.append(f"First-party request failed: {n.get('method', '')} {n.get('url', '')} -> {n.get('status') or n.get('error', '')}")
    for c in f.console_errors[:3]:
        out.append(f"Uncaught first-party script error: {clip(str(c.get('text', '')), 200)}")
    if f.audit or f.failed_action.startswith("audit_"):
        out.append(f"Audit finding: {clip(f.error_message, 200)}")
    return out


@dataclass
class Verdict:
    classification: str
    bucket: str
    confidence: float
    reason: str  # plain-language root cause
    evidence: list[str] = field(default_factory=list)  # direct facts the conclusion rests on
    decisive: bool = True  # the evidence settles it; AI may explain but not change the classification
    developer_actions: list[str] = field(default_factory=list)  # only for confirmed application defects
    test_actions: list[str] = field(default_factory=list)  # fix-the-test / setup actions
    security_finding: bool = False
    cluster_key: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in ("classification", "bucket", "confidence", "reason", "evidence", "decisive",
                                              "developer_actions", "test_actions", "security_finding", "cluster_key")}


def _path(url: str) -> str:
    p = urlparse(url or "")
    return p.path or (url if (url or "").startswith("/") else "/")


def _norm_message(msg: str) -> str:
    m = re.sub(r"https?://\S+", "<url>", (msg or "").lower())
    m = re.sub(r"['\"‘’“”][^'\"‘’“”]{0,120}['\"‘’“”]", "'…'", m)
    m = re.sub(r"\(\+\d+ more failed checks?[^)]*\)", "", m)
    return re.sub(r"\d+", "#", m).strip()[:160]


def _step_no(f: FailureFacts) -> str:
    return f"step {f.failed_step_index}" if f.failed_step_index else "the failing step"


def classify(f: FailureFacts) -> Verdict:
    v = _classify(f)
    v.cluster_key = cluster_key(f, v)
    return v


def _classify(f: FailureFacts) -> Verdict:
    msg = f.error_message or ""
    # 1. Outcomes that never judged the product.
    if f.status == "ENVIRONMENT":
        return Verdict(FC.ENVIRONMENT_ISSUE.value, BUCKET_ENV, 0.9,
                       "The site refused or throttled the automated browser, so the test could not be evaluated.",
                       [clip(msg, 200)], test_actions=["Re-run later or with fewer parallel sessions; this says nothing about the "
                                                  "site's behaviour for visitors."])
    if f.error_type == "Intermittent":
        return Verdict(FC.INCONCLUSIVE.value, BUCKET_REVIEW, 0.8,
                       "The test failed once and passed when it was run again to confirm, so the failure is intermittent: "
                       "it may be a real but occasional problem, or timing in the test.",
                       [clip(msg, 200)], test_actions=[f"{f.test_key}: re-run a few times or check the trace of the failed "
                                                      "attempt to decide whether the site or the test is flaky."])
    if f.status == "BLOCKED":
        if re.search(r"CAPTCHA|bot-protection|human verification", msg, re.I):
            return Verdict(FC.ENVIRONMENT_ISSUE.value, BUCKET_BLOCKED, 0.9,
                           "A CAPTCHA / bot challenge stopped the automated browser before the behaviour could be checked.",
                           [clip(msg, 200)], test_actions=[
                               f"{f.test_key}: run this flow on a staging store, or with the CAPTCHA disabled for a test "
                               "account; automated browsers cannot pass human verification."])
        if re.search(r"no test credentials", msg, re.I):
            return Verdict(FC.AUTHENTICATION_ISSUE.value, BUCKET_BLOCKED, 0.95,
                           "The test needs a signed-in user, but no test credentials are configured.", [clip(msg, 200)],
                           test_actions=["Configure a test account for this environment, or remove login-dependent tests."])
        if re.search(r"Authentication precondition failed", msg, re.I):
            obstacle = re.search(r"(Login (requires|goes through|works by)[^.;]*|The login page is behind bot protection[^;]*|"
                                 r"The saved signed-in session[^.;]*)", msg)
            if obstacle:
                return Verdict(FC.AUTHENTICATION_ISSUE.value, BUCKET_BLOCKED, 0.95,
                               f"The test could not sign in automatically: {obstacle.group(1)}.", [clip(msg, 200)],
                               test_actions=["Provide a saved signed-in session for a test account, or a test account "
                                             "without this step, so the protected area can be tested."])
            return Verdict(FC.AUTHENTICATION_ISSUE.value, BUCKET_BLOCKED, 0.8,
                           "Signing in with the configured test account failed, so the test could not start.", [clip(msg, 200)],
                           test_actions=["Check the configured test account and login settings."])
        if f.error_type == "Scope":
            return Verdict(FC.TEST_DEFECT.value, BUCKET_TEST, 0.9, "The test tried to leave the authorized testing scope.",
                           [clip(msg, 200)], test_actions=[f"{f.test_key}: keep the test inside the allowed domains."])
        return Verdict(FC.ENVIRONMENT_ISSUE.value, BUCKET_BLOCKED, 0.6,
                       "The test could not start or complete because of the environment (navigation or engine error).",
                       [clip(msg, 200)], decisive=False, test_actions=["Re-run once the environment is reachable."])

    # 2. The test's own premise and expectations.
    if "hypothesis" in f.tags:
        return Verdict(FC.TEST_DEFECT.value, BUCKET_TEST, 0.9,
                       "The test's premise contradicts what discovery observed; the site behaved as observed.",
                       [*(clip(r, 200) for r in f.review_reasons[:2]), clip(msg, 200)],
                       test_actions=[f"{f.test_key}: remove the test or rewrite it to match the observed behaviour "
                                     f"({'; '.join(clip(r, 120) for r in f.review_reasons[:1]) or 'see validation notes'})."])
    if f.error_type == "Unverified":
        shown = (f.actual or "").strip()
        no_message = not shown or shown == "(no validation message shown)"
        expected = _quoted(msg) or clip(f.expected, 80)
        if f.failed_action == "assert_validation_message" and not no_message:
            return Verdict(FC.TEST_DEFECT.value, BUCKET_TEST, 0.85,
                           f"The expected message {expected!r} was never observed on the site; the site showed {clip(shown, 120)!r}.",
                           [f"check: {clip(msg, 160)}", f"shown instead: {clip(shown, 160)}"],
                           test_actions=[f"{f.test_key} {_step_no(f)}: expect {clip(shown, 80)!r} if that is the intended message."])
        evidence = [f"check: {clip(msg, 160)}"] + ([f"page text at failure (excerpt): {clip(shown, 200)}"] if shown and not no_message else
                                                ["no message was shown"])
        return Verdict(FC.INCONCLUSIVE.value, BUCKET_REVIEW, 0.5,
                       f"The expected outcome {expected!r} was never observed during discovery and did not appear; whether the "
                       "site should show it needs a person to decide.", evidence,
                       test_actions=[f"{f.test_key} {_step_no(f)}: confirm the intended behaviour, then make the check exact "
                                     "or remove it."])

    # 3. The failed step's own error.
    if f.error_type == "Locator":
        reason = f.failed_step_details.get("reason", "")
        why = {"covered": "another element covers it", "not_visible": "no matching element is visible to users",
               "not_found": "no element matches the locator", "disabled": "it is disabled",
               "not_stable": "it keeps moving (animation)", "wrong_type": "it cannot take this action"}.get(reason, "it could not be used")
        return Verdict(FC.LOCATOR_ISSUE.value, BUCKET_TEST, 0.9,
                       f"The test could not operate its target ({f.failed_locator or 'the element'}): {why}. This is a test "
                       "problem, not a site defect.", [clip(msg, 200)],
                       test_actions=[f"{f.test_key} {_step_no(f)}: {f.failed_locator or 'the locator'} - {why}; target a "
                                     "visible control a visitor would use, or remove the step."])
    if f.error_type == "Scope":
        return Verdict(FC.TEST_DEFECT.value, BUCKET_TEST, 0.9, "The test tried to leave the authorized testing scope.", [clip(msg, 200)],
                       test_actions=[f"{f.test_key}: keep the test inside the allowed domains."])
    if f.error_type == "Quality" or f.audit.get("type"):
        return _quality_verdict(f)

    noise = _background_noise_only(f)
    if noise:
        return Verdict(FC.ENVIRONMENT_ISSUE.value, BUCKET_ENV, 0.9,
                       "Only background noise failed (analytics beacons, platform or third-party scripts). Under the current "
                       "origin rules this is recorded as an observation and does not fail the test.", [clip(noise, 200)],
                       test_actions=["Re-run: results recorded before origin classification counted this noise as a failure."])

    security = next((c for c in f.check_failures if c.get("kind") == "security"), None)
    if security is not None or (f.failed_action == "assert_no_script_execution"):
        return Verdict(FC.APPLICATION_DEFECT.value, BUCKET_DEFECT, 0.95,
                       "Input entered by the test was executed as script on the page (reflected XSS).",
                       [clip(f"check: {(security or {}).get('error') or msg}", 200), f"page: {_path(f.final_url)}"],
                       security_finding=True, developer_actions=_xss_actions(f))

    if f.error_type == "Application" and f.failed_action == "assert_http_ok":
        problem = msg.split("HTTP error observed:", 1)[-1].strip()
        return Verdict(FC.APPLICATION_DEFECT.value, BUCKET_DEFECT, 0.85,
                       f"A request the page needs failed: {clip(problem, 160)}.",
                       [f"first-party request: {clip(problem, 200)}"] + _network_refs(f, 2),
                       developer_actions=_http_actions(f, problem))
    if f.error_type == "Application" and f.failed_action == "assert_no_console_errors":
        err = (f.console_errors or [{}])[0]
        source = _script_source(err)
        return Verdict(FC.APPLICATION_DEFECT.value, BUCKET_DEFECT, 0.85,
                       f"The site's own script threw an uncaught error: {clip(err.get('text', msg), 160)}.",
                       [f"uncaught exception: {clip(err.get('text', msg), 160)}"] + ([f"script: {source}"] if source else []),
                       developer_actions=_script_actions(f, err, source))
    if f.error_type == "Application" and f.failed_action == "api_request":
        return Verdict(FC.APPLICATION_DEFECT.value, BUCKET_DEFECT, 0.8, f"The API answered with a server error: {clip(msg, 160)}.",
                       [clip(msg, 200)], developer_actions=[f"{clip(msg, 160)}: check the handler for this request."])
    if f.error_type == "Authentication":
        return Verdict(FC.AUTHENTICATION_ISSUE.value, BUCKET_REVIEW, 0.6,
                       "The session was not signed in when the step ran (login redirect or 401/403).", [clip(msg, 200)],
                       decisive=False, test_actions=["Verify the test account and whether this page should need login."])
    if f.error_type == "Assertion":
        return _assertion_verdict(f)
    if f.error_type in ("Timeout", "Environment"):
        return Verdict(FC.ENVIRONMENT_ISSUE.value if f.error_type == "Environment" else FC.INCONCLUSIVE.value,
                       BUCKET_ENV if f.error_type == "Environment" else BUCKET_REVIEW, 0.5,
                       "The step did not complete in time; slowness, a hanging request or the environment may explain it.",
                       [clip(msg, 200)], decisive=False, test_actions=[f"{f.test_key}: re-run and review the trace."])
    return Verdict(FC.INCONCLUSIVE.value, BUCKET_REVIEW, 0.3, "The evidence does not determine a cause.", [clip(msg, 200)],
                   decisive=False, test_actions=[f"{f.test_key}: review the screenshot and trace."])


def _background_noise_only(f: FailureFacts) -> str:
    """For results recorded before origin classification: the failed HTTP / console check cites only telemetry,
    platform or third-party sources. Returns what it cited, or '' when a first-party problem is involved."""
    from app.services.execution.origin import FIRST_PARTY, OriginClassifier, OriginRules

    if f.failed_action not in ("assert_http_ok", "assert_no_console_errors") or not f.final_url:
        return ""
    oc = OriginClassifier(f.final_url, OriginRules(platform=f.platform or "auto"))
    msg = f.error_message or ""
    for url in [f.final_url, *re.findall(r"https?://\S+", msg)]:
        oc.observe_url(url)  # older results did not record the platform: detect it from the URLs involved
    m = re.search(r"HTTP error observed:\s*(\w+)\s+(\S+)\s*->\s*(\d+)", msg)
    if m:
        return msg if oc.classify_url(m.group(2), "fetch") != FIRST_PARTY else ""
    if f.failed_action == "assert_no_console_errors":
        entries = f.console_errors or [{"type": "error", "text": msg.split(":", 1)[-1].strip()}]
        if all(oc.classify_console(e) != FIRST_PARTY or (e.get("type") != "pageerror") for e in entries):
            return msg
    return ""


def _assertion_verdict(f: FailureFacts) -> Verdict:
    """A hard check (its expectation was observed during discovery) that now fails: a defect candidate, with the
    check's own expected/actual as evidence. Logs only add weight."""
    msg = f.error_message
    inferred_here = f.failed_step_index and any(i.startswith(f"Step {f.failed_step_index}:") for i in f.inferred_items)
    evidence = [f"check: {clip(msg, 160)}", f"actual: {clip(f.actual or '(none)', 160)}", f"page: {_path(f.final_url)}"]
    if inferred_here:
        return Verdict(FC.INCONCLUSIVE.value, BUCKET_REVIEW, 0.45,
                       "The failing check relies on something discovery did not observe, so the mismatch may be the test's.",
                       evidence, decisive=False,
                       test_actions=[f"{f.test_key} {_step_no(f)}: confirm the expectation against the live page."])
    server = [n for n in f.network_failures if (n.get("status") or 0) >= 500]
    conf = 0.85 if server else 0.7
    return Verdict(FC.APPLICATION_DEFECT.value, BUCKET_DEFECT, conf,
                   f"The page did not behave as observed during discovery: {clip(msg, 160)}.", evidence + _network_refs(f, 2),
                   decisive=False,
                   developer_actions=[f"On {_path(f.final_url) or f.route}: {clip(f.failed_step, 120) or 'the check'} expected "
                                      f"{_quoted(msg) or clip(f.expected, 80)!r} but the page showed {clip(f.actual or 'nothing', 100)!r}. "
                                      "Confirm the intended behaviour; if the expectation is right, fix the page."])


def _quality_verdict(f: FailureFacts) -> Verdict:
    from app.services.reports.insights import fix_guidance

    d = f.audit or {}
    kind = d.get("type") or "quality"
    tips = fix_guidance(d, f.category, "Quality")
    evidence = [f"{kind} audit: {clip(d.get('message') or f.error_message, 180)}"]
    for v in (d.get("violations") or [])[:3]:
        evidence.append(f"{v.get('id', '')}: {v.get('count', '')} element(s)")
    return Verdict(FC.APPLICATION_DEFECT.value, BUCKET_DEFECT, 0.95,
                   f"Objective {kind} audit finding on {_path(f.final_url) or f.route}.", evidence,
                   security_finding=kind == "security", developer_actions=tips)


def _quoted(msg: str) -> str:
    m = re.search(r"['\"‘“]([^'\"’”]{1,120})['\"’”]", msg or "")
    return m.group(1) if m else ""


def _network_refs(f: FailureFacts, n: int) -> list[str]:
    return [f"{x.get('method')} {_path(x.get('url', ''))} -> {x.get('status') or x.get('error', '')}"
            for x in f.network_failures[:n]]


def _script_source(err: dict) -> str:
    m = re.search(r"(https?://[^\s()]+?):(\d+):(\d+)", err.get("stack") or "")
    return f"{_path(m.group(1))} line {m.group(2)}" if m else ""


def _script_actions(f: FailureFacts, err: dict, source: str) -> list[str]:
    text = clip(err.get("text", f.error_message), 160)
    if f.platform == "shopify":
        asset = re.search(r"/cdn/shop/t/\d+/assets/([^\s?]+)", source)
        if asset:
            return [f"Fix the theme file assets/{asset.group(1)} (Online Store > Themes > Edit code): {text} at {source}."]
        return [f"The error comes from {source or 'a script on the page'}: {text}. If that script belongs to an installed "
                "app, report it to the app's developer with this page and time."]
    return [f"Fix {source or 'the script that throws'}: {text}."]


def _http_actions(f: FailureFacts, problem: str) -> list[str]:
    m = re.search(r"(GET|POST|PUT|PATCH|DELETE|HEAD)\s+(\S+)\s*->\s*(\d+)", problem)
    where = f"{m.group(1)} {_path(m.group(2))} returned {m.group(3)}" if m else clip(problem, 120)
    page = _path(f.final_url) or f.route
    if "main document" in problem:
        where = f"{page} itself returned an error ({clip(problem, 60)})"
    if f.platform in HOSTED_PLATFORMS:
        return [f"{where} on {page}. The store platform serves this request: check the product, collection or app "
                "configuration behind it, and contact the platform's support with the request time if it persists."]
    return [f"{where} on {page}. Check how the server handles this request (logs around the test time)."]


def _xss_actions(f: FailureFacts) -> list[str]:
    page = _path(f.final_url) or f.route
    if f.platform in HOSTED_PLATFORMS:
        return [f"On {page}, user input is rendered as HTML. Find the theme section or app that outputs it and escape it "
                "(Liquid: use the | escape filter); report it to the app developer if it comes from an app."]
    return [f"On {page}, escape user input before rendering it (context-aware output encoding) and add a "
            "Content-Security-Policy."]


def cluster_key(f: FailureFacts, v: Verdict) -> str:
    """Failures with the same cause on different pages share a key, so they get one conclusion (audit item 15).

    The page is deliberately not part of the key for checks (TC-0002 and TC-0007 fail the same 'redirect to login'
    check on different pages); the failing request or script is part of it for HTTP and script errors."""
    target = ""
    if f.failed_action == "assert_http_ok":
        m = re.search(r"(GET|POST|PUT|PATCH|DELETE)\s+(\S+)\s*->\s*(\d+)", f.error_message)
        if m:
            template = re.sub(r"/[^/]*\d[^/]*", "/{id}", _path(m.group(2)))
            target = f"{m.group(1)} {template} {m.group(3)}"
        else:
            target = "document"
    elif f.failed_action == "assert_no_console_errors":
        target = _norm_message((f.console_errors or [{}])[0].get("text", ""))
    elif v.bucket == BUCKET_TEST and f.error_type == "Locator":
        target = f.failed_locator.lower()
    basis = "|".join([v.bucket, v.classification, f.failed_action, f.failed_step_details.get("reason", ""),
                      _norm_message(f.error_message), f.test_condition.lower(), target])
    return hashlib.sha256(basis.encode()).hexdigest()[:20]
