"""Test-suite validation, deduplication and prioritization (spec §2.6, §14, TEST_VALIDATION job).

* Validates each test against the Application Map: element references must exist,
  otherwise the step is labelled `inferred` (the AI may not silently invent UI).
* Grounding: a test whose expectation contradicts what discovery observed (a redirect on a page that loaded
  publicly, an age gate that is hidden, access control where no page needs login) is a hypothesis. It needs review,
  is never P0 and never runs unreviewed.
* Expected text that was never observed on the site becomes a soft check: if it fails, the expectation is
  unverified, not an application defect.
* Locators are checked against the observed element (exists, visible to users, enabled, on the page the step is on,
  unique); an invented locator next to a valid element reference is replaced by the observed one.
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
from urllib.parse import unquote_plus, parse_qsl, urljoin, urlparse

from app.schemas.domain import RULE_ACTIONS
from app.services.discovery.crawlcontrol import is_error_page
from app.services.discovery.sitekind import assumes_store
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
# A test claiming to act as a signed-in user.
AUTH_CLAIM = re.compile(r"\b(as (an? )?(authenticated|logged[- ]in|signed[- ]in) (user|customer)|while (logged|signed) in|"
                        r"after (logging|signing) in|authenticated user)\b", re.I)
NAVIGATION_TITLE = re.compile(r"\b(navigat\w*|between|from\b.+\bto\b|go(es)? to|goes? back|journey|opens?|visits?)\b", re.I)
# Pages a navigation title may name, and the paths that count as visiting them.
PAGE_CONCEPTS: dict[str, tuple[str, str]] = {
    "home": (r"\b(home|start) ?page\b|\bhome\b", r"^/$"),
    "catalog": (r"\bcatalog(ue)?\b|\bshop all\b|\ball products\b|\bcollections? (page|list)",
                r"^/(collections(/[^/]+)?|catalog|shop|products)$"),
    "cart": (r"\b(cart|basket|bag) page\b|\bto (the )?(cart|basket)\b", r"^/cart\b"),
    "contact": (r"\bcontact (us )?page\b", r"contact"),
    "blog": (r"\bblog\b", r"/blogs?\b"),
    "search": (r"\bsearch (results )?page\b", r"^/search"),
}
LOGIN_URL = re.compile(r"log[-_ ]?in|sign[-_ ]?in|(^|/)account\b|(^|/)auth\b|(^|/)sso\b", re.I)
CREDENTIAL_PLACEHOLDER = re.compile(r"\{\{\s*credential\.", re.I)
TEXT_EXPECTATIONS = ("assert_text", "assert_validation_message", "assert_title")
ELEMENT_ACTIONS = ("click", "dblclick", "fill", "clear", "type", "select_option", "check", "uncheck", "press", "hover",
                   "upload_file")
# Generic CSS that matches many elements; never a usable primary locator on its own.
GENERIC_CSS = re.compile(r"^\s*(button|a|input|div|span|form|textarea|select|li|img|\*)\s*$", re.I)
_CLICK_TARGET = re.compile(r"\b(?i:click|press|tap|select|open|choose|toggle)\s+(?i:on\s+)?(?i:the\s+)?"
                           r"((?:[A-Z][\w'&-]*|[A-Z]{2,})(?:\s+(?:[A-Z][\w'&-]*|[A-Z]{2,}|to|of|and|&|a|the))*)")
_STOP = {"the", "a", "an", "to", "of", "and", "on", "in", "for", "with", "button", "link", "page", "icon", "tab"}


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
    scenario_key: str = ""  # same scenario regardless of page (a global form tested on another page is a duplicate)
    # Must be reviewed by a person before it can run: it contradicts observation or cannot act as written.
    needs_review: bool = False
    review_reasons: list[str] = field(default_factory=list)
    hypothesis: bool = False  # the expected behaviour contradicts what discovery observed

    def review(self, reason: str, *, hypothesis: bool = False) -> None:
        self.needs_review = True
        self.hypothesis = self.hypothesis or hypothesis
        if reason not in self.review_reasons:
            self.review_reasons.append(reason)

    @property
    def tags(self) -> list[str]:
        return (["needs-review"] if self.needs_review else []) + (["hypothesis"] if self.hypothesis else [])


def _norm_text(s: Any) -> str:
    s = str(s or "").lower().replace("’", "'").replace("‘", "'").replace("–", "-").replace("—", "-")
    s = s.replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", s).strip()


def _norm_url(u: Any) -> str:
    """A URL or URL fragment compared the way a 'URL contains' check reads it: decoded, lower-case, no origin."""
    u = unquote_plus(str(u or "")).strip().lower()
    return re.sub(r"^[a-z][a-z0-9+.-]*://[^/]+", "", u)


def _path(url_or_route: str) -> str:
    """Path of a page, including a single-page app's client-side route (/#/pricing is not /)."""
    u = urlparse(url_or_route or "")
    route = u.fragment.lstrip("!").rstrip("/") if u.fragment.startswith(("/", "!/")) else ""
    return ((u.path or "/").rstrip("/") or "/") + (f"#{route}" if route else "")


