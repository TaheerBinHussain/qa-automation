"""Rule-based test generator.

Produces structured tests directly from the Application Map following the coverage
strategy of spec §7. Used as a deterministic coverage baseline alongside the LLM and
as the fallback when no LLM is configured or the provider is unavailable.
Every test it produces references only observed elements (no inference) unless marked.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

from app.services.discovery.crawlcontrol import is_error_page

HEURISTIC_VERSION = "hg-1.2"
FORM_LABELS = {"newsletter": "newsletter signup form", "contact": "contact form", "search": "search", "login": "login",
               "registration": "registration", "add_to_cart": "add-to-cart form", "filter": "filter controls"}


def _primary_and_fallbacks(el: dict) -> tuple[dict, list[dict]]:
    locs = [dict(l) for l in el.get("locators", [])]
    for l in locs:
        l["element_ref"] = el["element_key"]
        l.pop("attr", None)
    semantic = [l for l in locs if l["strategy"] not in ("css", "xpath")]
    structural = [l for l in locs if l["strategy"] in ("css", "xpath")]
    # Shared visible names (e.g. the same phone number on a tel: and a WhatsApp link) need a unique locator first.
    ordered = (structural + semantic) if el.get("ambiguous_name") else (semantic + structural)
    if not ordered:
        ordered = [{"strategy": "css", "value": el.get("css") or "body", "element_ref": el["element_key"]}]
    return ordered[0], ordered[1:4]


# A harmless marker, in a form that runs in every HTML context it might be reflected into: inside text inserted as
# HTML (innerHTML never runs <script> tags, but does fire onerror), in a closed attribute, and as a plain script.
XSS_PROBE = "\"'><img src=x onerror=window.__qa_xss=1><script>window.__qa_xss=1</script>"


def _step(action: str, description: str, el: dict | None = None, value: str | None = None, locator: dict | None = None,
          **extra) -> dict:
    s: dict[str, Any] = {"action": action, "description": description}
    if el is not None:
        s["locator"], s["fallback_locators"] = _primary_and_fallbacks(el)
    elif locator is not None:
        s["locator"] = dict(locator)
    if value is not None:
        s["value"] = value
    s.update(extra)
    return s


def route_template(route: str) -> str:
    path = route.split("?")[0]
    return re.sub(r"/(\d+|[0-9a-f]{8}-[0-9a-f-]{27,}|[0-9a-f]{24})(?=/|$)", "/{id}", path)


def _exact_route_regex(route: str) -> str:
    """assert_url value (regex form) matching exactly this path, e.g. '/' must not match '/products'."""
    path = re.escape(route.split("?")[0].rstrip("/"))
    return f"/^https?://[^/]+{path}/?([?#].*)?$/"


def _name(el: dict) -> str:
    """What a visitor would call the control; never an internal element key in a title or step description."""
    return el.get("label") or el.get("accessible_name") or el.get("placeholder") or el.get("field_name") or \
        el.get("test_id") or (el.get("css", "").startswith("#") and el["css"][1:]) or \
        {"select": "the dropdown", "input": "the input field", "button": "the button", "link": "the link",
         "checkbox": "the checkbox", "textarea": "the text area"}.get(el.get("element_type", ""), "the control")


def _valid_value(el: dict, *, login: bool = False, search_term: str = "test") -> str:
    t = (el.get("input_type") or "").lower()
    name = (el.get("field_name", "") + " " + _name(el)).lower()
    v = el.get("validation", {})
    minl = int(v.get("minlength") or 0)
    maxl = int(v.get("maxlength") or 0) or 1000
    if login:
        if t == "password":
            return "{{credential.password}}"
        return "{{credential.username}}"
    if t == "email" or "email" in name:
        return "{{unique.email}}"
    if t == "password":
        return "QaTest!2345Aa"[: max(maxl, 8)] if minl <= 13 else "Qa!" + "a" * minl
    if t == "search" or re.search(r"\b(q|query|search)\b", name):
        return search_term
    if t in ("tel",) or "phone" in name:
        return "5551234567"
    if t == "number":
        mn = v.get("min")
        return str(mn) if mn not in (None, "") else "1"
    if t == "url":
        return "https://example.com"
    if t == "date":
        return "2030-01-15"
    if "card" in name:
        return "4111111111111111"
    if "zip" in name or "postal" in name:
        return "10001"
    if "name" in name:
        val = "QA Tester"
    elif el.get("tag") == "textarea":
        val = "Automated QA test message."
    else:
        val = "QA test value"
    if len(val) < minl:
        val = val + "x" * (minl - len(val))
    return val[:maxl]



def _short_title(p: dict) -> str:
    """The page title without the site name after a separator ("Contact | Shop" -> "Contact")."""
    return re.split(r"\s[|\-–—]\s", p.get("title") or "")[0].strip()

class _Builder:
    def __init__(self, app_map: dict, has_credentials: bool, coverage: dict | None = None) -> None:
        self.map = app_map
        self.coverage = coverage or {}
        self.pages = app_map.get("pages", [])
        # Many sites give every page the same <title>; a test named after it alone would be a "duplicate" of its sibling.
        self._title_uses: dict[str, int] = {}
        for p in self.pages:
            t = _short_title(p)
            self._title_uses[t] = self._title_uses.get(t, 0) + 1
        self.has_credentials = has_credentials
        self.tests: list[dict] = []
        self.login_page = next((p for p in self.pages if "login" in p["page_kinds"]), None)
        self.protected = [p for p in self.pages if p.get("requires_auth")]
        # One representative page per route template (/products/1, /products/2 -> /products/{id}).
        seen_tpl: set[str] = set()
        self.representative: list[dict] = []
        for p in self.pages:
            if p.get("soft_404") or is_error_page(p):
                continue  # a not-found or error page (a broken link, a wrong login address): not a page to audit
            tpl = route_template(p["route"])
            if tpl not in seen_tpl:
                seen_tpl.add(tpl)
                self.representative.append(p)

    def _soft404_value(self) -> str | None:
        s404 = self.map.get("soft_404") or {}
        if not (s404.get("soft") and s404.get("title")):
            return None
        # A site that answers unknown addresses with a real page (its home page) has no telltale not-found page: every
        # link to that page would "look like" a dead one (Pilot 3: automationexercise's home page as a broken link).
        real = [p for p in self.pages if not p.get("soft_404") and not is_error_page(p)]
        if any(p["route"] == s404.get("redirected_to") for p in real) or \
                any((p.get("title") or "").strip().lower() == s404["title"].strip().lower() for p in real):
            return None
        return f"soft404:{s404['title']}"

    def add(self, **t: Any) -> None:
        t.setdefault("preconditions", [])
        t.setdefault("test_data", {})
        t.setdefault("tags", [])
        t.setdefault("inferred_items", [])
        t.setdefault("requires_auth", False)
        t.setdefault("is_destructive", False)
        src = t.setdefault("source", {"type": "discovered"})
        src.setdefault("type", "discovered")
        self.tests.append(t)

    def elements(self, page: dict, **filters) -> list[dict]:
        out = []
        for e in page.get("elements", []):
            if all(e.get(k) == v for k, v in filters.items()):
                out.append(e)
        return out

    def form_fields(self, page: dict, form: dict) -> list[dict]:
        keys = set(form.get("fields", []))
        return [e for e in page["elements"] if e["element_key"] in keys and e.get("visible", True) and not e.get("disabled")]

    def _page_name(self, p: dict) -> str:
        """The page's title, with its address when other pages share that title."""
        t = _short_title(p)
        if not t:
            return p["route"]
        return f"{t} ({p['route']})" if self._title_uses.get(t, 0) > 1 else t

    def submit_el(self, page: dict, form: dict) -> dict | None:
        k = form.get("submit_element_key")
        return next((e for e in page["elements"] if e["element_key"] == k), None)

    # ---------------------------------------------------------------------------------
    def smoke(self) -> None:
        for p in self.representative:
            if is_error_page(p):
                continue  # an error page reached through a broken link; reported by the links audit
            title = _short_title(p)
            steps = [_step("goto", f"Open {p['route']}", value=p["route"]), _step("assert_http_ok", "Page loads without HTTP errors")]
            if title:
                steps.append(_step("assert_title", f"Title contains '{title}'", value=title))
            steps.append(_step("assert_no_console_errors", "No JavaScript errors in the console"))
            important = {"home", "login", "checkout", "dashboard"} & set(p["page_kinds"])
            self.add(title=f"Page '{self._page_name(p)}' loads without errors", category="navigation",
                     priority="P1" if important else "P2", steps=steps,
                     expected_result="Page responds without HTTP errors, shows the expected title and logs no console errors.",
                     target_url=p["route"], risk="Users cannot reach or use this page.", requires_auth=p.get("requires_auth", False),
                     source={"type": "discovered", "page_refs": [p["page_key"]]}, confidence=0.9, tags=["smoke"])

    def navigation(self) -> None:
        home = next((p for p in self.pages if "home" in p["page_kinds"]), self.pages[0] if self.pages else None)
        if not home:
            return
        by_route = {p["route"]: p for p in self.pages}
        seen = set()
        links = [e for e in home["elements"] if e["element_type"] == "link" and e.get("href") and not e.get("is_logout")]
        for el in links:
            route = re.sub(r"^https?://[^/]+", "", el["href"]) or "/"
            dest = by_route.get(route)
            if not dest or route == home["route"] or route in seen or dest.get("requires_auth"):
                continue
            seen.add(route)
            self.add(title=f"Navigate from '{home['route']}' to '{route}' via '{_name(el)}'", category="navigation", priority="P2",
                     steps=[_step("goto", "Open start page", value=home["route"]),
                            _step("click", f"Click '{_name(el)}'", el),
                            # The target comes from the link's href; a script may legitimately handle the click instead
                            # (Zahrun's 'Search' link opens a drawer), so a different URL needs review, not a defect.
                            _step("assert_url", f"URL contains {route}", value=route, soft=True),
                            _step("assert_http_ok", "Destination loads without HTTP errors")],
                     expected_result=f"The user lands on {route} without errors.", target_url=home["route"],
                     risk="Broken navigation prevents users from reaching key content.",
                     source={"type": "discovered", "page_refs": [home["page_key"], dest["page_key"]], "element_refs": [el["element_key"]]},
                     confidence=0.85)
            if len(seen) == 1:
                self.add(title=f"Browser back/forward between '{home['route']}' and '{route}'", category="navigation", priority="P3",
                         steps=[_step("goto", "Open start page", value=home["route"]),
                                _step("click", f"Click '{_name(el)}'", el),
                                _step("assert_url", "Arrived at destination", value=route),
                                _step("go_back", "Press browser Back"),
                                _step("assert_url", "Returned to start page", value=_exact_route_regex(home["route"])),
                                _step("go_forward", "Press browser Forward"),
                                _step("assert_url", "Destination shown again", value=route)],
                         expected_result="Back and forward browser navigation restore the correct pages.", target_url=home["route"],
                         risk="History handling issues confuse users and may lose state.",
                         source={"type": "discovered", "page_refs": [home["page_key"], dest["page_key"]], "element_refs": [el["element_key"]]},
                         confidence=0.8)
            if len(seen) >= 6:
                break

    def forms(self) -> None:
        global_first = {g["global_key"]: g["first_page"] for g in self.map.get("global_forms", [])}
        for p in self.representative:
            for form in p.get("forms", []):
                # A form repeated on every page (footer newsletter, header search) is one feature: test it once,
                # on the first page it was seen on.
                if form.get("global_key") and global_first.get(form["global_key"]) not in (None, p["page_key"]):
                    continue
                fields = self.form_fields(p, form)
                submit = self.submit_el(p, form)
                if not fields or form.get("purpose") in ("filter", "add_to_cart"):
                    continue
                purpose = form.get("purpose") or ""
                is_login = purpose == "login" or (not purpose and form.get("has_password") and form.get("password_fields", 0) == 1
                                                  and "login" in p["page_kinds"])
                destructive = bool(form.get("is_destructive"))
                # The label comes from the form itself: a footer newsletter on /cart is not a 'cart form' (TC-0095).
                label = "login" if is_login else FORM_LABELS.get(purpose) or f"form {form['form_key']}"
                src = {"type": "discovered", "page_refs": [p["page_key"]],
                       "element_refs": [f["element_key"] for f in fields] + ([submit["element_key"]] if submit else [])}
                auth = p.get("requires_auth", False)
                required = [f for f in fields if f.get("validation", {}).get("required")]
                search_term = self._search_term()
                if is_login:
                    self._login_tests(p, fields, submit, src)
                    continue
                if (purpose == "search" or (not purpose and "search" in p["page_kinds"])) and len(fields) <= 2 \
                        and not form.get("has_password"):
                    self._search_tests(p, fields, submit, src, search_term)
                    continue
                # Happy path
                if submit:
                    steps = [_step("goto", f"Open {p['route']}", value=p["route"])]
                    for f in fields:
                        steps += self._fill_valid(f)
                    steps += [_step("click", f"Submit the {label}", submit), _step("assert_http_ok", "No HTTP/server errors after submit"),
                              _step("assert_no_console_errors", "No JavaScript errors after submit")]
                    self.add(title=f"Submit {label} on {p['route']} with valid data", category="functional",
                             priority="P0" if label == "registration" else ("P1" if not destructive else "P1"),
                             steps=steps, requires_auth=auth, is_destructive=destructive, source=src,
                             expected_result="Submission is accepted without server or script errors (exact success message not observed during discovery).",
                             target_url=p["route"], risk=f"Users cannot complete the {label}.", confidence=0.6,
                             inferred_items=["Exact success confirmation text was not observable without submitting the form"],
                             test_data={"note": "unique values per execution prevent collisions between parallel runs"})
                    # Duplicate / repeated submission
                    if not destructive:
                        self.add(title=f"Repeated submission of {label} on {p['route']} is handled", category="negative", priority="P2",
                                 steps=steps[:-2] + [_step("goto", "Re-open the form", value=p["route"])] + [
                                     s for f in fields for s in self._fill_valid(f)] + [
                                     _step("click", "Submit again with the same data", submit),
                                     _step("assert_http_ok", "Server does not error on duplicate submission")],
                                 requires_auth=auth, source=src, target_url=p["route"], tags=["duplicate"],
                                 expected_result="A duplicate submission is either accepted idempotently or rejected with a clear message; no server error.",
                                 risk="Duplicate records or server errors on double-submit.", confidence=0.5,
                                 inferred_items=["Expected handling of duplicates is not specified; asserting absence of server errors only"])
                rejected = ((form.get("filled_submit") or {}).get("error") or "").split(" | ")[0][:120]
                if submit and rejected and re.search(r"required|missing|must not be empty|cannot be (empty|blank)", rejected, re.I):
                    # Discovery filled in every field and the site still called one of them empty.
                    fills = [x for f in fields for x in self._fill_valid(f)]
                    self.add(title=f"A completely filled-in {label} on {p['route']} is not rejected as incomplete",
                             category="functional", priority="P1",
                             steps=[_step("goto", f"Open {p['route']}", value=p["route"])] + fills +
                                   [_step("click", "Submit the completed form", submit),
                                    _step("assert_not_text", f"No '{rejected}' message after filling every field",
                                          value=rejected)],
                             requires_auth=auth, source=src, target_url=p["route"], confidence=0.8,
                             expected_result=f"With every field filled in, the page does not say '{rejected}'.",
                             risk="Visitors who filled in everything cannot continue (a field loses or overwrites its value).")
                # Required fields empty
                if required and submit:
                    first = required[0]
                    self.add(title=f"Required field validation on {p['route']} ({label})", category="validation", priority="P1",
                             steps=[_step("goto", f"Open {p['route']}", value=p["route"])] +
                                   [_step("clear", f"Clear '{_name(f)}'", f) for f in required
                                    if f["element_type"] in ("input", "textarea") and f.get("input_type") not in ("checkbox", "radio", "file")] +
                                   [_step("click", "Submit with required fields empty", submit),
                                    _step("assert_validation_message", f"'{_name(first)}' reports it is required", first)],
                             requires_auth=auth, source=src, target_url=p["route"],
                             expected_result=f"The form is not submitted and '{_name(first)}' shows a required-field message.",
                             risk="Incomplete data can be submitted.", confidence=0.85)
                elif submit and (form.get("empty_submit") or {}).get("error") and not form["empty_submit"].get("navigated"):
                    # Discovery submitted the form empty and the page answered with a message (script validation).
                    msg = form["empty_submit"]["error"].split(" | ")[0][:120]
                    texts = [f for f in fields if f["element_type"] in ("input", "textarea")
                             and f.get("input_type") not in ("checkbox", "radio", "file", "hidden", "number")]
                    self.add(title=f"Empty submission of {label} on {p['route']} shows '{msg}'", category="validation",
                             priority="P1", steps=[_step("goto", f"Open {p['route']}", value=p["route"]),
                                                   _step("click", "Submit with all fields empty", submit),
                                                   _step("assert_text", f"The page says '{msg}'", value=msg)],
                             requires_auth=auth, source=src, target_url=p["route"], confidence=0.85,
                             expected_result=f"The form is not submitted and the page says '{msg}' (observed during discovery).",
                             risk="Incomplete data accepted.")
                    if texts:
                        blank = _step("assert_text", f"The page says '{msg}', as for an empty form", value=msg)
                        blank["soft"] = True  # inferred: spaces were never tried during discovery
                        self.add(title=f"Spaces-only values in {label} on {p['route']} are rejected like empty ones",
                                 category="validation", priority="P2",
                                 steps=[_step("goto", f"Open {p['route']}", value=p["route"])] +
                                       [_step("fill", f"Type only spaces in '{_name(f)}'", f, value="   ") for f in texts] +
                                       [_step("click", "Submit", submit), blank],
                                 requires_auth=auth, source=src, target_url=p["route"], confidence=0.6,
                                 inferred_items=["A value of only spaces is treated like an empty one (common rule; not observed)"],
                                 expected_result=f"Values made of spaces are rejected with '{msg}', like an empty form.",
                                 risk="Records with blank names or addresses are accepted.")
                elif submit and form.get("novalidate"):
                    self.add(title=f"Empty submission of {label} on {p['route']} shows an error", category="validation", priority="P1",
                             steps=[_step("goto", f"Open {p['route']}", value=p["route"])] +
                                   [_step("clear", f"Clear '{_name(f)}'", f) for f in fields
                                    if f["element_type"] in ("input", "textarea") and f.get("input_type") not in ("checkbox", "radio", "file")] +
                                   [_step("click", "Submit with all fields empty", submit),
                                    _step("assert_validation_message", "An error message is displayed", fields[0])],
                             requires_auth=auth, source=src, target_url=p["route"],
                             expected_result="An error message is shown and nothing is submitted.", risk="Incomplete data accepted.",
                             confidence=0.7)
                for f in fields:
                    self._field_tests(p, form, f, fields, submit, src, auth, label)

    def standalone_controls(self) -> None:
        """Inputs outside any <form> (e.g. quantity pickers, filters) still get field-level tests."""
        for p in self.representative:
            loose = [e for e in p.get("elements", []) if not e.get("form_key") and e.get("visible", True)
                     and e["element_type"] in ("input", "textarea", "dropdown", "checkbox")
                     and e.get("input_type") not in ("search", "hidden")]
            if not loose:
                continue
            pseudo = {"form_key": "", "fields": [e["element_key"] for e in loose]}
            src = {"type": "discovered", "page_refs": [p["page_key"]], "element_refs": pseudo["fields"]}
            for f in loose:
                self._field_tests(p, pseudo, f, loose, None, src, p.get("requires_auth", False), "page controls")

    def _fill_valid(self, f: dict, *, login: bool = False) -> list[dict]:
        t = f.get("input_type")
        if f["element_type"] == "checkbox":
            return [_step("check", f"Check '{_name(f)}'", f)] if f.get("validation", {}).get("required") else []
        if f["element_type"] == "radio":
            return [_step("check", f"Select '{_name(f)}'", f)]
        if f["element_type"] == "dropdown":
            opts = [o for o in f.get("options", []) if o.get("value")]
            return [_step("select_option", f"Choose '{opts[-1]['label']}' in '{_name(f)}'", f, opts[-1]["value"])] if opts else []
        if t == "file" or f["element_type"] == "file_upload":
            return [_step("upload_file", f"Attach a sample file to '{_name(f)}'", f, "sample.txt")]
        return [_step("fill", f"Enter a valid value in '{_name(f)}'", f, _valid_value(f, login=login, search_term=self._search_term()))]

    def _field_tests(self, p, form, f, fields, submit, src, auth, label) -> None:
        v = f.get("validation", {})
        t = f.get("input_type")
        name = _name(f)
        fsrc = {**src, "element_refs": [f["element_key"]]}
        if t == "email" and submit:
            self.add(title=f"Invalid email format rejected in '{name}' ({p['route']})", category="validation", priority="P1",
                     steps=[_step("goto", f"Open {p['route']}", value=p["route"]),
                            _step("fill", f"Enter an invalid email in '{name}'", f, "not-an-email"),
                            _step("click", "Submit", submit),
                            _step("assert_validation_message", f"'{name}' reports an invalid email", f)],
                     requires_auth=auth, source=fsrc, target_url=p["route"],
                     expected_result="The email is rejected with a validation message.", risk="Invalid contact data stored.",
                     confidence=0.85, test_data={"invalid_email": "not-an-email"})
        if v.get("maxlength") and f["element_type"] in ("input", "textarea") and t not in ("number", "date"):
            n = int(v["maxlength"])
            if 0 < n <= 5000:
                self.add(title=f"'{name}' enforces max length {n} ({p['route']})", category="boundary", priority="P2",
                         steps=[_step("goto", f"Open {p['route']}", value=p["route"]),
                                _step("fill", f"Enter {n + 1} characters in '{name}'", f, "{{repeat:a:%d}}" % (n + 1)),
                                _step("assert_value", f"Only {n} characters are kept", f, "{{repeat:a:%d}}" % n)],
                         requires_auth=auth, source=fsrc, target_url=p["route"],
                         expected_result=f"The field keeps at most {n} characters.", risk="Oversized input may break storage or layout.",
                         confidence=0.85, test_data={"length": n + 1})
                self.add(title=f"'{name}' accepts exactly {n} characters ({p['route']})", category="boundary", priority="P3",
                         steps=[_step("goto", f"Open {p['route']}", value=p["route"]),
                                _step("fill", f"Enter {n} characters in '{name}'", f, "{{repeat:a:%d}}" % n),
                                _step("assert_value", f"All {n} characters are kept", f, "{{repeat:a:%d}}" % n)],
                         requires_auth=auth, source=fsrc, target_url=p["route"],
                         expected_result=f"A value of exactly {n} characters is accepted.", risk="Valid boundary input rejected.",
                         confidence=0.85, test_data={"length": n})
        if v.get("minlength") and submit and t != "number":
            n = int(v["minlength"])
            if n > 1:
                self.add(title=f"'{name}' rejects values shorter than {n} characters ({p['route']})", category="boundary", priority="P2",
                         steps=[_step("goto", f"Open {p['route']}", value=p["route"])] +
                               [s for o in fields if o is not f for s in self._fill_valid(o)] +
                               [_step("fill", f"Enter {n - 1} characters in '{name}'", f, "{{repeat:a:%d}}" % (n - 1)),
                                _step("click", "Submit", submit),
                                _step("assert_validation_message", f"'{name}' reports it is too short", f)],
                         requires_auth=auth, source=fsrc, target_url=p["route"],
                         expected_result=f"Values shorter than {n} characters are rejected.", risk="Weak or invalid values accepted.",
                         confidence=0.75, test_data={"length": n - 1})
        if t == "number" and (v.get("max") or v.get("min")) and submit:
            for bound, delta, word in ((v.get("max"), 1, "above maximum"), (v.get("min"), -1, "below minimum")):
                if bound in (None, ""):
                    continue
                try:
                    val = str(int(float(bound)) + delta)
                except ValueError:
                    continue
                self.add(title=f"'{name}' rejects value {word} ({val}) on {p['route']}", category="boundary", priority="P2",
                         steps=[_step("goto", f"Open {p['route']}", value=p["route"]),
                                _step("fill", f"Enter {val} in '{name}'", f, val),
                                _step("click", "Submit", submit),
                                _step("assert_validation_message", "Out-of-range value is rejected", f)],
                         requires_auth=auth, source=fsrc, target_url=p["route"],
                         expected_result=f"The value {val} is rejected.", risk="Out-of-range numbers accepted.", confidence=0.75)
        if t == "number" and not v.get("min") and v.get("max"):
            # Observed: max present but no min -> lower bound unvalidated (common defect, e.g. quantity 0).
            self.add(title=f"'{name}' lower bound is enforced ({p['route']})", category="boundary", priority="P2",
                     steps=[_step("goto", f"Open {p['route']}", value=p["route"]),
                            _step("fill", f"Enter 0 in '{name}'", f, "0"),
                            _step("assert_validation_message", "Zero is rejected", f)],
                     requires_auth=auth, source={**fsrc, "type": "inferred"}, target_url=p["route"],
                     expected_result="A value of 0 is rejected because the field declares a maximum but no minimum.",
                     risk="Invalid quantities (0 or negative) may be accepted.", confidence=0.5,
                     inferred_items=["Assumes the valid range starts at 1 (only max is declared in markup)"])
        if f["element_type"] == "checkbox" and not v.get("required"):
            self.add(title=f"Optional checkbox '{name}' can be toggled ({p['route']})", category="functional", priority="P3",
                     steps=[_step("goto", f"Open {p['route']}", value=p["route"]), _step("check", f"Check '{name}'", f),
                            _step("assert_checked", f"'{name}' is checked", f)],
                     requires_auth=auth, source=fsrc, target_url=p["route"], expected_result="The checkbox can be selected.",
                     risk="Preference cannot be set.", confidence=0.85)
        if f["element_type"] == "dropdown" and len([o for o in f.get("options", []) if o.get("value")]) > 1:
            opt = [o for o in f["options"] if o.get("value")][-1]
            self.add(title=f"Dropdown '{name}' option '{opt['label']}' can be selected ({p['route']})", category="functional",
                     priority="P3", steps=[_step("goto", f"Open {p['route']}", value=p["route"]),
                                           _step("select_option", f"Select '{opt['label']}'", f, opt["value"]),
                                           _step("assert_value", "Selection is applied", f, opt["value"])],
                     requires_auth=auth, source=fsrc, target_url=p["route"], expected_result="The option is selected.",
                     risk="Users cannot choose this option.", confidence=0.85)

    def _login_tests(self, p, fields, submit, src) -> None:
        user = next((f for f in fields if f.get("input_type") != "password"), None)
        pwd = next((f for f in fields if f.get("input_type") == "password"), None)
        if not (user and pwd and submit):
            return
        route = p["route"]
        if self.has_credentials:
            self.add(title="Login with valid credentials", category="authentication", priority="P0",
                     steps=[_step("goto", "Open login page", value=route),
                            _step("fill", "Enter the configured username", user, "{{credential.username}}"),
                            _step("fill", "Enter the configured password", pwd, "{{credential.password}}"),
                            _step("click", "Submit login", submit),
                            # Structural, any language: signed in means the password form is gone.
                            _step("assert_hidden", "Login form is no longer displayed", pwd)],
                     source=src, target_url=route, expected_result="The user is signed in and leaves the login form.",
                     risk="Users cannot sign in.", confidence=0.85, preconditions=["A valid test account is configured"])
        self.add(title="Login rejected with wrong password", category="negative", priority="P1",
                 steps=[_step("goto", "Open login page", value=route),
                        _step("fill", "Enter a username", user, "{{credential.username}}" if self.has_credentials else "qa-nonexistent@example.com"),
                        _step("fill", "Enter a wrong password", pwd, "Wrong-Password-123!"),
                        _step("click", "Submit login", submit),
                        _step("assert_visible", "Password field still displayed (not signed in)", pwd)],
                 source=src, target_url=route, expected_result="Sign-in is refused and the login form remains, ideally with an error message.",
                 risk="Unauthorized access with invalid credentials.", confidence=0.8)
        self.add(title="Login form requires both fields", category="validation", priority="P1",
                 steps=[_step("goto", "Open login page", value=route), _step("click", "Submit empty login form", submit),
                        _step("assert_validation_message", "Username field reports it is required", user)],
                 source=src, target_url=route, expected_result="Empty credentials are rejected with a validation message.",
                 risk="Confusing or broken login validation.", confidence=0.8)

    def _search_term(self) -> str:
        """A word visitors can see in a product name, so the search has something real to find (never hidden text
        such as a closed age gate, TC-0083 searched for 'Confirm')."""
        stop = {"welcome", "about", "products", "product", "search", "contact", "login", "home", "dashboard", "your",
                "with", "cart", "regular", "price", "sale", "view", "shop", "count"}
        def words(text: str) -> list[str]:
            # Words in any script; a run of CJK characters (no spaces between words) gives a 2-character term.
            out = [w for w in re.findall(r"[^\W\d_]{4,}", text or "") if w.lower() not in stop]
            cjk = re.findall(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]{2,}", text or "")
            return out or [c[:2] for c in cjk]

        for p in self.pages:
            for e in p.get("elements", []):
                href = e.get("href") or ""
                if e.get("element_type") == "link" and re.search(r"/(products?|items?|p)/", href) and e.get("visible", True):
                    found = words(_name(e))
                    if found:
                        return found[0]
        for p in self.pages:
            if ({"catalog", "content"} & set(p["page_kinds"])) and p["route"] != "/":
                for h in p.get("headings", []):
                    found = words(h["text"])
                    if found:
                        return found[0]
        return "test"

    def _search_tests(self, p, fields, submit, src, term) -> None:
        box = fields[0]
        route = p["route"]

        def run(value: str) -> list[dict]:
            steps = [_step("goto", "Open search", value=route), _step("fill", f"Search for '{value[:40]}'", box, value)]
            steps.append(_step("click", "Submit search", submit) if submit else _step("press", "Press Enter", box, "Enter"))
            return steps

        self.add(title=f"Search returns results for an existing term ('{term}')", category="functional", priority="P1",
                 steps=run(term) + [_step("assert_http_ok", "No server error"), _step("assert_text", f"Results mention '{term}'", value=term)],
                 source=src, target_url=route, expected_result=f"Results containing '{term}' are displayed.",
                 risk="Users cannot find products/content.", confidence=0.7 if term != "test" else 0.5,
                 inferred_items=[] if term != "test" else ["Search term not derived from observed content"])
        self.add(title="Search with no matches shows an empty state", category="negative", priority="P2",
                 steps=run("zzqxnomatch") + [_step("assert_http_ok", "No server error"),
                                             _step("assert_not_text", "No stack trace or exception shown", value="/traceback|exception|stack trace/")],
                 source=src, target_url=route, expected_result="An empty-results message is shown without errors.",
                 risk="Confusing empty state or crash.", confidence=0.75)
        self.add(title="Search handles special characters (quote)", category="negative", priority="P1",
                 steps=run("it's \"quoted\"") + [_step("assert_http_ok", "No server error for special characters")],
                 source=src, target_url=route, expected_result="Special characters are handled safely without server errors.",
                 risk="Injection-style input causes crashes or data exposure.", confidence=0.8)
        self.add(title="Search input with script tag is rendered inert", category="security", priority="P1",
                 steps=run(XSS_PROBE) + [
                     _step("assert_no_script_execution", "The injected script did not run (direct XSS check)"),
                     _step("assert_http_ok", "No server error")],
                 source=src, target_url=route, expected_result="Input is escaped and not executed.",
                 risk="Reflected XSS vulnerability.", confidence=0.85, tags=["security-probe"])
        self.add(title="Empty search is handled", category="validation", priority="P3",
                 steps=run("") + [_step("assert_http_ok", "No server error on empty search")],
                 source=src, target_url=route, expected_result="Empty search is ignored or prompts for input without errors.",
                 risk="Crash on empty input.", confidence=0.8)

    def auth_scope(self) -> None:
        if not self.login_page:
            return
        login_route = self.login_page["route"]
        for p in self.protected[:4]:
            if "login" in p["page_kinds"]:
                continue
            self.add(title=f"Protected page {p['route']} redirects anonymous users to login", category="security", priority="P1",
                     steps=[_step("goto", f"Open {p['route']} without signing in", value=p["route"]),
                            _step("assert_url", "Redirected to the login page", value=login_route.split("?")[0])],
                     source={"type": "discovered", "page_refs": [p["page_key"], self.login_page["page_key"]]}, target_url=p["route"],
                     expected_result="Anonymous users cannot view the page and are sent to login.",
                     risk="Unauthorized access to authenticated content.", confidence=0.8)
        logout_page = next((p for p in self.protected if p.get("has_logout")), None)
        if logout_page and self.has_credentials:
            lo = next(e for e in logout_page["elements"] if e.get("is_logout"))
            protected_route = logout_page["route"]
            self.add(title="Logout ends the session", category="session", priority="P1", requires_auth=True,
                     steps=[_step("goto", f"Open {protected_route} while signed in", value=protected_route),
                            _step("click", "Click logout", lo),
                            _step("goto", f"Re-open {protected_route}", value=protected_route),
                            _step("assert_url", "Redirected to login after logout", value=login_route.split("?")[0])],
                     source={"type": "discovered", "page_refs": [logout_page["page_key"]], "element_refs": [lo["element_key"]]},
                     target_url=protected_route, expected_result="After logout, protected pages require signing in again.",
                     risk="Sessions persist after logout on shared devices.", confidence=0.8)
            self.add(title="Expired session (cookies cleared) requires re-authentication", category="session", priority="P2",
                     requires_auth=True,
                     steps=[_step("goto", f"Open {protected_route} while signed in", value=protected_route),
                            _step("clear_cookies", "Simulate session expiry by clearing cookies"),
                            _step("reload", "Reload the page"),
                            _step("assert_url", "Redirected to login", value=login_route.split("?")[0])],
                     source={"type": "discovered", "page_refs": [logout_page["page_key"]]}, target_url=protected_route,
                     expected_result="Once the session is gone the user is asked to sign in.",
                     risk="Stale sessions grant access.", confidence=0.75)

    def error_handling(self) -> None:
        if not self.pages:
            return
        missing = _step("goto", "Open a non-existent route (expect HTTP 404)", value="/qa-nonexistent-page-404")
        missing["expect_status"] = 404  # a 'not found' page answered with 200 hides broken links (soft 404)
        self.add(title="Unknown URL shows a friendly not-found page without leaking internals", category="error_handling", priority="P3",
                 steps=[missing,
                        _step("assert_not_text", "No stack trace / exception details", value="/traceback|exception|stack trace|at [a-z]+\\.java/")],
                 source={"type": "inferred", "page_refs": []}, target_url="/qa-nonexistent-page-404",
                 expected_result="A not-found page is shown without technical error details.",
                 risk="Information disclosure through error pages.", confidence=0.6,
                 inferred_items=["Route /qa-nonexistent-page-404 is synthetic (not observed)"])
        for p in self.pages:
            if is_error_page(p) or p.get("soft_404"):
                continue  # a dead page is reported once, as the broken link on the page that links to it
            if p.get("network_errors") or p.get("console_errors"):
                detail = (p.get("network_errors") or p.get("console_errors"))[0]
                self.add(title=f"Regression guard: {p['route']} has no failing resources", category="regression", priority="P2",
                         requires_auth=p.get("requires_auth", False),
                         steps=[_step("goto", f"Open {p['route']}", value=p["route"]),
                                _step("assert_http_ok", "No server errors"),
                                _step("audit_images", "Every image loads"),
                                _step("audit_links", "Every link works"),
                                _step("assert_no_console_errors", "No JavaScript errors")],
                         source={"type": "discovered", "page_refs": [p["page_key"]],
                                 "notes": f"Discovery observed: {str(detail.get('text') or detail.get('url'))[:150]}"},
                         target_url=p["route"], expected_result="Page loads all resources and scripts without errors.",
                         risk="Broken assets or scripts degrade the page.", confidence=0.9)

    def responsive(self) -> None:
        home = next((p for p in self.pages if "home" in p["page_kinds"]), self.pages[0] if self.pages else None)
        if not home:
            return
        link = next((e for e in home["elements"] if e["element_type"] == "link" and e.get("visible")), None)
        steps = [_step("set_viewport", "Use a mobile viewport (375x812)", value="375x812"),
                 _step("goto", "Open the start page", value=home["route"]), _step("assert_http_ok", "Page loads")]
        if link:
            steps.append(_step("assert_visible", f"Navigation link '{_name(link)}' is visible on mobile", link))
        self.add(title="Start page renders on a mobile viewport", category="responsive", priority="P3", steps=steps,
                 source={"type": "discovered", "page_refs": [home["page_key"]]}, target_url=home["route"],
                 expected_result="Key navigation remains visible and usable at 375px width.", risk="Mobile users cannot navigate.",
                 confidence=0.7)

    # ------------------------------------------------------------------------------ quality audits
    def _template_pages(self, limit: int = 60) -> list[dict]:
        """Pages that link to a page discovery found broken come first (the evidence is already there), then every page
        template (slug-aware, discovery order), then the other sampled pages of each template until the limit: broken
        images and links differ from post to post. Error pages and frames excluded."""
        from app.services.discovery.crawlcontrol import canonical_url, url_template

        broken = {canonical_url(p["url"]) for p in self.pages if p.get("url") and is_error_page(p)}
        seen, leads, first, rest = set(), [], [], []
        for p in self.pages:
            if p.get("soft_404") or p.get("embedded") or is_error_page(p):
                continue
            tpl = url_template(p.get("url") or p["route"])
            if any(canonical_url(lk.get("href") or "") in broken for lk in p.get("links") or [] if lk.get("internal")):
                leads.append(p)
            else:
                (rest if tpl in seen else first).append(p)
            seen.add(tpl)
        return (leads + first + rest)[:limit]

    def _a11y_pages(self) -> list[dict]:
        """Pages that get an accessibility scan: the first key pages (default), or one page per page template when
        the project selects coverage.accessibility_scope = per_template (bounded)."""
        if self.coverage.get("accessibility_scope") != "per_template":
            return self.representative[:8]
        from app.services.discovery.crawlcontrol import url_template

        seen, out = set(), []
        for p in self.pages:
            if p.get("soft_404") or p.get("embedded"):
                continue
            tpl = url_template(p.get("url") or p["route"])
            if tpl not in seen:
                seen.add(tpl)
                out.append(p)
        return out[:30]

    def _a11y_scan(self, p: dict, idx: int) -> None:
        name = self._page_name(p)
        self.add(title=f"Accessibility (WCAG 2.1 AA) scan: {name}", category="accessibility", priority="P1" if idx == 0 else "P2",
                 steps=[_step("goto", f"Open {p['route']}", value=p["route"]),
                        _step("audit_accessibility", "No serious or critical WCAG 2.1 A/AA violations (axe-core)", value="serious")],
                 requires_auth=p.get("requires_auth", False),
                 source={"type": "discovered", "page_refs": [p["page_key"]], "notes": "Standard quality audit"},
                 target_url=p["route"], confidence=0.95, tags=["audit", "a11y"],
                 expected_result="No accessibility violations of serious or critical impact (contrast, labels, names, ARIA, landmarks).",
                 risk="Visitors who rely on screen readers, keyboards or clear contrast may find parts of the page "
                      "hard to use; each rule's impact is stated with the finding (WCAG 2.1 AA).")

    def quality_audits(self) -> None:
        """Industry-standard checks every web release should pass: accessibility, performance, SEO, security,
        links, images, keyboard access and layout on common device widths."""
        home = next((p for p in self.pages if "home" in p["page_kinds"]), self.pages[0] if self.pages else None)
        a11y_pages = self._a11y_pages()
        for idx, p in enumerate(p for p in a11y_pages if p not in self.representative[:8]):
            self._a11y_scan(p, idx + 8)
        for idx, p in enumerate(self.representative[:8]):
            name = self._page_name(p)
            auth = p.get("requires_auth", False)
            src = {"type": "discovered", "page_refs": [p["page_key"]], "notes": "Standard quality audit"}
            go = _step("goto", f"Open {p['route']}", value=p["route"])
            if p in a11y_pages:
                self._a11y_scan(p, idx)
            self.add(title=f"Performance budget: {name}", category="performance", priority="P2",
                     steps=[go, _step("audit_performance", "Load time, LCP, page weight and request count within budget")],
                     requires_auth=auth, source=src, target_url=p["route"], confidence=0.9, tags=["audit", "performance"],
                     expected_result="DOM ready ≤ 2.5 s, full load ≤ 4 s, Largest Contentful Paint ≤ 2.5 s, weight ≤ 3 MB, ≤ 100 requests.",
                     risk="Slow pages lose visitors and search ranking, especially on mobile networks.")
            # A document shown inside another page's frame: search metadata belongs to the host page.
            if not p.get("embedded"):
                self.add(title=f"SEO & metadata: {name}", category="seo", priority="P3",
                         steps=[go, _step("audit_seo", "Title, meta description, viewport, language and H1 are present")],
                         requires_auth=auth, source=src, target_url=p["route"], confidence=0.95, tags=["audit", "seo"],
                         expected_result="Essential metadata is present and well-formed.", risk="Poor search visibility and link previews.")
        # Links and images are cheap to check and break page by page: one page per page template (bounded), not only
        # the first key pages (RUN-2026-000029 missed the documented 404/500 links on the-internet's /status_codes).
        for p in self._template_pages():
            name = self._page_name(p)
            auth = p.get("requires_auth", False)
            src = {"type": "discovered", "page_refs": [p["page_key"]], "notes": "Standard quality audit"}
            go = _step("goto", f"Open {p['route']}", value=p["route"])
            self.add(title=f"No broken links: {name}", category="links", priority="P2",
                     steps=[go, _step("audit_links", "Every in-scope link responds, tel:/mailto: links are valid, #anchors exist",
                                      value=self._soft404_value())],
                     requires_auth=auth, source=src, target_url=p["route"], confidence=0.95, tags=["audit", "links"],
                     expected_result="All links work; no 4xx/5xx responses, malformed contact links or missing anchor targets.",
                     risk="Dead ends frustrate users and hurt credibility and SEO.")
            if (p.get("signals") or {}).get("images", 1) == 0:
                continue  # nothing to check: such a test could only ever be "not checked"
            self.add(title=f"All images load: {name}", category="content", priority="P2",
                     steps=[go, _step("audit_images", "Every image loads (lazy images included)")],
                     requires_auth=auth, source=src, target_url=p["route"], confidence=0.95, tags=["audit", "images"],
                     expected_result="All images load successfully.", risk="Broken images look unprofessional and hide product information.")
        if home and not self.map.get("target", {}).get("hosted_preview"):  # the sandbox, not the site, sets headers
            self.add(title="Security headers & HTTPS", category="security", priority="P2",
                     steps=[_step("goto", "Open the start page", value=home["route"]),
                            _step("audit_security", "HTTPS, nosniff, clickjacking protection, no mixed content")],
                     source={"type": "discovered", "page_refs": [home["page_key"]]}, target_url=home["route"], confidence=0.95,
                     tags=["audit", "security"], expected_result="Served over HTTPS with essential security headers and no mixed content.",
                     risk="Clickjacking, MIME-sniffing attacks and data interception.")
        if home:
            self.add(title="Keyboard-only navigation works", category="accessibility", priority="P2",
                     steps=[_step("goto", "Open the start page", value=home["route"]),
                            _step("audit_keyboard", "Tab reaches interactive elements with a visible focus indicator", value="15")],
                     source={"type": "discovered", "page_refs": [home["page_key"]]}, target_url=home["route"], confidence=0.85,
                     tags=["audit", "a11y", "keyboard"], expected_result="Keyboard users can reach controls and see where focus is (WCAG 2.1.1, 2.4.7).",
                     risk="Keyboard and screen-reader users cannot operate the site.")

    def viewports(self) -> None:
        devices = [("mobile", "375x812", "P2"), ("tablet", "768x1024", "P3"), ("laptop", "1280x800", "P3"), ("wide desktop", "1920x1080", "P3")]
        for p in self.representative[:3]:
            name = self._page_name(p)
            for label, size, prio in devices:
                self.add(title=f"Layout fits {label} screens ({size}): {name}", category="responsive", priority=prio,
                         steps=[_step("set_viewport", f"Use a {label} viewport ({size})", value=size),
                                _step("goto", f"Open {p['route']}", value=p["route"]),
                                _step("assert_no_horizontal_scroll", "No content overflows the screen width"),
                                _step("assert_http_ok", "Page loads without errors")],
                         requires_auth=p.get("requires_auth", False), source={"type": "discovered", "page_refs": [p["page_key"]]},
                         target_url=p["route"], confidence=0.9, tags=["audit", "responsive", label],
                         expected_result=f"The page renders without horizontal scrolling at {size}.",
                         risk=f"{label.capitalize()} visitors see cut-off content or must scroll sideways.")

    # ------------------------------------------------------------------------------ in-page behaviour
    def anchors_and_contacts(self) -> None:
        for p in self.representative[:6]:
            els = p.get("elements", [])
            for frag in (p.get("fragment_targets") or [])[:8]:
                link = next((e for e in els if e["element_type"] == "link" and e.get("href", "").endswith("#" + frag)
                             and e.get("visible", True) and not e.get("revealed_by")), None)
                if not link:
                    continue
                self.add(title=f"'{_name(link)}' link scrolls to the #{frag} section", category="navigation", priority="P2",
                         steps=[_step("goto", f"Open {p['route']}", value=p["route"]),
                                _step("click", f"Click '{_name(link)}'", link),
                                _step("assert_in_viewport", f"Section #{frag} is on screen", value=None,
                                      locator={"strategy": "css", "value": f"#{frag}"})],
                         requires_auth=p.get("requires_auth", False), source={"type": "discovered", "page_refs": [p["page_key"]],
                                                                               "element_refs": [link["element_key"]]},
                         target_url=p["route"], confidence=0.9, tags=["anchor"],
                         expected_result=f"Clicking '{_name(link)}' brings the #{frag} section into view.",
                         risk="Visitors cannot reach this content from the menu.")
            kinds = [("tel:", "Phone", r"tel:\+?\d"), ("mailto:", "Email", "mailto:"), ("https://wa.me/", "WhatsApp", "wa.me/"),
                     ("maps", "Map / address", "maps")]
            for prefix, label, expect in kinds:
                link = next((e for e in els if e["element_type"] == "link" and prefix in (e.get("href") or "")
                             and not e.get("revealed_by")), None)
                if not link:
                    continue
                href = link["href"]
                self.add(title=f"{label} contact link is correctly configured ('{_name(link)[:40]}')", category="content", priority="P2",
                         steps=[_step("goto", f"Open {p['route']}", value=p["route"]),
                                _step("assert_visible", f"{label} link is visible", link),
                                _step("assert_attribute", f"Link points to {href[:60]}", link, f"href={href}")],
                         requires_auth=p.get("requires_auth", False), source={"type": "discovered", "page_refs": [p["page_key"]],
                                                                               "element_refs": [link["element_key"]]},
                         target_url=p["route"], confidence=0.9, tags=["contact"],
                         expected_result=f"The {label.lower()} link is visible and targets {href[:80]}.",
                         risk="Customers cannot contact the business.")
            break  # contact links are site-wide; checked on the first page that has them

    def interactive_states(self) -> None:
        """Tests for dynamic behaviour found by clicking safe controls during discovery."""
        for p in self.representative[:6]:
            by_key = {e["element_key"]: e for e in p.get("elements", [])}
            seen_titles: set[str] = set()
            for st in (p.get("states") or [])[:20]:
                path = [by_key.get(k) for k in st.get("trigger_path", [])]
                if not path or any(e is None for e in path):
                    continue
                trig = path[-1]
                steps = [_step("goto", f"Open {p['route']}", value=p["route"])]
                steps += [_step("click", f"Click '{_name(e)}'", e) for e in path]
                where = " → ".join(_name(e)[:30] for e in path)
                src = {"type": "discovered", "page_refs": [p["page_key"]], "element_refs": [e["element_key"] for e in path],
                       "notes": f"Behaviour observed during discovery ({st['state_key']})"}
                auth = p.get("requires_auth", False)
                effect = st.get("effect")
                if effect == "update" and st.get("changes"):
                    ch = st["changes"][0]
                    target = by_key.get(ch.get("element_key") or "")
                    if not target:
                        continue
                    title = f"'{where}' updates '{ch['before'][:30]}' to '{ch['after'][:30]}'"
                    steps.append(_step("assert_text", f"'{_name(target)[:30]}' now shows '{ch['after'][:40]}'", target, ch["after"]))
                    self.add(title=title, category="functional", priority="P1", steps=steps, requires_auth=auth, source=src,
                             target_url=p["route"], confidence=0.85, tags=["interaction", "state"],
                             expected_result=f"After the action, '{ch['before']}' changes to '{ch['after']}'.",
                             risk="Core interaction (e.g. adding to cart) does not update the interface.")
                elif effect == "filter" and st.get("count_changes"):
                    item, cnt = max(st["count_changes"].items(), key=lambda kv: kv[1]["before"])
                    title = f"'{where}' filters the list to {cnt['after']} item(s)"
                    steps.append(_step("assert_count", f"{cnt['after']} '{item[:30]}' items are listed",
                                       value=str(cnt["after"]), locator={"strategy": "text", "value": item, "exact": True}))
                    steps[-1]["locator"]["exact"] = True
                    self.add(title=title, category="functional", priority="P2", steps=steps, requires_auth=auth, source=src,
                             target_url=p["route"], confidence=0.7, tags=["interaction", "filter"],
                             expected_result=f"Selecting '{_name(trig)}' shows {cnt['after']} of {cnt['before']} items.",
                             risk="Visitors cannot narrow down the catalogue.",
                             inferred_items=["Item counts reflect catalogue data at discovery time and change if the catalogue changes"])
                elif effect == "scroll" and st.get("scrolled_to"):
                    title = f"'{where}' scrolls to the #{st['scrolled_to']} section"
                    steps.append(_step("assert_in_viewport", f"Section #{st['scrolled_to']} is on screen",
                                       locator={"strategy": "css", "value": f"#{st['scrolled_to']}"}))
                    self.add(title=title, category="navigation", priority="P2", steps=steps, requires_auth=auth, source=src,
                             target_url=p["route"], confidence=0.85, tags=["interaction", "cta"],
                             expected_result=f"The #{st['scrolled_to']} section is brought into view.", risk="Call-to-action does nothing.")
                elif effect == "navigation" and st.get("navigates_to"):
                    title = f"'{where}' opens {st['navigates_to']}"
                    form = next((f for f in p.get("forms", []) if st.get("via_form") and f.get("form_key") == st["via_form"]), None)
                    if form is not None:
                        # Discovery got there by completing the form: so must the test, or the page just shows its
                        # "required" message and stays (a false "does not open").
                        fills = [x for k in form.get("fields", []) if k in by_key for x in self._fill_valid(by_key[k])]
                        last_click = max(i for i, x in enumerate(steps) if x["action"] in ("click", "dblclick"))
                        steps[last_click:last_click] = fills
                        title = f"Completing '{where}' opens {st['navigates_to']}"
                    steps.append(_step("assert_url", f"URL contains {st['navigates_to']}", value=st["navigates_to"].split("?")[0]))
                    self.add(title=title, category="navigation", priority="P2", steps=steps, requires_auth=auth, source=src,
                             target_url=p["route"], confidence=0.85, tags=["interaction"],
                             expected_result=f"The user is taken to {st['navigates_to']}.", risk="Broken call-to-action.")
                elif effect == "reveal" and st.get("revealed"):
                    shown = [by_key[k] for k in st["revealed"] if k in by_key and _name(by_key[k]) != by_key[k]["element_key"]]
                    closers = [e for e in shown if re.fullmatch(r"\s*(✕|×|x|close|back|← back to home|cancel)\s*", _name(e).lower())
                               or "close" in _name(e).lower()]
                    # Prefer meaningful, named content over icon-only controls (‹ › − +).
                    content = sorted([e for e in shown if e not in closers],
                                     key=lambda e: -len(re.sub(r"[^A-Za-z0-9]", "", _name(e))))[:3]
                    content = [e for e in content if re.search(r"[A-Za-z0-9]{2,}", _name(e))] or content[:1]
                    if not content:
                        continue
                    title = f"'{where}' shows {', '.join(repr(_name(e)[:25]) for e in content[:3])}"
                    if title in seen_titles:
                        continue
                    seen_titles.add(title)
                    self.add(title=title, category="functional", priority="P2",
                             steps=steps + [_step("assert_visible", f"'{_name(e)[:40]}' is shown", e) for e in content],
                             requires_auth=auth, source=src, target_url=p["route"], confidence=0.85, tags=["interaction", "reveal"],
                             expected_result=f"Clicking '{_name(trig)}' reveals {', '.join(_name(e)[:30] for e in content)}.",
                             risk="Hidden content (menus, product lists, dialogs) cannot be opened.")
                    if closers:
                        c = closers[0]
                        self.add(title=f"'{where}' panel can be closed with '{_name(c)[:20]}'", category="functional", priority="P3",
                                 steps=steps + [_step("click", f"Click '{_name(c)[:30]}'", c),
                                                _step("assert_hidden", f"'{_name(content[0])[:30]}' is no longer shown", content[0])],
                                 requires_auth=auth, source=src, target_url=p["route"], confidence=0.75, tags=["interaction", "close"],
                                 expected_result="The opened panel closes again.", risk="Users get stuck in a dialog or panel.")

    def functional_rules(self) -> None:
        """Rule-based functional checks (client delivery, part 3): behaviour any site must have, judged without AI.
        Each test opens a page and runs one self-contained check (execution/functional_rules.py)."""
        from app.services.discovery.sitekind import _BUY
        from app.services.execution.functional_rules import sort_intent

        def test(title: str, p: dict, check: dict, *, cond: str, risk: str, expected: str, priority: str = "P1",
                 before: list[dict] | None = None) -> None:
            self.add(title=title, test_condition=cond, category="functional", priority=priority,
                     steps=[_step("goto", f"Open {p['route']}", value=p["route"])] + (before or []) + [check],
                     requires_auth=p.get("requires_auth", False), target_url=p["route"], confidence=0.9,
                     source={"type": "discovered", "page_refs": [p["page_key"]], "notes": "Rule-based functional check (no AI)"},
                     expected_result=expected, risk=risk, tags=["rule-check"])

        buy_pages, home_done, stuck_done, searched = [], 0, 0, False
        for p in self.representative:
            els = [e for e in p.get("elements", []) if e.get("visible", True) and not e.get("disabled")]
            where = p["route"]
            # Sorting: every option whose label says which order it promises.
            for e in els:
                if e.get("tag") != "select":
                    continue
                opts = [o.get("label") if isinstance(o, dict) else str(o) for o in (e.get("options") or [])]
                for o in [o for o in opts if o and sort_intent(o)][:4]:
                    test(f"Sorting by '{o}' on {where} puts the list in that order", p,
                         _step("audit_sort", f"Choose '{o}' and check the order of the listed items", e, value=o),
                         cond="Verify sorting", risk="Visitors cannot find items in the order they asked for.",
                         expected=f"After choosing '{o}', the listed items are in that order.")
            # Price range: the upper handle of a slider, or a range input.
            sliders = [e for e in els if e.get("role") == "slider" or e.get("input_type") == "range"]
            if sliders:
                test(f"Narrowing the price range on {where} hides items outside it", p,
                     _step("audit_price_filter", "Lower the highest price and check every listed price", sliders[-1]),
                     cond="Verify catalogue filtering", risk="The price filter shows items the visitor ruled out.",
                     expected="After lowering the highest price, no listed item costs more.")
            # Add to cart: each distinct button (up to 6), so items that cannot be added are found.
            # A control that adds to the cart: a button with a short label, not a link whose name happens to contain
            # "add to cart" (proof run 4: the menu link "Ecommerce - Login, Add to Cart, Submit order").
            buys = [e for e in els if _BUY.search(e.get("text") or e.get("label") or "")
                    and (e.get("role") == "button" or e.get("tag") in ("button", "input"))
                    and len((e.get("text") or e.get("label") or "").strip()) <= 30]
            if buys:
                buy_pages.append((p, buys))
            for n, e in enumerate(buys[:6], start=1):
                test(f"Add to cart on {where} (item {n} of {min(len(buys), 6)}) visibly adds the item", p,
                     _step("audit_add_to_cart", f"Click '{_name(e)}' (item {n}) and check that something changes", e),
                     cond="Verify cart and ordering behaviour", risk="Items cannot be added to the cart.",
                     expected="The cart count, the button or a message shows the item was added, without an error.")
            # Typing goes where it is typed: every form with two or more text fields (not login, search or payment).
            for f in p.get("forms") or []:
                if f.get("purpose") in ("login", "search", "payment") or f.get("has_password") or not f.get("css"):
                    continue
                texts = [x for x in self.form_fields(p, f) if x.get("element_type") in ("input", "textarea")
                         and x.get("input_type") in ("", "text", "email", "tel", "search", "url", "number", None)]
                kind = f.get("purpose") if f.get("purpose") not in (None, "", "other") else "form"
                if len(texts) >= 2:
                    test(f"Each field of the {kind} on {where} keeps what is typed into it", p,
                         _step("audit_field_integrity", "Type into every field and read them all back",
                               locator={"strategy": "css", "value": f["css"]}),
                         cond="Verify form input", risk="What a visitor types ends up in the wrong field or is lost.",
                         expected="Every field shows exactly what was typed into it; no other field changes.")
                submit = next((x for x in p.get("elements", []) if x["element_key"] == f.get("submit_element_key")), None)
                if submit is not None and f.get("purpose") not in ("newsletter",):
                    fills = [st for x in self.form_fields(p, f) for st in self._fill_valid(x)]
                    if fills:
                        test(f"Sending the {kind} on {where} gets a visible response", p,
                             _step("audit_form_response", "Send the completed form and check that the page answers",
                                   submit), before=fills, priority="P2",
                             cond="Verify form submission with valid data", risk="Visitors get no answer after sending.",
                             expected="After sending, a new page, a message or a field error is shown.")
            # Search: a word from an item name shown on the site must be found.
            for f in p.get("forms") or []:
                if f.get("purpose") != "search" or searched:
                    continue  # one search check per site: the same box is usually on every page
                box = next((x for x in self.form_fields(p, f) if x.get("element_type") == "input"), None)
                term = self._item_word()
                if box is not None and term:
                    searched = True
                    test(f"Searching for '{term}' (shown on the site) finds it", p,
                         _step("audit_search", f"Search for '{term}' and read the results", box, value=term),
                         cond="Verify search functionality", risk="Visitors cannot find items that exist.",
                         expected=f"The results list an item containing '{term}', or say clearly that nothing matched.")
                break
            if {"catalog", "product_list", "listing"} & set(p.get("page_kinds") or []) or len(buys) >= 3:
                test(f"Items on {where} show their own pictures", p,
                     _step("audit_listing_images", "Compare the pictures of the listed items"), priority="P2",
                     cond="Verify catalogue content", risk="Every item shows the same (wrong) picture.",
                     expected="Different items do not all show the same picture.")
            if home_done < 3 and any(re.match(r"(?i)^(home|start|startseite|accueil|inicio)$", (e.get("text") or "").strip())
                                     for e in els if e.get("role") == "link"):
                home_done += 1
                test(f"'Home' links on {where} lead to the start page", p,
                     _step("audit_home_links", "Check where every link named Home or Start leads"), priority="P2",
                     cond="Verify navigation between pages", risk="Visitors who click Home end up somewhere else.",
                     expected="Every link named Home or Start leads to the start page.")
            if stuck_done < 8:
                stuck_done += 1
                test(f"{where} settles and offers a way on", p,
                     _step("audit_not_stuck", "No loading indicator after 10 s, and at least one link or button"),
                     priority="P2", cond="Verify pages load without errors",
                     risk="Visitors are stuck on a page that never finishes loading or has no way out.",
                     expected="No loading indicator is still showing after 10 s, and the page has a link or button.")
        # Cart totals: add two items, open the cart, and check the arithmetic.
        cart = next((p for p in self.pages if "cart" in (p.get("page_kinds") or [])
                     or re.search(r"(?i)/(cart|basket|bag)\b", p["route"])), None)
        if cart and buy_pages:
            p, buys = buy_pages[0]
            adds = [_step("click", f"Add item {n} to the cart", e) for n, e in enumerate(buys[:2], start=1)]
            self.add(title=f"The cart at {cart['route']} adds up after adding {len(adds)} item(s)", test_condition="Verify cart and ordering behaviour",
                     category="functional", priority="P1", tags=["rule-check"], confidence=0.9,
                     steps=[_step("goto", f"Open {p['route']}", value=p["route"])] + adds +
                           [_step("goto", "Open the cart", value=cart["route"]),
                            _step("audit_cart_totals", "Check the cart's count and subtotal against its items")],
                     requires_auth=bool(p.get("requires_auth") or cart.get("requires_auth")), target_url=cart["route"],
                     source={"type": "discovered", "page_refs": [p["page_key"], cart["page_key"]],
                             "notes": "Rule-based functional check (no AI)"},
                     expected_result="The cart's count matches its items and the line prices add up to the subtotal.",
                     risk="Visitors are charged or shown amounts that do not add up.")

    def _item_word(self) -> str:
        """A word from an item shown on the site (a product link), for a search that must find it."""
        for p in self.representative:
            if not ({"catalog", "product_list", "listing"} & set(p.get("page_kinds") or [])):
                continue
            for e in p.get("elements", []):
                path = urlparse(e.get("href") or "").path  # the address's path: a port number is not an item id
                if e.get("role") == "link" and re.search(r"(?i)product|item|/p/|/\d+(/|$)", path):
                    for w in re.findall(r"[A-Za-zÀ-ÿ]{4,}", e.get("text") or ""):
                        if w.lower() not in {"view", "details", "more", "product", "item", "shop", "cart", "home", "back"}:
                            return w
        return ""

    def build(self) -> list[dict]:
        self.smoke()
        self.navigation()
        self.forms()
        self.standalone_controls()
        self.interactive_states()
        self.functional_rules()
        self.anchors_and_contacts()
        self.auth_scope()
        self.error_handling()
        self.responsive()
        self.viewports()
        self.quality_audits()
        return self.tests


