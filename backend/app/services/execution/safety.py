"""Safe mode for production targets (audit item 32).

RUN-2026-000021 submitted the newsletter form with a fresh address dozens of times, attempted logins with wrong
passwords, submitted contact forms and sent an XSS probe - all on a live store. On a project whose environment type
is "production" (the default), a run now:

  * skips login attempts, security probes and anything that creates data unless the project opts in;
  * caps the number of form submissions per run (validation-only submissions included);
  * uses the configured test email address for {{unique.email}} and never retries a test that submits a form.

Every skipped test gets a stated reason, so the report says what was not tested and why.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

ENVIRONMENT_TYPES = ("production", "staging", "development")

LOGIN = "login_attempt"
PROBE = "security_probe"
CREATES_DATA = "creates_data"
SUBMITS_FORM = "submits_form"

_CREDENTIAL = re.compile(r"\{\{\s*credential\.", re.I)
_PASSWORD_TARGET = re.compile(r"pass(word|wd)|kennwort|contrase", re.I)
_PROBE_VALUE = re.compile(r"<\s*script|on(error|load)\s*=|javascript:|'\s*or\s+'?1'?\s*=\s*'?1|--\s*$|;\s*drop\s+table|\.\./\.\./|"
                          r"\$\{\{|\{\{\s*7\s*\*\s*7", re.I)
_SUBMIT = re.compile(r"\b(submit|subscribe|sign ?up|register|send|sign ?in|log ?in|create (an )?account|contact|save|"
                     r"post|apply|request|book|join|continue|place order|checkout)\b", re.I)
_SEARCH = re.compile(r"\bsearch\b", re.I)
_UNIQUE = re.compile(r"\{\{\s*unique\.(email|username|id)\s*\}\}", re.I)
_EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[a-z]{2,}", re.I)
_ADD_TO_CART = re.compile(r"add[ -]?to[ -]?(cart|bag|basket)", re.I)


@dataclass
class SafetyPolicy:
    environment_type: str = "production"
    max_form_submissions: int = 5
    test_email: str = ""
    allow_login_attempts: bool = False
    allow_security_probes: bool = False
    allow_data_creation: bool = False

    @property
    def safe(self) -> bool:
        return self.environment_type == "production"

    @classmethod
    def from_settings(cls, environment_type: str | None, safe_mode: dict | None) -> "SafetyPolicy":
        sm = safe_mode or {}
        env = environment_type if environment_type in ENVIRONMENT_TYPES else "production"
        return cls(environment_type=env, max_form_submissions=int(sm.get("max_form_submissions", 5)),
                   test_email=str(sm.get("test_email") or ""), allow_login_attempts=bool(sm.get("allow_login_attempts")),
                   allow_security_probes=bool(sm.get("allow_security_probes")),
                   allow_data_creation=bool(sm.get("allow_data_creation")))

    def as_dict(self) -> dict[str, Any]:
        return {"environment_type": self.environment_type, "safe_mode": self.safe,
                "max_form_submissions": self.max_form_submissions, "test_email_configured": bool(self.test_email),
                "allow_login_attempts": self.allow_login_attempts, "allow_security_probes": self.allow_security_probes,
                "allow_data_creation": self.allow_data_creation}


def _target_text(step: dict) -> str:
    loc = step.get("locator") or {}
    return " ".join(str(x or "") for x in (step.get("description"), loc.get("value"), loc.get("role")))


def classify_test(steps: list[dict], *, category: str = "", tags: list[str] | None = None) -> set[str]:
    """What a test does to the site, from its steps alone (works for generated, edited and imported tests)."""
    flags: set[str] = set()
    tags = tags or []
    fills: list[str] = []
    for i, st in enumerate(steps):
        action = st.get("action", "")
        value = str(st.get("value") or "")
        target = _target_text(st)
        if _CREDENTIAL.search(value) or (action in ("fill", "type") and _PASSWORD_TARGET.search(target)):
            flags.add(LOGIN)
        if action in ("fill", "type") and _PROBE_VALUE.search(value):
            flags.add(PROBE)
        if action == "assert_no_script_execution" or "security-probe" in tags:
            flags.add(PROBE)
        if action in ("fill", "type", "select_option", "check"):
            fills.append(value)
        if action == "api_request" and str(st.get("method") or "GET").upper() in ("POST", "PUT", "PATCH", "DELETE"):
            flags |= {SUBMITS_FORM, CREATES_DATA}
        loc = st.get("locator") or {}
        is_link = loc.get("role") == "link" or str(loc.get("value", "")).startswith("a[") or \
            bool(re.search(r"\blink\b", st.get("description") or "", re.I))
        submits = (action in ("click", "dblclick") and not is_link and _SUBMIT.search(target)
                   and not _SEARCH.search(target) and not _ADD_TO_CART.search(target)) or \
                  (action == "press" and (value or "Enter").lower() == "enter" and fills and not _SEARCH.search(target))
        if submits:
            flags.add(SUBMITS_FORM)
            # Valid-looking data is accepted and stored (a subscriber, a message, an account); an invalid or empty
            # value is a validation check that the site rejects.
            if any(_UNIQUE.search(f) or _EMAIL.search(f) or _CREDENTIAL.search(f) for f in fills) or \
                    (fills and not any(_looks_invalid(f) for f in fills)):
                flags.add(CREATES_DATA)
    if category in ("authentication", "session") and any(s.get("action") in ("fill", "type") for s in steps) and \
            any(_PASSWORD_TARGET.search(_target_text(s)) or _CREDENTIAL.search(str(s.get("value") or "")) for s in steps):
        flags.add(LOGIN)
    return flags


def _looks_invalid(value: str) -> bool:
    v = value.strip()
    return v == "" or v.startswith("{{repeat:") or bool(re.fullmatch(r"not-an-email|invalid|abc|a|x+|\d{1,2}|-\d+", v, re.I)) \
        or ("@" in v and not _EMAIL.search(v)) or v.endswith("@")


@dataclass
class SafetyPlan:
    skip: dict[str, str] = field(default_factory=dict)  # test_key -> reason
    no_retry: set[str] = field(default_factory=set)
    flags: dict[str, list[str]] = field(default_factory=dict)
    submissions_allowed: int = 0

    def summary(self) -> dict[str, Any]:
        reasons: dict[str, int] = {}
        for r in self.skip.values():
            k = r.split(":", 1)[0]
            reasons[k] = reasons.get(k, 0) + 1
        return {"skipped": len(self.skip), "by_reason": reasons, "form_submissions_allowed": self.submissions_allowed}


def plan_run(tests: list[Any], policy: SafetyPolicy) -> SafetyPlan:
    """Decide, before anything runs, which tests may touch the production site. `tests` need test_key, steps,
    category, priority and tags; higher priority tests get the limited form submissions first."""
    plan = SafetyPlan()
    order = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
    for t in sorted(tests, key=lambda t: (order.get(t.priority, 2), t.test_key)):
        flags = classify_test(t.steps, category=t.category, tags=list(getattr(t, "tags", []) or []))
        plan.flags[t.test_key] = sorted(flags)
        if SUBMITS_FORM in flags:
            plan.no_retry.add(t.test_key)  # a retry would submit the form again
        if not policy.safe:
            continue
        uses_unique_email = any(_UNIQUE.search(str(s.get("value") or "")) and "email" in str(s.get("value")).lower()
                                for s in t.steps)
        if LOGIN in flags and not policy.allow_login_attempts:
            plan.skip[t.test_key] = "Safe mode: login attempts on a production site need opt-in (allow_login_attempts)"
        elif PROBE in flags and not policy.allow_security_probes:
            plan.skip[t.test_key] = "Safe mode: security probes on a production site need opt-in (allow_security_probes)"
        elif CREATES_DATA in flags and not policy.allow_data_creation:
            plan.skip[t.test_key] = ("Safe mode: this test would create data on the production site (a subscription, "
                                     "message or account); it needs opt-in (allow_data_creation)")
        elif uses_unique_email and not policy.test_email:
            plan.skip[t.test_key] = "Safe mode: configure a test email address before tests enter email addresses in production"
        elif SUBMITS_FORM in flags:
            if plan.submissions_allowed >= policy.max_form_submissions:
                plan.skip[t.test_key] = (f"Safe mode: form submission limit reached ({policy.max_form_submissions} per run "
                                         "on a production site)")
            else:
                plan.submissions_allowed += 1
    return plan


def resolve_test_email(template: str, unique: str) -> str:
    """The configured test address, made unique per execution when it supports plus addressing."""
    if "{unique}" in template:
        return template.replace("{unique}", unique)
    local, _, domain = template.partition("@")
    return f"{local}+{unique}@{domain}" if domain else template