@dataclass
class MapIndex:
    """Everything the validator needs from an Application Map, computed once per validation job."""

    by_key: dict[str, dict]
    by_locator: dict[str, list[dict]]
    pages_by_path: dict[str, dict]
    observed_text: str  # every text discovery saw rendered (lower-cased, normalized)
    hidden_text: dict[str, str]  # page_key -> texts that exist on the page but are not shown
    page_names: list[tuple[str, str]]  # (lower-cased page title, path)
    protected_paths: set[str] = field(default_factory=set)  # observed to need login (incl. login redirects' targets)
    global_of_form: dict[str, str] = field(default_factory=dict)  # form_key -> global_key
    # (form_key, field name) the browser accepted empty during discovery's validation probe.
    empty_accepted: set[tuple[str, str]] = field(default_factory=set)
    observed_urls: str = ""  # every page URL, route and link href discovery saw (normalized, " | "-joined)
    page_changes: dict[str, str] = field(default_factory=dict)  # page_key -> texts that appeared after interactions

    def observed_in_element(self, text: str, el: dict) -> bool:
        """Expected text checked inside one element: only that element's own text counts (a cart link observed
        as 'Cart' never showed '1'), plus text discovery saw appear on its page after an interaction."""
        t = _norm_text(text).strip("'\"")
        if not t:
            return False
        own = _norm_text(" | ".join(str(el.get(k) or "") for k in ("accessible_name", "text", "label", "placeholder")))
        # Whole words: a '1' inside '$1.99' or 'E-0971' is not the counter showing 1.
        rx = re.compile(r"(?<![\w$.])" + re.escape(t) + r"(?![\w.])")
        return bool(rx.search(own) or rx.search(self.page_changes.get(el.get("_page", ""), "")))

    def template_seen(self, route: str) -> bool:
        from app.services.discovery.crawlcontrol import url_template

        if not hasattr(self, "_templates"):
            self._templates = {url_template(p.get("url") or k) for k, p in self.pages_by_path.items()}
        return url_template("https://x" + route if route.startswith("/") else route) in self._templates

    def url_observed(self, value: str) -> bool:
        v = _norm_url(value)
        return bool(v) and v in self.observed_urls

    def is_protected(self, path: str) -> bool:
        path = _path(path)
        return any(path == p or path.startswith(p.rstrip("/") + "/") for p in self.protected_paths)

    def page_at(self, url_or_route: str) -> dict | None:
        return self.pages_by_path.get(_path(url_or_route))

    def page_like(self, url_or_route: str) -> dict | None:
        """The observed page, or one built from the same template: shops serve a product under several paths
        (/products/x, /collections/all/products/x), and sibling pages (/products/y) share their controls."""
        path = _path(url_or_route)
        if path in self.pages_by_path:
            return self.pages_by_path[path]
        slug = re.search(r"/products/[^/]+$", path)
        if slug:
            same = next((p for k, p in self.pages_by_path.items() if k.endswith(slug.group(0))), None)
            if same is not None:
                return same
            return next((p for k, p in self.pages_by_path.items() if "/products/" in k), None)
        parent = path.rsplit("/", 1)[0]
        return next((p for k, p in self.pages_by_path.items() if k.rsplit("/", 1)[0] == parent and parent), None)

    def observed(self, text: str) -> bool:
        t = _norm_text(text).strip("'\"")
        return bool(t) and t in self.observed_text

    def hidden_on(self, text: str, page: dict | None) -> bool:
        t = _norm_text(text).strip("'\"")
        if not t:
            return False
        pages = [page] if page else []
        hidden = " | ".join(self.hidden_text.get(p.get("page_key", ""), "") for p in pages) if pages else \
            " | ".join(self.hidden_text.values())
        return t in hidden and t not in self.observed_text


def build_index(app_map: dict) -> MapIndex:
    by_key: dict[str, dict] = {}
    by_locator: dict[str, list[dict]] = {}
    pages_by_path: dict[str, dict] = {}
    texts: list[str] = []
    hidden: dict[str, str] = {}
    names: dict[str, str] = {}
    protected: set[str] = set()
    global_of_form: dict[str, str] = {}
    empty_accepted: set[tuple[str, str]] = set()
    urls: list[str] = []
    changes: dict[str, str] = {}
    for p in app_map.get("pages", []):
        urls += [p.get("url", ""), p.get("route", "")] + [e.get("href", "") for e in p.get("elements", [])]
        urls += [l.get("href", "") if isinstance(l, dict) else str(l) for l in p.get("links", []) or []]
        changes[p.get("page_key", "")] = _norm_text(" | ".join(
            [c.get("after", "") for st in p.get("states", []) or [] for c in st.get("changes", [])] +
            [str(v) for st in p.get("states", []) or [] for v in (st.get("count_changes") or {}).values()]))
        for f in p.get("forms", []):
            if f.get("global_key"):
                global_of_form[f["form_key"]] = f["global_key"]
            for v in f.get("validation_observed", []):
                if any(pr.get("input") == "(empty)" and pr.get("valid") is True for pr in v.get("probes", [])):
                    empty_accepted.add((f["form_key"], v.get("name", "")))
        pages_by_path.setdefault(_path(p.get("route", "")), p)
        if p.get("requires_auth"):
            protected.add(_path(p.get("route", "")))
        # Discovery that lands on a login page carrying a return URL saw that URL redirect to login.
        for key, val in parse_qsl(urlparse(p.get("url") or p.get("route") or "").query):
            if key.lower() in ("return_url", "returnurl", "return_to", "redirect", "redirect_uri", "next", "continue") \
                    and "login" in (p.get("page_kinds") or []) and val.startswith("/"):
                protected.add(_path(val))
        texts += [p.get("visible_text", ""), p.get("title", ""), p.get("meta_description", "")]
        texts += [h.get("text", "") for h in p.get("headings", [])]
        texts += list(p.get("observed_error_texts", []))
        # What the page said when discovery submitted a form empty (script validation).
        texts += [(f.get("empty_submit") or {}).get("error", "") for f in p.get("forms", [])]
        for f in p.get("forms", []):
            for v in f.get("validation_observed", []):
                texts += [pr.get("message", "") for pr in v.get("probes", [])]
        for st in p.get("states", []) or []:
            texts += [c.get("after", "") for c in st.get("changes", [])] + list(st.get("revealed_names", []))
        if p.get("hidden_texts"):
            hidden[p.get("page_key", "")] = _norm_text(" | ".join(p["hidden_texts"]))
        title = re.split(r"\s[|\-–—]\s", p.get("title") or "")[0].strip()
        if len(title) >= 4:
            names.setdefault(title.lower(), _path(p.get("route", "")))
        for e in p.get("elements", []):
            item = {**e, "_page": p.get("page_key", ""), "_route": p.get("route", "")}
            by_key[e["element_key"]] = item
            for loc in e.get("locators", []):
                by_locator.setdefault(_loc_key(loc), []).append(item)
            texts += [e.get("accessible_name", ""), e.get("text", ""), e.get("label", ""), e.get("placeholder", "")]
    return MapIndex(by_key=by_key, by_locator=by_locator, pages_by_path=pages_by_path,
                    observed_text=_norm_text(" | ".join(t for t in texts if t)), hidden_text=hidden,
                    page_names=sorted(names.items(), key=lambda kv: -len(kv[0])), protected_paths=protected,
                    global_of_form=global_of_form, empty_accepted=empty_accepted,
                    observed_urls=" | ".join(_norm_url(u) for u in urls if u), page_changes=changes)


# Kept for callers that index once per job.
_index_elements = build_index


def _loc_key(l: dict) -> str:
    value = str(l.get("value", "")).strip().lower()
    if l.get("strategy") in ("css", "xpath"):
        value = value.replace("'", '"')  # input[name='x'] and input[name="x"] are the same selector
    return f"{l.get('strategy')}|{(l.get('role') or '').lower()}|{value}"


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


_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def _tokens(text: str) -> list[str]:
    """Words in any script (Arabic, Cyrillic, Greek...); runs of CJK characters, written without spaces, as pairs."""
    out = []
    for t in re.findall(r"[^\W_]+", text):
        if _CJK.search(t) and len(t) > 2:
            out += [t[i:i + 2] for i in range(len(t) - 1)]
        else:
            out.append(t)
    return out


