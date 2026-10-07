"""Safe mode for production targets (audit item 32).

RUN-2026-000021 submitted the newsletter form with a fresh address dozens of times, attempted logins with wrong
passwords, submitted contact forms and sent an XSS probe - all on a live store. On a project whose environment type
is "production" (the default), a run now:

  * skips login attempts, security probes and anything that creates data unless the project opts in;
  * caps the number of form submissions per run (validation-only submissions included);
  * uses the configured test email address for {{unique.email}} and never retries a test that submits a form.

Every skipped test gets a stated reason, so the report says what was not tested and why.

Classification is generic (Part 5): with the discovery map, a click on a form's submit control or Enter in one of its
fields is a submission; a non-GET form other than search changes data; a control discovery saw sending a
state-changing request changes data; anything that touches payment fields, a payment form or a payment provider is a
payment. Payments never run unless a non-production project allows purchases. Button wording is only a fallback for
tests without element references.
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
PAYMENT = "payment"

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
# Payment fields and providers (field names and autocomplete tokens are not translated).
_PAYMENT_FIELD = re.compile(r"cc-(number|csc|exp)|card[-_ ]?(number|no)|cardnumber|\bcvc\b|\bcvv\b|security[-_ ]?code|"
                            r"\biban\b|expir(y|ation)|kartennummer|num[ée]ro de carte|n[uú]mero de tarjeta|رقم البطاقة", re.I)
_PAYMENT_HOST = re.compile(r"(stripe\.com|paypal\.com|adyen\.com|braintreegateway\.com|klarna\.com|checkout\.com|"
                           r"squareup\.com|mollie\.com|razorpay\.com|payu\.|worldpay\.com|authorize\.net|2checkout\.com|"
                           r"pay\.google\.com|apple\.com/apple-pay|shop\.app/pay)", re.I)
_PAY_WORDS = re.compile(r"\b(pay|pay now|place order|complete (order|purchase)|confirm (order|purchase)|buy now|purchase|"
                        r"bezahlen|zahlungspflichtig bestellen|payer|pagar|pagare|betalen|zapłać|öde)\b|ادفع|支付|購入", re.I)


# The step that completes an order on a checkout page, whatever its form.
_FINAL_WORDS = re.compile(r"\b(finish|complete|confirm|place|submit) ?(my |your |the )?(order|purchase|payment)?\b|"
                          + _PAY_WORDS.pattern, re.I)


def element_facts(app_map: dict | None) -> dict[str, dict]:
    """element_key -> what discovery knows about it: its form (method, purpose, payment fields), whether it is the form's
    submit control, and whether clicking it tried to change data."""
    facts: dict[str, dict] = {}
    for p in (app_map or {}).get("pages", []):
        by_key = {e["element_key"]: e for e in p.get("elements", [])}
        payment_page = bool({"checkout", "payment"} & set(p.get("page_kinds", [])))
        pay_frame = any(_PAYMENT_HOST.search(fr.get("src") or "") for fr in p.get("frames", []))
        explored = {k for st in p.get("states", []) or [] if st.get("effect") in ("navigation", "reveal", "update", "filter", "scroll")
                    for k in (st.get("trigger_path") or [])[-1:]}
        for f in p.get("forms", []):
            fields = [by_key[k] for k in f.get("fields", []) if k in by_key]
            has_payment = any(_PAYMENT_FIELD.search(" ".join(str(e.get(x) or "") for x in
                                                             ("field_name", "label", "placeholder", "css", "autocomplete")))
                              for e in fields)
            # A checkout step that asks for a name or an address pays nothing; a form pays when it has card fields, a
            # pay-style submit ("Place order") or sits next to a payment provider's frame (saucedemo step 1 was
            # skipped as a "purchase", hiding its validation defects).
            pays = has_payment or (payment_page and (bool(_FINAL_WORDS.search(f.get("submit_name") or "")) or pay_frame))
            # A form without a method attribute is usually sent by a script (often POST): unknown, not read-only.
            info = {"form": f["form_key"], "method": (f.get("method") or "unknown").lower(), "purpose": f.get("purpose", ""),
                    "payment": pays}
            for e in fields:
                facts[e["element_key"]] = {**info, "submit": False, "payment_field": bool(_PAYMENT_FIELD.search(
                    " ".join(str(e.get(x) or "") for x in ("field_name", "label", "placeholder", "css"))))}
            if f.get("submit_element_key"):
                facts[f["submit_element_key"]] = {**info, "submit": True, "payment_field": False}
        for e in p.get("elements", []):
            if e.get("changes_data"):
                facts.setdefault(e["element_key"], {})["changes_data"] = True
            if e.get("element_key") in explored and not e.get("form_key") and not e.get("changes_data"):
                # Discovery clicked it (with every data-changing request blocked) and nothing tried to change data.
                facts.setdefault(e["element_key"], {})["explored_safe"] = True
            if payment_page and e.get("element_type") in ("button", "link") and _FINAL_WORDS.search(
                    " ".join(str(e.get(x) or "") for x in ("accessible_name", "text"))):
                facts.setdefault(e["element_key"], {})["payment"] = True  # "Finish" on a checkout overview
    return facts


@dataclass
class SafetyPolicy:
    environment_type: str = "production"
    max_form_submissions: int = 5
    test_email: str = ""
    allow_login_attempts: bool = False
    allow_security_probes: bool = False
    allow_data_creation: bool = False
    # Submitting a form with deliberately invalid or empty data (a validation check). The site should reject it, but a
    # site without server-side validation would store it: off on production unless the project opts in.
    allow_validation_submits: bool = False
    # Completing a purchase or payment: never on production; elsewhere only when the project explicitly allows it.
    allow_purchases: bool = False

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
                   allow_data_creation=bool(sm.get("allow_data_creation")),
                   allow_validation_submits=bool(sm.get("allow_validation_submits")),
                   allow_purchases=bool(sm.get("allow_purchases")) and env != "production")

    def as_dict(self) -> dict[str, Any]:
        return {"environment_type": self.environment_type, "safe_mode": self.safe,
                "max_form_submissions": self.max_form_submissions, "test_email_configured": bool(self.test_email),
                "allow_login_attempts": self.allow_login_attempts, "allow_security_probes": self.allow_security_probes,
                "allow_data_creation": self.allow_data_creation,
                "allow_validation_submits": self.allow_validation_submits, "allow_purchases": self.allow_purchases}


def _target_text(step: dict) -> str:
    loc = step.get("locator") or {}
    return " ".join(str(x or "") for x in (step.get("description"), loc.get("value"), loc.get("role")))


def classify_test(steps: list[dict], *, category: str = "", tags: list[str] | None = None,
                  facts: dict[str, dict] | None = None) -> set[str]:
    """What a test does to the site, from its steps (and, when given, what discovery knows about the elements it uses).
    Works for generated, edited and imported tests."""
    flags: set[str] = set()
    tags = tags or []
    facts = facts or {}
    fills: list[str] = []
    for i, st in enumerate(steps):
        action = st.get("action", "")
        value = str(st.get("value") or "")
        target = _target_text(st)
        el = facts.get((st.get("locator") or {}).get("element_ref") or "") or {}
        if (action in ("fill", "type", "select_option") and (el.get("payment_field") or _PAYMENT_FIELD.search(target))) or \
                (action == "goto" and _PAYMENT_HOST.search(value)) or \
                (action in ("click", "dblclick", "press") and (el.get("payment") or _PAYMENT_HOST.search(target))):
            flags.add(PAYMENT)
        if _CREDENTIAL.search(value) or (action in ("fill", "type") and _PASSWORD_TARGET.search(target)):
            flags.add(LOGIN)
        if action in ("fill", "type") and _PROBE_VALUE.search(value):
            flags.add(PROBE)
        if action == "assert_no_script_execution" or "security-probe" in tags:
            flags.add(PROBE)
        if action == "upload_file":
            flags |= {SUBMITS_FORM, CREATES_DATA}  # an uploaded file is stored on (or processed by) the site
        if action == "audit_add_to_cart":
            flags.add(SUBMITS_FORM)  # may send the cart to the site: stopped in the browser on production by default
        if action == "audit_form_response":
            flags |= {SUBMITS_FORM, CREATES_DATA}  # sends the filled-in form
        if action in ("fill", "type", "select_option", "check"):
            fills.append(value)
        if action == "api_request" and str(st.get("method") or "GET").upper() in ("POST", "PUT", "PATCH", "DELETE"):
            flags |= {SUBMITS_FORM, CREATES_DATA}
        loc = st.get("locator") or {}
        is_link = loc.get("role") == "link" or str(loc.get("value", "")).startswith("a[") or \
            bool(re.search(r"\blink\b", st.get("description") or "", re.I))
        if el.get("changes_data") and action in ("click", "dblclick"):
            flags |= {SUBMITS_FORM, CREATES_DATA}  # discovery saw this control send a state-changing request
            continue
        if el.get("form"):
            # Known from discovery: submitting a form, by its submit control or Enter in one of its fields.
            submits = (action in ("click", "dblclick") and el.get("submit")) or \
                (action == "press" and (value or "Enter").lower() == "enter")
            if submits and el.get("method", "unknown") == "get" or el.get("purpose") in ("search", "filter"):
                submits = False  # a GET form (search, filters) reads, it does not change anything
        elif el.get("explored_safe") and action in ("click", "dblclick"):
            submits = False  # its name sounds like "Continue" or "Checkout", but discovery saw it change nothing
        else:
            submits = (action in ("click", "dblclick") and not is_link and _SUBMIT.search(target)
                       and not _SEARCH.search(target) and not _ADD_TO_CART.search(target)) or \
                      (action == "press" and (value or "Enter").lower() == "enter" and fills and not _SEARCH.search(target))
        if action in ("click", "dblclick") and not is_link and _PAY_WORDS.search(target):
            flags.add(PAYMENT)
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
    block_writes: set[str] = field(default_factory=set)  # run, but no data-sending request may leave the browser
    flags: dict[str, list[str]] = field(default_factory=dict)
    submissions_allowed: int = 0

    def summary(self) -> dict[str, Any]:
        reasons: dict[str, int] = {}
        for r in self.skip.values():
            k = r.split(":", 1)[0]
            reasons[k] = reasons.get(k, 0) + 1
        return {"skipped": len(self.skip), "by_reason": reasons, "form_submissions_allowed": self.submissions_allowed}


def plan_run(tests: list[Any], policy: SafetyPolicy, app_map: dict | None = None) -> SafetyPlan:
    """Decide, before anything runs, which tests may touch the production site. `tests` need test_key, steps,
    category, priority and tags; higher priority tests get the limited form submissions first."""
    plan = SafetyPlan()
    order = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
    facts = element_facts(app_map)
    for t in sorted(tests, key=lambda t: (order.get(t.priority, 2), t.test_key)):
        flags = classify_test(t.steps, category=t.category, tags=list(getattr(t, "tags", []) or []), facts=facts)
        plan.flags[t.test_key] = sorted(flags)
        if SUBMITS_FORM in flags or PAYMENT in flags:
            plan.no_retry.add(t.test_key)  # a retry would submit the form again
        if PAYMENT in flags and not policy.allow_purchases:
            # On every environment: a purchase or payment is only ever completed where a project explicitly allows it.
            plan.skip[t.test_key] = ("Never run: this test would complete a purchase or payment. Allowed only on a "
                                     "non-production target whose project enables purchases (allow_purchases)")
            continue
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
        elif SUBMITS_FORM in flags and not policy.allow_validation_submits and not policy.allow_data_creation:
            # Release bar round 2: two "invalid email" submits reached a live site's server. By default the test still
            # runs, but every data-sending request is stopped in the browser: the browser's own validation is tested,
            # and nothing reaches the live server (opt-in: allow_validation_submits).
            plan.block_writes.add(t.test_key)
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
