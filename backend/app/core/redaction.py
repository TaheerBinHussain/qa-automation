"""Secret and personal-data redaction.

Used before (a) writing application logs, (b) sending any content to an LLM,
and (c) rendering reports. Known secret values (credential passwords, tokens,
cookies) are registered at runtime so they can be scrubbed verbatim in addition
to the generic pattern-based redaction.
"""
from __future__ import annotations

import re
import threading
from typing import Any, Iterable

REDACTED = "[REDACTED]"

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Authorization headers / bearer tokens
    (re.compile(r"(?i)(authorization\s*[:=]\s*)(bearer|basic|token)\s+[A-Za-z0-9\-._~+/=]+"), r"\1\2 " + REDACTED),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9\-._~+/]+=*"), "Bearer " + REDACTED),
    # JWTs
    (re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\b"), REDACTED),
    # key=value secrets in query strings, JSON, form bodies, cookies
    (
        re.compile(
            r"(?i)([\"']?(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?token|refresh[_-]?token|"
            r"session(?:id)?|sid|csrf[_-]?token|auth|client[_-]?secret|private[_-]?key)[\"']?\s*[:=]\s*[\"']?)"
            r"([^\"'&;,\s}]+)"
        ),
        r"\1" + REDACTED,
    ),
    # Credentials in URLs: scheme://user:pass@host
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)([^/\s:@]+):([^/\s@]+)@"), r"\1" + REDACTED + ":" + REDACTED + "@"),
    # Common provider keys
    (re.compile(r"\b(?:sk|pk|rk)_(?:live|test)_[A-Za-z0-9]{10,}\b"), REDACTED),
    (re.compile(r"\bgsk_[A-Za-z0-9]{20,}\b"), REDACTED),
    # OpenAI (sk-…, sk-proj-…, sk-svcacct-…) and Google (AIza…) API keys
    (re.compile(r"\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{20,}"), REDACTED),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), REDACTED),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), REDACTED),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), REDACTED),
    (re.compile(r"\bxox[abpr]-[A-Za-z0-9-]{10,}\b"), REDACTED),
]

_CARD_RE = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")


def _luhn_ok(number: str) -> bool:
    digits = [int(c) for c in number if c.isdigit()]
    if not 13 <= len(digits) <= 19:
        return False
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _mask_card(match: re.Match[str]) -> str:
    return "[REDACTED_CARD]" if _luhn_ok(match.group(0)) else match.group(0)

_PII_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
    (re.compile(r"(?<!\d)\+?\d{1,3}[ .-]?\(?\d{3}\)?[ .-]?\d{3}[ .-]?\d{4}(?!\d)"), "[REDACTED_PHONE]"),
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[REDACTED_SSN]"),
]


class SecretRegistry:
    """Thread-safe registry of literal secret values that must never be emitted."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._values: set[str] = set()

    def register(self, *values: str | None) -> None:
        with self._lock:
            for v in values:
                if v and len(v) >= 4:
                    self._values.add(v)

    def unregister(self, *values: str | None) -> None:
        with self._lock:
            for v in values:
                self._values.discard(v or "")

    def values(self) -> list[str]:
        with self._lock:
            # Longest first so overlapping values are fully masked.
            return sorted(self._values, key=len, reverse=True)


secret_registry = SecretRegistry()


def redact_text(text: str | None, *, extra_secrets: Iterable[str] = (), pii: bool = False) -> str:
    if not text:
        return text or ""
    out = text
    for secret in list(extra_secrets) + secret_registry.values():
        if secret and len(secret) >= 4:
            out = out.replace(secret, REDACTED)
    for pattern, repl in _PATTERNS:
        out = pattern.sub(repl, out)
    out = _CARD_RE.sub(_mask_card, out)
    if pii:
        for pattern, repl in _PII_PATTERNS:
            out = pattern.sub(repl, out)
    return out


def redact_obj(obj: Any, *, extra_secrets: Iterable[str] = (), pii: bool = False, mask_keys: bool = True) -> Any:
    """Recursively redact strings inside dicts/lists. With mask_keys, values under sensitive keys are masked entirely."""
    extra = list(extra_secrets)
    sensitive_keys = {
        "password", "passwd", "secret", "token", "access_token", "refresh_token", "api_key", "apikey",
        "authorization", "cookie", "cookies", "set-cookie", "session", "storage_state", "client_secret",
        "private_key", "x-api-key",
    }
    if isinstance(obj, dict):
        result = {}
        for k, v in obj.items():
            if mask_keys and isinstance(k, str) and k.lower() in sensitive_keys and v not in (None, "", [], {}):
                result[k] = REDACTED
            else:
                result[k] = redact_obj(v, extra_secrets=extra, pii=pii, mask_keys=mask_keys)
        return result
    if isinstance(obj, list):
        return [redact_obj(v, extra_secrets=extra, pii=pii, mask_keys=mask_keys) for v in obj]
    if isinstance(obj, str):
        return redact_text(obj, extra_secrets=extra, pii=pii)
    return obj