def title_key(title: str) -> str:
    stop = {"the", "a", "an", "on", "in", "with", "is", "are", "and", "of", "to", "for", "page", "test", "verify", "check", "that"}
    return " ".join(sorted(w for w in _tokens(title.lower()) if w not in stop))


def _words(s: str) -> set[str]:
    return {w for w in _tokens(_norm_text(s)) if (len(w) >= 3 or _CJK.search(w)) and w not in _STOP}


def _best_locator(el: dict) -> dict | None:
    locs = [dict(l) for l in el.get("locators", [])]
    for l in locs:
        l.pop("attr", None)
    semantic = [l for l in locs if l["strategy"] not in ("css", "xpath")]
    structural = [l for l in locs if l["strategy"] in ("css", "xpath")]
    ordered = (structural + semantic) if el.get("ambiguous_name") else (semantic + structural)
    return (ordered[0] | {"element_ref": el["element_key"]}) if ordered else None


_TEXT_INPUT_TYPES = ("", "text", "email", "password", "search", "tel", "url", "number", "date", "time", "datetime-local", "month", "week")
_ACTION_TARGETS = {
    "fill": lambda e: (e.get("element_type") in ("input", "textarea", "textbox", "searchbox", "combobox", "spinbutton")
                       and (e.get("input_type") or "") in _TEXT_INPUT_TYPES) or e.get("tag") == "textarea",
    "clear": lambda e: e.get("element_type") in ("input", "textarea", "textbox", "searchbox", "combobox", "spinbutton"),
    "type": lambda e: e.get("element_type") in ("input", "textarea", "textbox", "searchbox", "combobox", "spinbutton"),
    "select_option": lambda e: e.get("element_type") in ("dropdown", "combobox", "listbox"),
    "check": lambda e: e.get("element_type") in ("checkbox", "radio", "switch"),
    "uncheck": lambda e: e.get("element_type") in ("checkbox", "switch"),
    "upload_file": lambda e: e.get("element_type") == "file_upload" or e.get("input_type") == "file",
}


def _equivalent_on_page(el: dict, page: dict, idx: MapIndex) -> dict | None:
    """The same control on another page (a footer field gets a new element key on every page)."""
    name = _norm_text(el.get("accessible_name"))
    for e in page.get("elements", []):
        if e.get("element_type") == el.get("element_type") and _norm_text(e.get("accessible_name")) == name and name:
            return idx.by_key.get(e["element_key"])
    for e in page.get("elements", []):
        if e.get("css") and e.get("css") == el.get("css"):
            return idx.by_key.get(e["element_key"])
    return None


