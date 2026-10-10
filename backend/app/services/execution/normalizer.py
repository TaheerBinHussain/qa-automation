"""Result Collector / normalization (spec §2.9, §9).

Deterministically maps raw engine outcomes into the common result schema:
status, error_type, severity, confidence and a failure signature used to detect
repeated failures with a common root cause. No AI is involved here: these are
observed facts plus rule-based labels.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

from app.models.enums import ErrorType, ResultStatus, Severity

_KIND_TO_ERROR = {
    "assertion": ErrorType.ASSERTION,
    "locator": ErrorType.LOCATOR,
    "timeout": ErrorType.TIMEOUT,
    "navigation": ErrorType.ENVIRONMENT,
    "scope": ErrorType.SCOPE,
    "auth": ErrorType.AUTHENTICATION,
    "application": ErrorType.APPLICATION,
    "test": ErrorType.UNKNOWN,
    "action": ErrorType.UNKNOWN,
    "environment": ErrorType.ENVIRONMENT,
    "quality": ErrorType.QUALITY,
    "unverified": ErrorType.UNVERIFIED,
    "security": ErrorType.APPLICATION,
    "captcha": ErrorType.ENVIRONMENT,
    "credentials": ErrorType.AUTHENTICATION,
}
# Not a judgement on the product: unverified expectations and runs blocked before the product could be evaluated.
_NO_SEVERITY_KINDS = {"unverified", "captcha", "credentials"}
_ENV_PATTERNS = re.compile(r"ERR_NAME_NOT_RESOLVED|ERR_CONNECTION_(REFUSED|RESET|TIMED_OUT|CLOSED)|ERR_INTERNET_DISCONNECTED|"
                           r"ERR_ADDRESS_UNREACHABLE|ERR_SSL|ERR_CERT|net::ERR_TUNNEL|Target (page|browser).*closed|"
                           r"browser has been closed|could not be resolved", re.I)
_LOGIN_URL = re.compile(r"/(login|signin|sign-in|auth|sso)(\b|/|\?|$)", re.I)

_BASE_SEVERITY = {"P0": Severity.CRITICAL, "P1": Severity.HIGH, "P2": Severity.MEDIUM, "P3": Severity.LOW}
_ORDER = [Severity.LOW, Severity.MEDIUM, Severity.HIGH, Severity.CRITICAL]


def classify_error(kind: str, message: str, *, network_failures: list[dict], console_errors: list[dict],
                   final_url: str, requires_auth: bool, step_action: str,
                   ended_on_login: bool | None = None) -> tuple[str, float]:
    """Return (error_type, confidence in the label). `ended_on_login`: what the browser saw at the end of a signed-in
    test (a login form, or the recorded login's own address); when known it replaces the guess from the address, which
    is wrong for a signed-in page whose own address looks like a login (/auth_ecommerce.html)."""
    if _ENV_PATTERNS.search(message or ""):
        return ErrorType.ENVIRONMENT.value, 0.9
    base = _KIND_TO_ERROR.get(kind, ErrorType.UNKNOWN)
    server_errors = [n for n in network_failures if (n.get("status") or 0) >= 500]
    auth_errors = [n for n in network_failures if n.get("status") in (401, 403)]
    page_errors = [c for c in console_errors if c.get("type") == "pageerror"]

    if base == ErrorType.QUALITY:
        return base.value, 0.95  # measured objectively by the audit engine
    if base == ErrorType.APPLICATION:
        return base.value, 0.9 if (server_errors or page_errors) else 0.75
    if base in (ErrorType.SCOPE, ErrorType.ENVIRONMENT):
        return base.value, 0.85
    if base == ErrorType.AUTHENTICATION:
        return base.value, 0.85
    # Redirected to a login page while an authenticated test was running -> auth problem.
    looks_signed_out = bool(_LOGIN_URL.search(final_url or "")) if ended_on_login is None else ended_on_login
    if requires_auth and looks_signed_out and step_action != "goto":
        return ErrorType.AUTHENTICATION.value, 0.7
    if auth_errors and base in (ErrorType.ASSERTION, ErrorType.LOCATOR):
        return ErrorType.AUTHENTICATION.value, 0.6
    if base in (ErrorType.UNVERIFIED, ErrorType.LOCATOR):
        # The step could not find/act on its element, or checked an expectation never observed: the failed step's
        # own error decides, whatever else is in the logs (a first-party 5xx elsewhere does not make it a defect).
        return base.value, 0.85
    # A failed assertion accompanied by first-party server errors is most likely an application defect.
    if server_errors and base in (ErrorType.ASSERTION, ErrorType.TIMEOUT):
        return ErrorType.APPLICATION.value, 0.8
    if base == ErrorType.ASSERTION:
        return base.value, 0.8
    if base == ErrorType.LOCATOR:
        return base.value, 0.75
    if base == ErrorType.TIMEOUT:
        return base.value, 0.6
    return ErrorType.UNKNOWN.value, 0.4


def is_environment_error(message: str) -> bool:
    return bool(_ENV_PATTERNS.search(message or ""))


SECURITY_CHECKS = {"assert_no_script_execution", "audit_security"}


def severity_for(priority: str, status: str, error_type: str, category: str, *, security_evidence: bool = False) -> str:
    if status in (ResultStatus.PASSED.value, ResultStatus.SKIPPED.value, ResultStatus.ENVIRONMENT.value):
        return ""  # environment outcomes are not product defects, so they carry no severity
    sev = _BASE_SEVERITY.get(priority, Severity.MEDIUM)
    idx = _ORDER.index(sev)
    if error_type == ErrorType.APPLICATION.value:
        idx = max(idx, _ORDER.index(Severity.HIGH))  # server errors / crashes are at least High
    elif error_type in (ErrorType.LOCATOR.value, ErrorType.SCOPE.value, ErrorType.UNKNOWN.value):
        idx = max(0, idx - 1)  # likely test/infra issue rather than product defect
    if category == "security" and security_evidence and error_type in (ErrorType.APPLICATION.value, ErrorType.ASSERTION.value):
        # Only a failed security check is a security finding; a security test failing on anything else (a 503 from
        # telemetry, TC-0094) is not escalated.
        idx = min(3, idx + 1)
    if status == ResultStatus.BLOCKED.value:
        idx = max(0, min(idx, _ORDER.index(Severity.MEDIUM)))
    return _ORDER[idx].value


def failure_signature(error_type: str, message: str, url: str, network_failures: list[dict]) -> str:
    """Stable fingerprint for grouping repeated failures (ignores volatile ids/numbers)."""
    norm_msg = re.sub(r"\d+", "#", (message or "").lower())
    norm_msg = re.sub(r"['\"][^'\"]{0,80}['\"]", "'…'", norm_msg)[:160]
    path = re.sub(r"\d+", "#", re.sub(r"^https?://[^/]+", "", url or "").split("?")[0])
    net = sorted({f"{n.get('method')} {re.sub(r'[0-9]+', '#', re.sub(r'^https?://[^/]+', '', n.get('url', '')).split('?')[0])} "
                  f"{n.get('status')}" for n in network_failures if (n.get('status') or 0) >= 500})[:3]
    basis = f"{error_type}|{norm_msg}|{path}|{'|'.join(net)}"
    return hashlib.sha256(basis.encode()).hexdigest()[:16]


def normalize(raw: dict[str, Any], *, priority: str, category: str, requires_auth: bool) -> dict[str, Any]:
    """Fill error_type, severity, confidence, signature on a raw result dict (in place) and return it."""
    status = raw["status"]
    if status in (ResultStatus.FAILED.value, ResultStatus.BLOCKED.value, ResultStatus.ENVIRONMENT.value):
        et, conf = classify_error(
            raw.get("failure_kind", ""), raw.get("error_message", ""),
            network_failures=raw.get("network_failures", []), console_errors=raw.get("console_errors", []),
            final_url=raw.get("url", ""), requires_auth=requires_auth, step_action=raw.get("failed_action", ""),
            ended_on_login=raw.get("ended_on_login"),
        )
        raw["error_type"] = raw.get("error_type") or et
        raw["confidence"] = conf
        security_evidence = raw.get("failure_kind") == "security" or raw.get("failed_action") in SECURITY_CHECKS
        raw["severity"] = "" if raw.get("failure_kind") in _NO_SEVERITY_KINDS else \
            severity_for(priority, status, raw["error_type"], category, security_evidence=security_evidence)
        raw["failure_signature"] = failure_signature(raw["error_type"], raw.get("error_message", ""), raw.get("url", ""),
                                                     raw.get("network_failures", []))
    else:
        raw.setdefault("error_type", "")
        raw["confidence"] = 1.0 if status == ResultStatus.PASSED.value else 0.9
        raw["severity"] = ""
        raw["failure_signature"] = ""
    return raw
