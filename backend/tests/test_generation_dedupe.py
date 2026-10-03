"""One footer form is one feature: purpose labels, global forms tested once, scenario de-duplication (audit item 10)."""
import json

from app.services.discovery.crawler import form_signature, mark_global_forms
from app.services.generation.generator import compact_page
from app.services.generation.heuristic import generate_heuristic
from app.services.generation.validator import build_index, cap_per_condition, dedupe, validate_test
from app.services.scope import Scope

BASE = "https://shop.example.com"


def _el(key, etype, name, *, input_type="", href="", form_key="", role=None):
    role = role or {"link": "link", "button": "button", "input": "textbox"}.get(etype, "")
    return {"element_key": key, "element_type": etype, "tag": "input" if etype == "input" else etype, "role": role,
            "accessible_name": name, "label": "", "text": name, "placeholder": "", "input_type": input_type,
            "field_name": "contact[email]" if input_type == "email" else "", "href": href, "visible": True,
            "disabled": False, "form_key": form_key, "validation": {"required": True} if input_type == "email" else {},
            "locators": [{"strategy": "role", "role": role, "value": name}, {"strategy": "css", "value": f"#{key}"}]}


def _page(n, route, kinds, extra=()):
    fk = f"F-{n}"
    els = [_el(f"E-{n}1", "input", "Enter your email", input_type="email", form_key=fk),
           _el(f"E-{n}2", "button", "Subscribe", form_key=fk)] + list(extra)
    form = {"form_key": fk, "action": "/contact#newsletter-footer", "control_signature": "contact[email]:email",
            "submit_name": "Subscribe", "fields": [f"E-{n}1"], "submit_element_key": f"E-{n}2", "purpose": "newsletter",
            "region": "footer", "has_password": False, "password_fields": 0}
    form["signature"] = form_signature(form)
    return {"page_key": f"P-00{n}", "route": route, "url": BASE + route, "title": route, "page_kinds": list(kinds),
            "elements": els, "forms": [form], "headings": [], "visible_text": "", "status_code": 200, "states": []}


def shop_map():
    pages = [_page(1, "/", ["home"], [_el("E-19", "link", "Add To Cart NovoFine 32G Pen Needles",
                                          href=BASE + "/products/novofine-32g")]),
             _page(2, "/cart", ["cart"]), _page(3, "/pages/about-us", ["content"]),
             _page(4, "/collections/all", ["catalog"])]
    m = {"pages": pages, "target": {"start_url": BASE + "/"}}
    m["global_forms"] = mark_global_forms(pages)
    return m


def test_heuristics_test_a_global_form_once_and_name_it_by_purpose():
    tests = generate_heuristic(shop_map(), has_credentials=False)
    newsletter = [t for t in tests if "newsletter" in t["title"].lower() or "ENTER YOUR EMAIL" in t["title"]
                  or "Enter your email" in t["title"]]
    assert newsletter and {t["target_url"] for t in newsletter} == {"/"}  # only on the first page it was seen on
    assert not [t for t in tests if "cart form" in t["title"].lower()]  # TC-0095 called it the 'cart form'
    assert any(t["title"] == "Submit newsletter signup form on / with valid data" for t in tests)


def test_search_term_comes_from_visible_product_names():
    from app.services.generation.heuristic import _Builder

    m = shop_map()
    m["pages"][0]["headings"] = []  # hidden age-gate headings are no longer collected at all
    assert _Builder(m, False)._search_term() == "NovoFine"


def test_llm_sees_a_global_form_only_on_its_first_page():
    m = shop_map()
    first = {g["global_key"]: g["first_page"] for g in m["global_forms"]}
    home, cart = compact_page(m["pages"][0], first), compact_page(m["pages"][1], first)
    assert [f["purpose"] for f in home["forms"]] == ["newsletter"] and home["forms"][0]["global"] == "G-001"
    assert cart["forms"] == [] and not [e for e in cart["elements"] if e["n"] in ("Enter your email", "Subscribe")]


def _validate(spec, m):
    s = Scope(["shop.example.com"])
    s._resolved_ok.add("shop.example.com")
    return validate_test(json.loads(json.dumps({"expected_result": "x", "confidence": 0.8, "category": "validation", **spec})),
                         m, s, BASE, indexes=build_index(m))[1]


def _email_case(route, n, value="not-an-email", title=None):
    return {"title": title or f"Invalid email rejected on {route}", "steps": [
        {"action": "goto", "value": route},
        {"action": "fill", "value": value, "locator": {"strategy": "role", "role": "textbox", "value": "Enter your email",
                                                         "element_ref": f"E-{n}1"}},
        {"action": "click", "locator": {"strategy": "role", "role": "button", "value": "Subscribe", "element_ref": f"E-{n}2"}},
        {"action": "assert_validation_message"}, {"action": "assert_no_console_errors"}]}


def test_same_global_form_scenario_on_different_pages_is_a_duplicate():
    m = shop_map()
    home = _validate(_email_case("/", 1), m)
    cart = _validate(_email_case("/cart", 2, title="Newsletter on cart rejects bad email"), m)
    about = _validate(_email_case("/pages/about-us", 3, title="Footer subscription validates format"), m)
    other_value = _validate(_email_case("/", 1, value="a@b", title="Email without a domain suffix is rejected"), m)
    dups = dedupe([("home", home), ("cart", cart), ("about", about), ("other", other_value)])
    assert dups == {"cart": "home", "about": "home"}  # a different invalid value is a different case


def test_cap_per_condition_counts_existing_tests():
    items = [(f"t{i}", "Verify email format validation", None) for i in range(10)] + [("x", "Verify search", None)]
    assert cap_per_condition(items, 8) == {"t8", "t9"}
    assert cap_per_condition(items, 8, {"Verify email format validation": 7}) == {f"t{i}" for i in range(1, 10)}