def validate_test(spec: dict, app_map: dict, scope: Scope, base_url: str, *, indexes: MapIndex | None = None,
                  has_credentials: bool = False) -> tuple[dict, ValidationReport]:
    """Return (possibly annotated spec, report). The spec's steps get element_ref / inferred / soft filled in."""
    idx = indexes if isinstance(indexes, MapIndex) else build_index(app_map)
    rep = ValidationReport(confidence=float(spec.get("confidence", 0.5)), priority=spec.get("priority", "P2"))
    inferred = list(spec.get("inferred_items") or [])
    steps = spec.get("steps") or []
    site = app_map.get("site") or {}
    if site and not site.get("has_store") and assumes_store(spec):
        # Part 4: no cart, checkout or product tests for a site where discovery saw no shop.
        rep.review(f"Assumes an online store (cart / checkout), but discovery observed no products or cart on this "
                   f"{site.get('kind', '')} site", hypothesis=True)
    claim = " ".join(str(spec.get(k) or "") for k in ("title", "test_condition", "expected_result"))
    visited: list[str] = []  # paths the test navigates to or asserts (what its title may refer to)
    navigated: list[str] = []  # paths the test actually opens (what its access checks run against)
    current: dict | None = None  # the observed page the next step runs on (None when unknown)
    last_page: dict | None = None  # the last page known for sure (a form submit usually stays or re-renders there)
    typed: list[str] = []  # values the test itself entered
    clicked_href = ""  # path of the last link clicked: where the test assumes the click goes

    if not steps or steps[0].get("action") not in ("goto", "set_viewport", "api_request"):
        rep.issues.append("Test does not start by navigating to an in-scope URL")
        if not any(s.get("action") == "goto" for s in steps):
            rep.blocking = True
    if not any(str(s.get("action", "")).startswith(ASSERT_ACTIONS_PREFIX) or str(s.get("action", "")).startswith("audit_") or
               (s.get("action") == "api_request" and s.get("expect_status")) for s in steps):
        rep.issues.append("Test has no assertion step; it cannot verify the expected result")
        rep.blocking = True

    for i, s in enumerate(steps, start=1):
        _fix_assertion_shape(s, i, rep)
        action = s.get("action")
        value = s.get("value")
        if action in ("goto", "api_request") and value and "{{" not in str(value):
            url = urljoin(base_url, value)
            if not scope.is_url_allowed(url):
                rep.issues.append(f"Step {i}: URL {value} cannot be tested: {scope.explain(url) or 'outside the allowed scope'}")
                rep.blocking = True
            elif scope.is_path_excluded(url):
                rep.issues.append(f"Step {i}: URL {value} is in an excluded path")
                rep.blocking = True
            elif action == "goto":
                route = _path(url)  # keeps client routes (/#/contact): the path alone made every one the home page
                visited.append(_path(route))
                navigated.append(_path(route))
                current = idx.page_at(route)
                last_page = current or last_page
                if current is None and "qa-nonexistent" not in route:
                    if not s.get("inferred"):
                        s["inferred"] = True
                        inferred.append(f"Step {i}: route {route} was not observed during discovery")
                    # A page nobody saw (an AI's guess such as /contact) needs a person before it runs, unless the
                    # address follows a template discovery did see (another product page) or the test probes errors.
                    if spec.get("category") != "error_handling" and not idx.template_seen(route):
                        rep.review(f"Step {i} opens {route}, a page discovery never found on this site")
        elif action in ("go_back", "go_forward", "reload", "clear_cookies"):
            current = None if action != "reload" else current
        if action in ("assert_url", "wait_for_url", "goto") and re.match(r"^\s*(tel|mailto|sms|whatsapp|intent):", str(value or ""), re.I):
            rep.issues.append(f"Step {i}: browsers do not navigate to '{str(value).split(':')[0]}:' links during "
                              "automation; assert the link's href instead (assert_attribute value=\"href=tel:...\")")
            rep.blocking = True
        if action in ("assert_url", "wait_for_url") and value and clicked_href and not s.get("soft") \
                and str(value).strip().rstrip("/") and str(value).strip().rstrip("/") in clicked_href:
            # The expected URL is the clicked link's href; a script may handle the click instead (Zahrun's 'Search' link
            # opens a drawer, TC-0335), so a different URL needs review rather than counting as a defect.
            s["soft"] = True
            inferred.append(f"Step {i}: expected URL {str(value)[:60]!r} comes from the clicked link's href, not from "
                            "observed navigation; checked as a soft expectation")
        if action == "assert_url" and value:
            raw = str(value).strip("/") if str(value).startswith("/") and str(value).endswith("/") and len(str(value)) > 2 else str(value)
            if not raw.startswith("^"):
                visited.append(_path(raw if raw.startswith("/") else "/" + raw))
            # Expecting a login redirect on a page discovery loaded publicly contradicts what was observed.
            if (current is not None and LOGIN_URL.search(raw) and not LOGIN_URL.search(current.get("route", ""))
                    and not idx.is_protected(current.get("route", "")) and not is_error_page(current)
                    and not any(st.get("action") in ("click", "press") for st in steps[:i - 1])):
                rep.review(f"Step {i} expects a redirect to login from {current.get('route')}, but discovery loaded that "
                           "page publicly without signing in", hypothesis=True)
        if action == "api_request" and s.get("method") in ("POST", "PUT", "PATCH", "DELETE"):
            if s.get("method") == "DELETE":
                rep.is_destructive = True
        if CREDENTIAL_PLACEHOLDER.search(str(value or "")) and not has_credentials:
            msg = "Uses the project's login credentials, but none are configured: it will be reported Blocked until they are"
            if msg not in rep.issues:
                rep.issues.append(msg)

        loc = s.get("locator")
        el = None
        if action in ("fill", "type") and value and "{{" not in str(value):
            typed.append(str(value))
        if loc:
            el = _check_locator(s, i, loc, current or last_page, idx, rep, inferred)
            loc = s.get("locator")
            if el is not None and action in ("click", "press", "dblclick") and el.get("is_destructive"):
                rep.is_destructive = True
            if el is not None and action in ELEMENT_ACTIONS:
                _check_description_matches(s, i, el, rep)
            _fix_property_assertion(s, i, el, rep)
            if el is not None and s.get("action") == "assert_validation_message" and not s.get("soft") \
                    and not (el.get("validation") or {}).get("required") \
                    and (el.get("form_key"), el.get("field_name")) in idx.empty_accepted \
                    and _left_empty(steps[:i - 1], el["element_key"]):
                # TC-0082: discovery saw the browser accept this field empty and it is not marked required, so a
                # 'required' message is an inference (the site may validate on the server, or behind a CAPTCHA).
                s["soft"] = True
                inferred.append(f"Step {i}: discovery observed '{el.get('accessible_name') or el.get('field_name')}' "
                                "accepted empty with no required marker; the validation message is checked as a soft expectation")
        if str(action).startswith("assert_") and "[REDACTED" in str(value or ""):
            rep.issues.append(f"Step {i}: expected value was redacted for privacy; edit the test to use the real text")
            rep.blocking = True
        if action in ("click", "press") and DESTRUCTIVE_TEXT.search(f"{s.get('description', '')} {loc.get('value', '') if loc else ''}"):
            rep.is_destructive = True
        _check_expectation(s, i, current, idx, rep, inferred)
        if action in ("assert_text", "assert_visible") and not s.get("soft") and typed and \
                _norm_text(value or (loc or {}).get("value", "")) in {_norm_text(t) for t in typed}:
            # "The page shows what I typed" (search results mentioning the term, TC-0083) was never observed.
            s["soft"] = True
            inferred.append(f"Step {i}: expects the page to show the value the test entered ({str(value)[:40]!r}); "
                            "discovery never observed that, so it is a soft expectation")
        # Track the page the next step runs on: a link moves the test to its target, submitting a form may navigate
        # anywhere, an unknown control may too. Other clicks (menus, filters, add-to-cart) stay on the page.
        if action in ("click", "press"):
            href = (el or {}).get("href") or ""
            same_page_anchor = "#" in href and current is not None and _path(href) == _path(current.get("route", ""))
            if href and not same_page_anchor and scope.is_url_allowed(urljoin(base_url, href)):
                clicked_href = _path(href)
                visited.append(_path(href))
                navigated.append(_path(href))
                exact = idx.page_at(href)
                like = exact or idx.page_like(href)
                last_page = like or last_page
                # A page of the same template is good enough to find shared controls, not to say one is missing.
                current = exact if exact is not None else ({**like, "_exact": False} if like is not None else None)
            elif el is None or el.get("form_key"):
                current = None

    # ---- whole-test checks ----
    pages_visited = [idx.pages_by_path[p] for p in navigated if p in idx.pages_by_path]
    if ACCESS_CLAIM.search(claim) and not any(idx.is_protected(p) for p in navigated):
        if not idx.protected_paths:
            rep.review("Assumes access control that discovery did not observe (no page requires login); age-verification "
                       "and consent popups are not access control", hypothesis=True)
        else:
            rep.review("Assumes " + (", ".join(sorted({p.get("route", "") for p in pages_visited})) or "a page") +
                       " is protected, but discovery loaded it publicly without signing in (observed protected: " +
                       ", ".join(sorted(idx.protected_paths)[:5]) + ")", hypothesis=True)
    _check_auth(spec, steps, claim, pages_visited, navigated, idx, has_credentials, rep)
    _check_title_matches_steps(spec, visited, idx, rep)

    if spec.get("is_destructive"):
        rep.is_destructive = True

    _check_claims(spec, steps, rep)
    inferred = list(dict.fromkeys(inferred))
    rep.inferred_items = inferred
    # Confidence: penalize inferred elements and structural issues, never raise above the AI's own estimate.
    penalty = 0.07 * len([x for x in inferred if x.startswith("Step")]) + 0.1 * len(rep.issues) + 0.1 * len(rep.review_reasons)
    rep.confidence = round(max(0.05, min(rep.confidence, 1.0) - penalty), 2)
    # Prioritization: critical user flows are never below P1.
    critical = re.search(r"\b(login|log in|sign in|checkout|payment|register|sign up|password)\b", spec.get("title", ""), re.I)
    if critical and rep.priority in ("P2", "P3") and spec.get("category") in ("functional", "authentication", "security"):
        rep.priority = "P1"
    if rep.hypothesis:
        # A hypothesis is never top priority (and therefore never rated Critical) until a person confirms it.
        rep.priority = "P2" if PRIORITY_ORDER.get(rep.priority, 2) < 2 else rep.priority
        rep.confidence = min(rep.confidence, 0.3)
    rep.issues += [f"Needs review: {r}" for r in rep.review_reasons]
    rep.dedupe_hash = steps_hash(steps)
    rep.title_key = title_key(spec.get("title", ""))
    rep.scenario_key = scenario_key(spec, steps, idx)
    spec["steps"] = steps
    from app.services.execution.safety import classify_test

    # What the test would do on a live site (login, probe, creating data, submitting a form): visible before a run.
    effects = [f.replace("_", "-") for f in sorted(classify_test(steps, category=spec.get("category", ""),
                                                                 tags=list(spec.get("tags") or [])))]
    spec["tags"] = [t for t in dict.fromkeys(list(spec.get("tags") or []) + rep.tags + effects)]
    return spec, rep


