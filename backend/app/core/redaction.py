"""Secret and personal-data redaction.

Secrets (passwords, tokens, keys) are removed irreversibly wherever text leaves the worker: logs, LLM prompts,
reports. Personal data is handled differently, because test data and evidence must stay exact:

* stored data (application map, test steps, test data, evidence) is never PII-redacted;
* LLM prompts get reversible placeholders ([EMAIL_1]...) that are restored in the model's answer (Pseudonymizer);
* reports redact PII only in captured page content, at display time (redact_obj with pii_keys).

Known secret values are registered at runtime so they can be scrubbed verbatim as well.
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

# Bounded so they never match inside identifiers: digits within a UUID or hash (e.g. "-412345678901") are not a
# phone number, and "logo@2x.png" is not an email address.
_EMAIL_RE = re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.(?!(?:png|jpe?g|gif|svg|webp|avif)\b)[A-Za-z]{2,}\b")
# With a country code, or as a separated national number (555-123-4567, (555) 123 4567); never a bare 10-digit run,
# which is far more often a timestamp or an id.
_PHONE_RE = re.compile(r"(?<![\w-])(?:\+?\d{1,3}[ .-]?\(?\d{3}\)?[ .-]?\d{3}[ .-]?\d{4}|\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4})(?![\w-])")
_SSN_RE = re.compile(r"(?<![\w-])\d{3}-\d{2}-\d{4}(?![\w-])")
_PII_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (_EMAIL_RE, "[REDACTED_EMAIL]"),
    (_PHONE_RE, "[REDACTED_PHONE]"),
    (_SSN_RE, "[REDACTED_SSN]"),
]


class SecretRegistry:
    """Thread-safe registry of literal secret values that must never be emitted."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._values: set[str] = set()

    def register(self, *values: str | None) -> None:
        with self._lock:
            for v in values:
                if redactable(v):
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


# Words a web page itself is made of (type="password", /admin, name="username"). A credential that is one of them hides
# nothing anyone could not guess, and scrubbing it everywhere broke the pages: release bar round 2, site 3
# (automationintesting.online, demo login admin / password) had /admin stored as /[REDACTED] and its form fields lost
# their names.
_MARKUP_WORDS = frozenset({"admin", "administrator", "password", "passwd", "user", "username", "login", "logout",
                           "guest", "test", "demo", "root", "email", "account", "submit"})


def redactable(secret: str | None) -> bool:
    return bool(secret) and len(secret) >= 4 and secret.strip().lower() not in _MARKUP_WORDS


def redact_text(text: str | None, *, extra_secrets: Iterable[str] = (), pii: bool = False) -> str:
    if not text:
        return text or ""
    out = text
    for secret in list(extra_secrets) + secret_registry.values():
        if redactable(secret):
            out = out.replace(secret, REDACTED)
    for pattern, repl in _PATTERNS:
        out = pattern.sub(repl, out)
    out = _CARD_RE.sub(_mask_card, out)
    if pii:
        for pattern, repl in _PII_PATTERNS:
            out = pattern.sub(repl, out)
    return out


def redact_obj(obj: Any, *, extra_secrets: Iterable[str] = (), pii: bool = False, mask_keys: bool = True,
               pii_keys: frozenset[str] = frozenset()) -> Any:
    """Recursively redact strings inside dicts/lists. With mask_keys, values under sensitive keys are masked entirely.
    Values under `pii_keys` (e.g. captured page content in a report) are also PII-redacted."""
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
                result[k] = redact_obj(v, extra_secrets=extra, pii=pii or (isinstance(k, str) and k in pii_keys),
                                       mask_keys=mask_keys, pii_keys=pii_keys)
        return result
    if isinstance(obj, list):
        return [redact_obj(v, extra_secrets=extra, pii=pii, mask_keys=mask_keys, pii_keys=pii_keys) for v in obj]
    if isinstance(obj, str):
        return redact_text(obj, extra_secrets=extra, pii=pii)
    return obj


class Pseudonymizer:
    """Reversible PII placeholders for text sent to an LLM.

    The model sees [EMAIL_1], [PHONE_1]... instead of personal data; `restore` puts the real values back into its
    answer, so a generated test can still assert the site's real contact address. Secrets are never restorable:
    they are removed by redact_text before pseudonymization.
    """

    def __init__(self) -> None:
        self._token_of: dict[tuple[str, str], str] = {}
        self._value_of: dict[str, str] = {}

    def _token(self, kind: str, value: str) -> str:
        key = (kind, value)
        if key not in self._token_of:
            n = sum(1 for k, _ in self._token_of if k == kind) + 1
            tok = f"[{kind}_{n}]"
            self._token_of[key] = tok
            self._value_of[tok] = value
        return self._token_of[key]

    def text(self, value: str) -> str:
        for kind, rx in (("EMAIL", _EMAIL_RE), ("PHONE", _PHONE_RE), ("SSN", _SSN_RE)):
            value = rx.sub(lambda m, k=kind: self._token(k, m.group(0)), value)
        return value

    def apply(self, obj: Any) -> Any:
        if isinstance(obj, dict):
            return {k: self.apply(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self.apply(v) for v in obj]
        return self.text(obj) if isinstance(obj, str) else obj

    def restore(self, obj: Any) -> Any:
        if not self._value_of:
            return obj
        if isinstance(obj, dict):
            return {k: self.restore(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self.restore(v) for v in obj]
        if isinstance(obj, str) and "[" in obj:
            return _TOKEN_RE.sub(lambda m: self._value_of.get(m.group(0), m.group(0)), obj)
        return obj


_TOKEN_RE = re.compile(r"\[(?:EMAIL|PHONE|SSN)_\d+\]")