# Test conditions ("what we verify") in the order they are matched against test titles.
CONDITION_RULES: list[tuple[str, str]] = [
    (r"^Login with valid", "Verify login with valid credentials"),
    (r"^Login rejected", "Verify login with invalid credentials"),
    (r"^Login form requires", "Verify required-field validation on login"),
    (r"Invalid email", "Verify email format validation"),
    (r"Required field validation|Empty submission", "Verify required-field validation"),
    (r"max length|accepts exactly|shorter than|lower bound|above maximum|below minimum", "Verify input length and range limits"),
    (r"Repeated submission", "Verify duplicate submissions are handled"),
    (r"^Submit .* with valid data", "Verify form submission with valid data"),
    (r"^Search|Empty search", "Verify search functionality"),
    (r"Protected page", "Verify access control for protected pages"),
    (r"Logout|Expired session", "Verify session and logout behaviour"),
    (r"Unknown URL", "Verify error handling"),
    (r"loads without errors|Regression guard", "Verify pages load without errors"),
    (r"^Navigate from|back/forward", "Verify navigation between pages"),
    (r"contact link", "Verify contact details and links"),
    (r"scrolls to", "Verify in-page navigation"),
    (r"(?i)cart|add to order|add to basket", "Verify cart and ordering behaviour"),
    (r"filters the list", "Verify catalogue filtering"),
    (r"panel can be closed|' shows ", "Verify interactive panels and dialogs"),
    (r"Layout fits|mobile viewport", "Verify responsive layout across devices"),
    (r"^Keyboard", "Verify keyboard accessibility"),
    (r"^Accessibility", "Verify accessibility (WCAG 2.1 AA)"),
    (r"^Performance", "Verify page performance"),
    (r"^SEO", "Verify SEO metadata"),
    (r"^Security headers", "Verify security headers and HTTPS"),
    (r"^No broken links", "Verify links"),
    (r"^All images", "Verify images load"),
    (r"Dropdown|checkbox", "Verify form controls"),
]
# Scenario tests also verify that nothing broke along the way (a senior QA habit).
_EXTRA_CHECK_CATEGORIES = {"functional", "navigation", "content", "regression"}