_UNCHECKED = re.compile(r"\b(un-?checked|not checked|unticked|not ticked|deselected|unselected|not selected)\b", re.I)
_CHECKED = re.compile(r"\b(checked|ticked|selected)\b", re.I)
_EXPECTS_FAILURE = re.compile(r"\b(404|4\d\d|5\d\d|broken|fails? to load|not found|error (code|status|response))\b", re.I)
# "no broken links", "without errors", "does not return 404": the step checks that there is NO failure.
_NEGATED = re.compile(r"\b(no|not|without|never|none of the|free of|does not|doesn't|don't)\b(\s+\w+){0,3}", re.I)
_BEHAVIOUR_CLAIM = re.compile(r"\b(functional|functionality|functions|works?|working|usable|can be used|operates|"
                              r"validat(?:ion|es|ed|e|ing))\b", re.I)
_SMOKE_CLAIM = re.compile(r"\b(loads?|loaded|without errors?|console|no errors?|smoke)\b", re.I)
_PRESENCE = re.compile(r"\b(presen(ce|t)|shown|displayed|visible|appears?|exists?)\b", re.I)
_SUBMIT_WORD = re.compile(r"\b(submit|send|save|continue|sign up|register|subscribe|upload|confirm|place order|finish)\b", re.I)


def _claim_text(title: str) -> str:
    """What the title claims to check, without page names ('Broken Images', "Links") and "Audit: page" suffixes."""
    return re.sub(r"'[^']*'|\"[^\"]*\"|\s:\s.*$|:\s.*$", " ", title or "")


def _check_claims(spec: dict, steps: list[dict], rep: ValidationReport) -> None:
    """A test must check what its title claims (RUN-2026-000029/30: "Verify broken images handling" checked only the
    text, "links on Disappearing Elements" only their visibility, "checkbox form submission" submitted nothing).
    Step descriptions that contradict their action are corrected or sent to review; claims the steps do not check are
    strengthened with the matching audit, or the test is retitled to what it really checks."""
    for i, st in enumerate(steps, start=1):
        a, desc, value = st.get("action"), str(st.get("description") or ""), str(st.get("value") or "")
        if a in ("assert_disabled", "assert_enabled", "assert_checked") and _UNCHECKED.search(desc) and "disabl" not in desc.lower():
            st["action"] = "assert_unchecked"
            rep.issues.append(f"Step {i}: auto-corrected {a} to assert_unchecked ('{desc[:60]}')")
        elif a in ("assert_disabled", "assert_enabled") and _CHECKED.search(desc) and not re.search(r"disabl|enabl", desc, re.I):
            st["action"] = "assert_checked"
            rep.issues.append(f"Step {i}: auto-corrected {a} to assert_checked ('{desc[:60]}')")
        elif a == "assert_http_ok" and _EXPECTS_FAILURE.search(_NEGATED.sub(" ", desc)):
            rep.review(f"Step {i} says it checks for an error ('{desc[:60]}'), but assert_http_ok checks that there is none")
        elif a == "assert_url" and value and not value.startswith("/") and not re.search(r"[./?#=]", value) and \
                (" " in value.strip() or value[:1].isupper()):
            rep.review(f"Step {i}: assert_url expects '{value[:40]}', which is not part of a web address")
    title = spec.get("title") or ""
    claim = _claim_text(title)
    actions = [s.get("action") for s in steps]
    checks = [a for a in actions if str(a).startswith(("assert_", "audit_"))]
    if not checks:
        return
    has_goto = "goto" in actions
    acted = any(a in ("click", "dblclick", "press") for a in actions)
    added = []
    if has_goto and re.search(r"\blinks?\b", claim, re.I) and not _PRESENCE.search(claim) and not acted and \
            "audit_links" not in actions:
        steps.append({"action": "audit_links", "description": "Every link on the page works", "value": None})
        added.append("links")
    if has_goto and re.search(r"\bimages?\b", claim, re.I) and not _PRESENCE.search(claim) and "audit_images" not in actions:
        steps.append({"action": "audit_images", "description": "Every image loads", "value": None})
        added.append("images")
    if added:
        rep.issues.append(f"Strengthened: the title claims {' and '.join(added)}, so the matching audit was added")
        return
    if re.search(r"\bsubmi(t|ssion|tting)\b", claim, re.I) and not any(
            a in ("click", "press") and _SUBMIT_WORD.search(str(s.get("description") or "") + " " +
                                                           str((s.get("locator") or {}).get("value") or ""))
            or a in ("upload_file",) for s, a in zip(steps, actions)):
        rep.review("The title claims a form submission, but no step submits a form")
        return
    presence = {"assert_visible", "assert_title", "assert_http_ok", "assert_no_console_errors", "assert_text",
                "assert_attribute"}
    acts = any(a in ("click", "dblclick", "press", "fill", "type", "select_option", "check", "uncheck", "hover",
                     "upload_file") for a in actions)
    # Checks on the very element that was used, of what it already showed (its own link address, its being shown),
    # say nothing about what using it did (release bar round 2, site 2: "Verify email link functionality" clicked a
    # mailto link and checked its href).
    used = {json.dumps(s.get("locator"), sort_keys=True) for s, a in zip(steps, actions)
            if a in ("click", "dblclick", "press") and s.get("locator")}
    real = [(s, a) for s, a in zip(steps, actions) if str(a).startswith(("assert_", "audit_"))
            and a not in ("assert_http_ok", "assert_no_console_errors")]
    self_only = bool(used) and bool(real) and all(
        a in ("assert_attribute", "assert_visible") and json.dumps(s.get("locator"), sort_keys=True) in used for s, a in real)
    if (not acts or self_only) and set(checks) <= presence and _BEHAVIOUR_CLAIM.search(claim):
        # "Input field is visible and functional" that only looks at the field (release bar: TodoMVC).
        spec["title"] = f"{title.rstrip('. ')}: shown (behaviour not checked)"[:200]
        rep.issues.append("Retitled: the steps only check that things are shown; nothing is used, so behaviour is not checked")
        return
    if set(checks) <= {"assert_http_ok", "assert_no_console_errors"} and not _SMOKE_CLAIM.search(claim):
        spec["title"] = f"{title.rstrip('. ')}: no errors (outcome not checked)"[:200]
        rep.issues.append("Retitled: the steps only check that nothing failed, not the outcome the title described")


