"""Test-suite validation, deduplication and prioritization (spec §2.6, §14, TEST_VALIDATION job).

* Validates each test against the Application Map: element references must exist,
  otherwise the step is labelled `inferred` (the AI may not silently invent UI).
* Every navigation target must be inside the configured scope.
* Destructive actions are detected and the test is marked destructive (disabled by default).
* Structural completeness: starts with navigation, contains at least one assertion.
* Exact and near-duplicate detection (normalized steps hash + normalized title).
* Priority normalization for critical flows; confidence adjusted by findings.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlparse

from app.services.scope import Scope

DESTRUCTIVE_TEXT = re.compile(
    r"\b(delete|remove|destroy|drop|erase|purge|deactivate|terminate|close account|cancel (subscription|order|account)|"
    r"unsubscribe|place order|confirm order|buy now|purchase|pay now|submit payment|transfer|send money|reset password)\b", re.I)
ASSERT_ACTIONS_PREFIX = "assert_"
# Claims that content is protected. Only valid when discovery actually observed pages that require login;
# age-verification gates, cookie/consent banners and newsletter popups are not access control.
ACCESS_CLAIM = re.compile(
    r"access control|unauthori[sz]ed|unauthenticated|protected (page|content|product|area)|restricted (content|access|page|catalog)|"
    r"age[\s-]?(verification|restricted|gate)|redirect\w* (to |unauthenticated \w+ to )?(the )?log ?in", re.I)


@dataclass
class ValidationReport:
    issues: list[str] = field(default_factory=list)
    inferred_items: list[str] = field(default_factory=list)
    blocking: bool = False
    is_destructive: bool = False
    confidence: float = 0.5
    priority: str = "P2"
    dedupe_hash: str = ""
    title_key: str = ""


def _index_elements(app_map: dict) -> tuple[dict[str, dict], dict[str, dict]]:
    by_key: dict[str, dict] = {}
    by_locator: dict[str, dict] = {}
    for p in app_map.get("pages", []):
        for e in p.get("elements", []):
            by_key[e["element_key"]] = {**e, "_page": p["page_key"], "_route": p["route"]}
            for l in e.get("locators", []):
                by_locator[_loc_key(l)] = by_key[e["element_key"]]
    return by_key, by_locator


def _loc_key(l: dict) -> str:
    return f"{l.get('strategy')}|{(l.get('role') or '').lower()}|{str(l.get('value', '')).strip().lower()}"


def _norm_value(v: Any) -> str:
    s = "" if v is None else str(v)
    s = re.sub(r"\{\{\s*unique\.[a-z]+\s*\}\}", "{{unique}}", s)
    return s.strip().lower()


def steps_hash(steps: list[dict]) -> str:
    norm = []
    for s in steps:
        loc = s.get("locator") or {}
        norm.append([s.get("action"), loc.get("element_ref") or _loc_key(loc) if loc else "", _norm_value(s.get("value"))])
    return hashlib.sha256(json.dumps(norm).encode()).hexdigest()


def title_key(title: str) -> str:
    t = re.sub(r"[^a-z0-9 ]+", " ", title.lower())
    stop = {"the", "a", "an", "on", "in", "with", "is", "are", "and", "of", "to", "for", "page", "test", "verify", "check", "that"}
    return " ".join(sorted(w for w in t.split() if w not in stop))


def validate_test(spec: dict, app_map: dict, scope: Scope, base_url: str, *, indexes=None) -> tuple[dict, ValidationReport]:
    """Return (possibly annotated spec, report). The spec's steps get element_ref / inferred filled in."""
    by_key, by_locator = indexes or _index_elements(app_map)
    rep = ValidationReport(confidence=float(spec.get("confidence", 0.5)), priority=spec.get("priority", "P2"))
    inferred = list(spec.get("inferred_items") or [])
    steps = spec.get("steps") or []
    route_to_page = {p["route"]: p for p in app_map.get("pages", [])}

    if not steps or steps[0].get("action") not in ("goto", "set_viewport", "api_request"):
        rep.issues.append("Test does not start by navigating to an in-scope URL")
        if not any(s.get("action") == "goto" for s in steps):
            rep.blocking = True
    if not any(str(s.get("action", "")).startswith(ASSERT_ACTIONS_PREFIX) or str(s.get("action", "")).startswith("audit_") or
               (s.get("action") == "api_request" and s.get("expect_status")) for s in steps):
        rep.issues.append("Test has no assertion step; it cannot verify the expected result")
        rep.blocking = True

    for i, s in enumerate(steps, start=1):
        # Auto-correct a common AI mistake: checking visible text via assert_attribute("text=...").
        if s.get("action") == "assert_attribute" and re.match(r"^\s*(text|innertext|textcontent|label)\s*=", str(s.get("value") or ""), re.I):
            s["action"] = "assert_text"
            s["value"] = str(s["value"]).split("=", 1)[1].strip()
            rep.issues.append(f"Step {i}: auto-corrected assert_attribute(text=…) to assert_text")
        action = s.get("action")
        if action in ("goto", "api_request") and s.get("value") and "{{" not in str(s.get("value")):
            url = urljoin(base_url, s["value"])
            if not scope.is_url_allowed(url):
                rep.issues.append(f"Step {i}: URL {s['value']} is outside the allowed testing scope")
                rep.blocking = True
            elif scope.is_path_excluded(url):
                rep.issues.append(f"Step {i}: URL {s['value']} is in an excluded path")
                rep.blocking = True
            elif action == "goto":
                route = urlparse(url).path or "/"
                if route not in route_to_page and not s.get("inferred") and "qa-nonexistent" not in route:
                    s["inferred"] = True
                    inferred.append(f"Step {i}: route {route} was not observed during discovery")
        if action in ("assert_url", "wait_for_url", "goto") and re.match(r"^\s*(tel|mailto|sms|whatsapp|intent):", str(s.get("value") or ""), re.I):
            rep.issues.append(f"Step {i}: browsers do not navigate to '{str(s.get('value')).split(':')[0]}:' links during "
                              "automation; assert the link's href instead (assert_attribute value=\"href=tel:...\")")
            rep.blocking = True
        if action == "api_request" and s.get("method") in ("POST", "PUT", "PATCH", "DELETE"):
            if s.get("method") == "DELETE":
                rep.is_destructive = True
        loc = s.get("locator")
        if loc:
            ref = loc.get("element_ref")
            el = by_key.get(ref) if ref else None
            if "[REDACTED" in str(loc.get("value", "")):
                # Privacy redaction hid real page text from the AI; rebuild the locator from the observed element.
                if el is not None and el.get("locators"):
                    s["locator"] = loc = dict(next((l for l in el["locators"] if l["strategy"] in ("css", "testid")), el["locators"][0]),
                                              element_ref=el["element_key"])
                    loc.pop("attr", None)
                    rep.issues.append(f"Step {i}: locator rebuilt from the application map (page text was redacted for the AI)")
                else:
                    rep.issues.append(f"Step {i}: locator refers to redacted text and cannot be resolved")
                    rep.blocking = True
            if ref and el is None:
                s["inferred"] = True
                loc["element_ref"] = None
                inferred.append(f"Step {i}: element {ref} does not exist in the Application Map")
            if el is None:
                el = by_locator.get(_loc_key(loc))
                if el is not None:
                    loc["element_ref"] = el["element_key"]
            if el is None and not s.get("inferred"):
                s["inferred"] = True
                inferred.append(f"Step {i}: locator {loc.get('strategy')}={str(loc.get('value'))[:60]!r} not observed in the Application Map")
            if el is not None and str(action).startswith("assert_") and loc.get("strategy") in ("role", "text") \
                    and re.search(r"\d", str(loc.get("value", ""))):
                # Labels containing numbers (cart counters, totals) change during the test: use a structural locator first.
                css = next((l for l in el.get("locators", []) if l["strategy"] in ("testid", "css")), None)
                if css and css.get("value") != loc.get("value"):
                    s["fallback_locators"] = [dict(loc)] + list(s.get("fallback_locators") or [])
                    s["locator"] = loc = {k: v for k, v in css.items() if k != "attr"} | {"element_ref": el["element_key"]}
            if el is not None:
                # Enrich with fallbacks from the observed element to reduce locator fragility.
                if not s.get("fallback_locators"):
                    fb = [dict(l, element_ref=el["element_key"]) for l in el.get("locators", [])
                          if _loc_key(l) != _loc_key(loc)][:3]
                    for l in fb:
                        l.pop("attr", None)
                    s["fallback_locators"] = fb
                if action in ("click", "press", "dblclick") and el.get("is_destructive"):
                    rep.is_destructive = True
        if str(action).startswith("assert_") and "[REDACTED" in str(s.get("value") or ""):
            rep.issues.append(f"Step {i}: expected value was redacted for privacy; edit the test to use the real text")
            rep.blocking = True
        if action in ("click", "press") and DESTRUCTIVE_TEXT.search(f"{s.get('description', '')} {loc.get('value', '') if loc else ''}"):
            rep.is_destructive = True

    claim = " ".join(str(spec.get(k) or "") for k in ("title", "test_condition", "expected_result"))
    if ACCESS_CLAIM.search(claim) and not any(p.get("requires_auth") for p in app_map.get("pages", [])):
        rep.issues.append("Assumes access control that discovery did not observe (no page requires login); age-verification "
                          "and consent popups are not access control")
        rep.blocking = True

    if spec.get("is_destructive"):
        rep.is_destructive = True

    inferred = list(dict.fromkeys(inferred))
    rep.inferred_items = inferred
    # Confidence: penalize inferred elements and structural issues, never raise above the AI's own estimate.
    penalty = 0.07 * len([x for x in inferred if x.startswith("Step")]) + 0.1 * len(rep.issues)
    rep.confidence = round(max(0.05, min(rep.confidence, 1.0) - penalty), 2)
    # Prioritization: critical user flows are never below P1.
    critical = re.search(r"\b(login|log in|sign in|checkout|payment|register|sign up|password)\b", spec.get("title", ""), re.I)
    if critical and rep.priority in ("P2", "P3") and spec.get("category") in ("functional", "authentication", "security"):
        rep.priority = "P1"
    rep.dedupe_hash = steps_hash(steps)
    rep.title_key = title_key(spec.get("title", ""))
    spec["steps"] = steps
    return spec, rep


def dedupe(items: list[tuple[str, ValidationReport]], existing: dict[str, str] | None = None,
           existing_titles: dict[str, str] | None = None) -> dict[str, str]:
    """items: [(temp_id, report)] in preference order. Returns {temp_id: duplicate_of_id}."""
    seen_hash: dict[str, str] = dict(existing or {})
    seen_title: dict[str, str] = dict(existing_titles or {})
    dups: dict[str, str] = {}
    for tid, rep in items:
        if rep.dedupe_hash in seen_hash:
            dups[tid] = seen_hash[rep.dedupe_hash]
        elif rep.title_key and rep.title_key in seen_title:
            dups[tid] = seen_title[rep.title_key]
        else:
            seen_hash[rep.dedupe_hash] = tid
            if rep.title_key:
                seen_title[rep.title_key] = tid
    return dups


PRIORITY_ORDER = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