def _finalize(t: dict) -> dict:
    if not t.get("test_condition"):
        t["test_condition"] = next((c for pat, c in CONDITION_RULES if re.search(pat, t["title"])), "")
    actions = {s["action"] for s in t["steps"]}
    if t["category"] in _EXTRA_CHECK_CATEGORIES and not any(a.startswith("audit_") for a in actions):
        if "assert_http_ok" not in actions:
            t["steps"].append(_step("assert_http_ok", "No server errors (HTTP 4xx/5xx) occurred during the test"))
        if "assert_no_console_errors" not in actions:
            t["steps"].append(_step("assert_no_console_errors", "No JavaScript errors occurred during the test"))
    return t


# Which project coverage switch (settings.coverage.audits) each audit step belongs to.
AUDIT_OF_ACTION = {"audit_accessibility": "accessibility", "audit_performance": "performance", "audit_seo": "seo",
                   "audit_security": "security", "audit_links": "links", "audit_images": "images",
                   "assert_no_horizontal_scroll": "responsive", "audit_keyboard": "keyboard"}
# Rule-based functional checks: bounded by the generator (one per control or page), never cut by the per-condition limit.
AUDIT_OF_ACTION.update({a: "functional_rules" for a in ("audit_sort", "audit_price_filter", "audit_add_to_cart",
                                                         "audit_cart_totals", "audit_field_integrity", "audit_search",
                                                         "audit_home_links", "audit_listing_images", "audit_not_stuck",
                                                         "audit_form_response")})


def audit_kind(test: dict) -> str:
    for st in test.get("steps", []):
        kind = AUDIT_OF_ACTION.get(st.get("action", ""))
        if kind:
            return kind
    return "responsive" if test.get("category") == "responsive" else ""


def generate_heuristic(app_map: dict, *, has_credentials: bool, max_tests: int = 200, coverage: dict | None = None) -> list[dict]:
    builder = _Builder(app_map, has_credentials, coverage)
    tests = [_finalize(t) for t in builder.build()]
    selected = {k: v for k, v in ((coverage or {}).get("audits") or {}).items()}
    tests = [t for t in tests if selected.get(audit_kind(t), True)]  # audits the project did not select are not generated
    order = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
    tests.sort(key=lambda t: order.get(t["priority"], 2))
    return tests[:max_tests]