def _fix_assertion_shape(s: dict, i: int, rep: ValidationReport) -> None:
    """Repair assertions the engine cannot evaluate as written (audit item 8)."""
    action, value, loc = s.get("action"), s.get("value"), s.get("locator") or {}
    # Checking visible text via assert_attribute("text=...").
    if action == "assert_attribute" and re.match(r"^\s*(text|innertext|textcontent|label)\s*=", str(value or ""), re.I):
        s["action"] = "assert_text"
        s["value"] = str(value).split("=", 1)[1].strip()
        rep.issues.append(f"Step {i}: auto-corrected assert_attribute(text=…) to assert_text")
        return
    # The document title is not an element attribute (TC-0138).
    if action in ("assert_attribute", "assert_text", "assert_visible") and (
            loc.get("strategy") == "title" and re.match(r"^\s*title\s*=", str(value or ""), re.I)
            or (loc.get("strategy") == "css" and str(loc.get("value", "")).strip().lower() in ("title", "head > title"))):
        expected = str(value or loc.get("value") or "").split("=", 1)[-1].strip() if action != "assert_visible" else ""
        s.update(action="assert_title", value=expected or loc.get("value", ""), locator=None, fallback_locators=[])
        rep.issues.append(f"Step {i}: auto-corrected a page-title check to assert_title")
        return
    if action == "assert_attribute":
        name = str(value or "").partition("=")[0].strip()
        if not name:
            rep.issues.append(f"Step {i}: assert_attribute has no attribute name")
            rep.blocking = True
        elif "=" not in str(value) and re.match(r"^meta\[name=['\"]?" + re.escape(name), str(loc.get("value", "")), re.I):
            # assert_attribute("description") on meta[name=description] meant: the tag has content (TC-0119).
            s["value"] = "content"
            rep.issues.append(f"Step {i}: auto-corrected to check that the meta tag has content")
    if action in ("assert_text", "assert_not_text", "assert_title") and str(value or "").strip() in ("", "//"):
        rep.issues.append(f"Step {i}: {action} has an empty expected value, so it would match anything")
        rep.blocking = True


def _left_empty(previous: list[dict], element_key: str) -> bool:
    """True when the earlier steps leave this field empty (never filled, cleared, or filled with nothing)."""
    for st in reversed(previous):
        if (st.get("locator") or {}).get("element_ref") != element_key:
            continue
        if st.get("action") == "clear":
            return True
        if st.get("action") in ("fill", "type"):
            return not str(st.get("value") or "").strip()
    return True


_FORM_CONTROLS = ("input", "textarea", "dropdown", "combobox", "textbox", "searchbox", "spinbutton", "listbox", "checkbox",
                  "radio", "switch")


def _fix_property_assertion(s: dict, i: int, el: dict | None, rep: ValidationReport) -> None:
    """A form control's current value/checked state is a property, not an HTML attribute: assert_attribute
    'value=price-ascending' on a <select> fails on every site, whatever the sort does (TC-0047, TC-0049)."""
    if s.get("action") != "assert_attribute":
        return
    name, _, expected = str(s.get("value") or "").partition("=")
    name = name.strip().lower()
    loc = s.get("locator") or {}
    is_control = (el is not None and el.get("element_type") in _FORM_CONTROLS) or \
        (loc.get("strategy") == "role" and loc.get("role") in _FORM_CONTROLS) or loc.get("strategy") in ("label", "placeholder")
    if not is_control:
        return
    if name == "value":
        s.update(action="assert_value", value=expected.strip())
        rep.issues.append(f"Step {i}: auto-corrected assert_attribute(value=…) to assert_value (the current value is a property)")
    elif name in ("checked", "selected"):
        s.update(action="assert_checked", value=None)
        rep.issues.append(f"Step {i}: auto-corrected assert_attribute({name}) to assert_checked")


def _check_locator(s: dict, i: int, loc: dict, current: dict | None, idx: MapIndex, rep: ValidationReport,
                   inferred: list[str]) -> dict | None:
    """Bind the step to an observed element and verify it is usable (audit item 9). Returns the element or None."""
    action = s.get("action")
    acts = action in ELEMENT_ACTIONS
    ref = loc.get("element_ref")
    # What the locator matches wins over the element reference: references are only meaningful within the
    # discovery run that produced them, and tests are re-validated against newer maps.
    matches = idx.by_locator.get(_loc_key(loc), [])
    on_page = next((c for c in matches if current is not None and c["_page"] == current.get("page_key")), None)
    if on_page is not None:
        loc["element_ref"] = ref = on_page["element_key"]
    elif matches and ref not in {c["element_key"] for c in matches}:
        # The reference points elsewhere (or nowhere): bind to what the locator matches. A reference the locator does
        # match is kept, so an unknown current page never rebinds 'Email' to another form's field.
        loc["element_ref"] = ref = matches[0]["element_key"]
    el = idx.by_key.get(ref) if ref else None
    if el is not None and not matches and loc.get("strategy") in ("role", "text", "label", "placeholder") \
            and str(loc.get("value", "")).strip():
        el_name = " ".join(str(el.get(k) or "") for k in ("accessible_name", "text", "label", "placeholder"))
        if not (_words(str(loc.get("value"))) & _words(el_name)):
            # The reference comes from another discovery run: its key now names an unrelated control ('Pause slideshow'
            # pointing at 'Home'). Treat the target as not observed instead of rebinding the step to the wrong control.
            el, ref = None, None
            loc["element_ref"] = None
        # Secret redaction hid text from the AI; rebuild the locator from the observed element.
        if el is not None and el.get("locators"):
            s["locator"] = loc = _best_locator(el)
            rep.issues.append(f"Step {i}: locator rebuilt from the application map (text was redacted for the AI)")
        else:
            rep.issues.append(f"Step {i}: locator refers to redacted text and cannot be resolved")
            rep.blocking = True
    if ref and el is None:
        s["inferred"] = True
        loc["element_ref"] = None
        inferred.append(f"Step {i}: element {ref} does not exist in the Application Map")
    if el is None:
        if not s.get("inferred"):
            s["inferred"] = True
            inferred.append(f"Step {i}: locator {loc.get('strategy')}={str(loc.get('value'))[:60]!r} not observed in the Application Map")
        if acts:
            rep.review(f"Step {i} acts on an element discovery never observed ({loc.get('strategy')}="
                       f"{str(loc.get('value'))[:50]!r})")
        return None

    # The element must be on the page the step runs on; a footer field has a different key on every page.
    if current is not None and current.get("_exact", True) and el["_page"] and current.get("page_key") \
            and el["_page"] != current.get("page_key"):
        twin = _equivalent_on_page(el, current, idx)
        if twin is not None:
            el = twin
        elif acts:
            rep.review(f"Step {i}: '{el.get('accessible_name') or el['element_key']}' was observed on {el['_route']}, "
                       f"not on {current.get('route')} where this step runs")

    # The element reference is the ground truth: an invented locator next to it is replaced (audit item 9).
    observed = {_loc_key(l) for l in el.get("locators", [])}
    invalid = (loc.get("strategy") == "role" and not str(loc.get("value", "")).strip()) or \
              (loc.get("strategy") == "css" and ("," in str(loc.get("value", "")) or GENERIC_CSS.match(str(loc.get("value", "")))))
    replaced_by_ai: list[dict] = []
    if _loc_key(loc) not in observed or invalid:
        best = _best_locator(el)
        if best is not None:
            if not invalid:
                replaced_by_ai = [dict(loc, element_ref=None)]
            s["locator"] = loc = best
            rep.issues.append(f"Step {i}: locator replaced by the one observed for {el['element_key']}")
    else:
        loc["element_ref"] = el["element_key"]
    # Fallbacks come from the observed element only (AI-written fallbacks pointed at unrelated controls, TC-0191).
    s["fallback_locators"] = []

    if acts and not el.get("visible", True) and not el.get("revealed_by") and el.get("element_type") not in ("checkbox", "radio"):
        rep.review(f"Step {i}: '{el.get('accessible_name') or el['element_key']}' is not visible to users "
                   f"(e.g. screen-reader-only), so it cannot be clicked or typed into")
    if acts and el.get("disabled"):
        rep.review(f"Step {i}: '{el.get('accessible_name') or el['element_key']}' was disabled when observed")
    kind = _ACTION_TARGETS.get(action)
    if kind and not kind(el):
        rep.review(f"Step {i}: {action} cannot apply to '{el.get('accessible_name') or el['element_key']}' "
                   f"({el.get('element_type')}{'/' + el['input_type'] if el.get('input_type') else ''})")

    if str(s.get("action")).startswith("assert_") and loc.get("strategy") in ("role", "text") \
            and re.search(r"\d", str(loc.get("value", ""))):
        # Labels containing numbers (cart counters, totals) change during the test: use a structural locator first.
        css = next((l for l in el.get("locators", []) if l["strategy"] in ("testid", "css")), None)
        if css and css.get("value") != loc.get("value"):
            s["fallback_locators"] = [dict(loc)] + list(s.get("fallback_locators") or [])
            s["locator"] = loc = {k: v for k, v in css.items() if k != "attr"} | {"element_ref": el["element_key"]}
    # Fallbacks from the observed element reduce locator fragility; a replaced AI locator is tried last.
    fb = [dict(l, element_ref=el["element_key"]) for l in el.get("locators", []) if _loc_key(l) != _loc_key(loc)][:3]
    for l in fb:
        l.pop("attr", None)
    s["fallback_locators"] = (list(s.get("fallback_locators") or []) + fb + replaced_by_ai)[:5]
    return el


def _check_description_matches(s: dict, i: int, el: dict, rep: ValidationReport) -> None:
    """'Click Add to Cart' bound to the AVAILABILITY filter (TC-0134) does not test what it says."""
    desc = s.get("description") or ""
    if s.get("action") in ("fill", "clear", "type"):
        # Fill descriptions quote the typed value; only a named field ("into 'Email'", "'Email' field") is a target.
        phrases = re.findall(r"\b(?:in|into)\s+(?:the\s+)?['\"“‘]([^'\"”’]{3,60})['\"”’]", desc) + \
            re.findall(r"['\"“‘]([^'\"”’]{3,60})['\"”’]\s+(?:field|box|input)\b", desc)
    else:
        quoted = re.findall(r"['\"“‘]([^'\"”’]{3,60})['\"”’]", desc)
        m = _CLICK_TARGET.search(desc)
        phrases = quoted or ([m.group(1)] if m else [])
    name = " ".join([el.get("accessible_name") or "", el.get("text") or "", el.get("label") or "", el.get("placeholder") or ""])
    if s.get("action") == "select_option":
        # "Select 'Date, new to old'" names the option being chosen, not the dropdown.
        name += " " + " ".join(f"{o.get('label', '')} {o.get('value', '')}" for o in el.get("options") or [])
    target_words = _words(name)
    for ph in phrases:
        want = _words(ph)
        if want and target_words and not (want & target_words):
            rep.review(f"Step {i} says '{ph.strip()}' but its locator targets "
                       f"'{(el.get('accessible_name') or el['element_key'])[:60]}'")
            return


def _check_expectation(s: dict, i: int, current: dict | None, idx: MapIndex, rep: ValidationReport,
                       inferred: list[str]) -> None:
    """Hidden content expected as visible is a contradiction; text never observed is a soft expectation."""
    action, value, loc = s.get("action"), s.get("value"), s.get("locator") or {}
    texts: list[str] = []
    if action in TEXT_EXPECTATIONS and value and "{{" not in str(value):
        v = str(value)
        if not (v.startswith("/") and v.endswith("/") and len(v) > 2):
            texts.append(v)
    if action in ("assert_visible", "assert_text") and loc.get("strategy") in ("text", "role", "label") and loc.get("value"):
        texts.append(str(loc["value"]))
    for t in texts:
        if idx.hidden_on(t, current):
            rep.review(f"Step {i} expects '{t[:60]}' to be shown, but discovery observed it only as hidden content "
                       "(e.g. a closed popup or age gate)", hypothesis=True)
            return
    unobserved = [t for t in texts if not idx.observed(t)]
    if unobserved and action in TEXT_EXPECTATIONS + ("assert_visible",):
        s["soft"] = True
        inferred.append(f"Step {i}: expected text {unobserved[0][:60]!r} was never observed on the site; "
                        "checked as a soft expectation (a mismatch means unverified, not a defect)")
        return
    el = idx.by_key.get(loc.get("element_ref") or "")
    if action == "assert_text" and value and el is not None and "{{" not in str(value) \
            and not str(value).startswith("/") and not idx.observed_in_element(str(value), el):
        # Seen somewhere on the site is not seen in this element: '1' appears on many pages, never in the cart link.
        s["soft"] = True
        inferred.append(f"Step {i}: expected text {str(value)[:60]!r} was never observed in "
                        f"'{(el.get('accessible_name') or el['element_key'])[:40]}'; checked as a soft expectation "
                        "(a mismatch means unverified, not a defect)")
        return
    if action == "assert_url" and value and "{{" not in str(value) and not s.get("soft") and \
            not (str(value).startswith("/") and str(value).endswith("/") and len(str(value)) > 2) and \
            not idx.url_observed(str(value)):
        s["soft"] = True
        inferred.append(f"Step {i}: expected URL {str(value)[:80]!r} was never observed during discovery (e.g. a guessed "
                        "query-string format); checked as a soft expectation (a mismatch means unverified, not a defect)")


def _check_auth(spec: dict, steps: list[dict], claim: str, pages_visited: list[dict], visited: list[str], idx: MapIndex,
                has_credentials: bool, rep: ValidationReport) -> None:
    descriptions = " ".join(str(s.get("description") or "") for s in steps)
    logs_in = any(CREDENTIAL_PLACEHOLDER.search(str(s.get("value") or "")) for s in steps)
    claims_auth = bool(AUTH_CLAIM.search(claim + " " + descriptions))
    needs_auth_page = any(p.get("requires_auth") for p in pages_visited) or any(idx.is_protected(v) for v in visited)
    if claims_auth and not has_credentials and not logs_in:
        rep.review("Claims to act as a signed-in user, but no test credentials are configured and it never logs in")
    if spec.get("requires_auth") and not (claims_auth or logs_in or needs_auth_page) and pages_visited:
        spec["requires_auth"] = False
        rep.issues.append("requires_auth cleared: every page it visits was observed without signing in")
    elif claims_auth and has_credentials and not spec.get("requires_auth"):
        spec["requires_auth"] = True


def _check_title_matches_steps(spec: dict, visited: list[str], idx: MapIndex, rep: ValidationReport) -> None:
    """'Navigation between home and product catalog' that never opens the catalog (TC-0030).

    Only titles that describe moving between pages are checked: 'add to cart updates the cart counter' is about the
    cart feature and rightly never opens /cart."""
    title = _norm_text(_claim_text(spec.get("title") or ""))  # quoted UI names ('Dynamic Catalog') are not pages
    if not NAVIGATION_TITLE.search(title):
        return

    def is_concept(v: str, concept: str, paths: str) -> bool:
        page = idx.pages_by_path.get(_path(v)) or {}
        return bool(re.search(paths, v)) or concept in v.lower() or concept in (page.get("page_kinds") or [])

    for concept, (words, paths) in PAGE_CONCEPTS.items():
        if re.search(words, title) and not any(is_concept(v, concept, paths) for v in visited):
            rep.review(f"Title mentions the {concept} page, but the test never opens it")
            return
    seen: set[str] = set()
    for name, path in idx.page_names:
        if path in seen or len(name) < 4 or name in ("home", "page") or not re.search(rf"\b{re.escape(name)}\b", title):
            continue
        seen.add(path)
        if path not in visited and path != "/":
            rep.review(f"Title mentions '{name}' ({path}), but the test never opens that page")
            return


def scenario_key(spec: dict, steps: list[dict], idx: MapIndex) -> str:
    """What the test does, independent of the page it does it on when it only uses a global form.

    The footer newsletter tested on /, /cart and /pages/about-us is one scenario (audit item 10); the same
    contact-form case with a different invalid value is a different scenario."""
    def target(loc: dict | None) -> str:
        if not loc:
            return ""
        el = idx.by_key.get(loc.get("element_ref") or "")
        if el is None:
            return _loc_key(loc)
        g = idx.global_of_form.get(el.get("form_key") or "")
        name = _norm_text(el.get("accessible_name") or el.get("label") or el.get("placeholder"))
        return f"{g}:{el.get('input_type') or el.get('element_type')}:{name}" if g else f"{el.get('element_type')}:{name}"

    acting = [s for s in steps if s.get("action") in ELEMENT_ACTIONS and s.get("locator")]
    only_global = bool(acting) and all(target(s.get("locator")).startswith("G-") for s in acting)
    parts: list[Any] = [spec.get("category", "")]
    for s in steps:
        a = s.get("action")
        if a == "goto":
            route = re.sub(r"/[^/]*\d[^/]*(?=/|$)", "/{id}", _path(str(s.get("value") or "")))
            parts.append(["goto", "" if only_global else route])
        elif a in ("assert_http_ok", "assert_no_console_errors", "wait", "screenshot", "scroll_into_view"):
            continue  # generic guards and waits do not make a scenario different
        elif a in RULE_ACTIONS and s.get("locator"):
            # A rule check on one particular control: six "Add to cart" buttons are six checks (proof: saucedemo).
            loc = s["locator"]
            parts.append([a, _loc_key(loc) + "|" + str(loc.get("element_ref") or ""), _norm_value(s.get("value"))])
        else:
            parts.append([a, target(s.get("locator")), _norm_value(s.get("value"))])
    return hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()[:24]


def dedupe(items: list[tuple[str, ValidationReport]], existing: dict[str, str] | None = None,
           existing_titles: dict[str, str] | None = None, existing_scenarios: dict[str, str] | None = None) -> dict[str, str]:
    """items: [(temp_id, report)] in preference order. Returns {temp_id: duplicate_of_id}.

    Duplicates: identical steps, the same normalized title, or the same scenario (see scenario_key)."""
    seen_hash: dict[str, str] = dict(existing or {})
    seen_title: dict[str, str] = dict(existing_titles or {})
    seen_scenario: dict[str, str] = dict(existing_scenarios or {})
    dups: dict[str, str] = {}
    for tid, rep in items:
        if rep.dedupe_hash in seen_hash:
            dups[tid] = seen_hash[rep.dedupe_hash]
        elif rep.title_key and rep.title_key in seen_title:
            dups[tid] = seen_title[rep.title_key]
        elif rep.scenario_key and rep.scenario_key in seen_scenario:
            dups[tid] = seen_scenario[rep.scenario_key]
        else:
            seen_hash[rep.dedupe_hash] = tid
            if rep.title_key:
                seen_title[rep.title_key] = tid
            if rep.scenario_key:
                seen_scenario[rep.scenario_key] = tid
    return dups


def cap_per_condition(items: list[tuple[str, str, ValidationReport]], limit: int,
                      existing_counts: dict[str, int] | None = None) -> set[str]:
    """items: [(temp_id, test_condition, report)] in preference order. Returns the ids beyond `limit` per condition
    (49 email-format tests for one footer field say nothing more than a handful). Existing tests count too."""
    counts: dict[str, int] = {k.strip().lower(): v for k, v in (existing_counts or {}).items()}
    over: set[str] = set()
    for tid, condition, _ in items:
        key = (condition or "").strip().lower()
        counts[key] = counts.get(key, 0) + 1
        if limit > 0 and counts[key] > limit:
            over.add(tid)
    return over


PRIORITY_ORDER = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
