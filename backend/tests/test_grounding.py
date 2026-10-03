"""Validator grounding: tests must match what discovery observed (audit items 5-9, 11, 12, 13b)."""
import json

import pytest

from app.services.generation.validator import build_index, validate_test
from app.services.scope import Scope

BASE = "https://shop.example.com"


def _el(key, etype, name, *, role=None, css=None, input_type="", href="", visible=True, disabled=False, form_key=""):
    role = role or {"link": "link", "button": "button", "input": "textbox", "checkbox": "checkbox"}.get(etype, "")
    locs = [{"strategy": "role", "role": role, "value": name}] if role and name else []
    locs.append({"strategy": "css", "value": css or f"#{key.lower()}"})
    return {"element_key": key, "element_type": etype, "role": role, "accessible_name": name, "label": "", "text": name,
            "placeholder": "", "input_type": input_type, "href": href, "visible": visible, "disabled": disabled,
            "form_key": form_key, "locators": locs}


def _page(key, route, elements, *, title="", text="", hidden=(), requires_auth=False, kinds=("content",), url=None):
    return {"page_key": key, "route": route, "url": url or BASE + route, "title": title, "visible_text": text,
            "headings": [], "hidden_texts": list(hidden), "elements": elements, "forms": [], "states": [],
            "requires_auth": requires_auth, "status_code": 200, "page_kinds": list(kinds)}


def _newsletter(prefix):
    return [_el(f"{prefix}-email", "input", "Enter your email", input_type="email", css="input#nl-email", form_key="F"),
            _el(f"{prefix}-submit", "button", "Subscribe", css="button#nl-submit", form_key="F")]


@pytest.fixture(scope="module")
def shop():
    pages = [
        _page("P-001", "/", [_el("E-001", "link", "Catalog", href=BASE + "/collections/all"),
                             _el("E-002", "button", "Pause slideshow", visible=False),
                             _el("E-003", "link", "Contact", href=BASE + "/pages/contact")] + _newsletter("N1"),
              title="Shop | Smile more", text="Premium pen needles. Free shipping in the USA.",
              hidden=["Confirm your age", "Come back when you're older"], kinds=("home",)),
        _page("P-002", "/collections/all", [_el("E-020", "button", "AVAILABILITY"),
                                            _el("E-021", "checkbox", "Out of stock (0)", input_type="checkbox"),
                                            _el("E-022", "link", "NovoFine 32G", href=BASE + "/products/novofine-32g")]
              + _newsletter("N2"), title="Products", text="Products Availability Price NovoFine 32G", kinds=("catalog",)),
        _page("P-003", "/products/novofine-32g", [_el("E-030", "button", "Add to cart", css="button[name=add]")]
              + _newsletter("N3"), title="NovoFine 32G", text="NovoFine 32G $49.99 Add to cart", kinds=("catalog",)),
        _page("P-004", "/pages/contact", [_el("E-040", "input", "Email", input_type="email", css="#contact-email"),
                                          _el("E-041", "button", "Send message")] + _newsletter("N4"),
              title="Contact", text="Get in touch Email Message Send message"),
        _page("P-005", "/account/login", [], title="Account", text="Login Email Password Sign in", kinds=("login",),
              url=BASE + "/account/login?return_url=%2Faccount"),
    ]
    return {"pages": pages}


@pytest.fixture
def scope():
    s = Scope(allowed_domains=["shop.example.com"])
    s._resolved_ok.add("shop.example.com")
    return s


def run(spec, shop, scope, **kw):
    spec = {"expected_result": "works", "confidence": 0.9, "priority": "P1", "category": "functional", **spec}
    return validate_test(json.loads(json.dumps(spec)), shop, scope, BASE, indexes=build_index(shop), **kw)


# ---------------- item 5: false premises are hypotheses ----------------
def test_login_redirect_on_a_public_page_is_a_hypothesis(shop, scope):
    spec, rep = run({"title": "Access control prevents unauthenticated users from viewing Refund Policy", "priority": "P0",
                     "category": "authentication",
                     "steps": [{"action": "goto", "value": "/collections/all"}, {"action": "assert_url", "value": "account"}]},
                    shop, scope)
    assert rep.hypothesis and rep.needs_review and not rep.blocking
    assert rep.priority == "P2" and rep.confidence <= 0.3  # never P0, so never Critical
    assert {"needs-review", "hypothesis"} <= set(spec["tags"])
    assert any("discovery loaded that page publicly" in r for r in rep.review_reasons)


def test_access_claims_on_observed_protected_pages_are_fine(shop, scope):
    # /account redirected to login during discovery (return_url), so it is observed access control.
    _, rep = run({"title": "Protected account pages redirect to login", "category": "security",
                  "steps": [{"action": "goto", "value": "/account"}, {"action": "assert_url", "value": "/account/login"}]},
                 shop, scope)
    assert not rep.hypothesis
    _, rep = run({"title": "Age-restricted catalog requires verification",
                  "steps": [{"action": "goto", "value": "/collections/all"}, {"action": "assert_http_ok"}]}, shop, scope)
    assert rep.hypothesis and "protected" in rep.review_reasons[0]


def test_hidden_content_expected_as_visible_is_a_hypothesis(shop, scope):
    _, rep = run({"title": "Age gate is shown on the home page",
                  "steps": [{"action": "goto", "value": "/"},
                            {"action": "assert_visible", "locator": {"strategy": "text", "value": "Confirm your age"}}]},
                 shop, scope)
    assert rep.hypothesis and "hidden content" in rep.review_reasons[0]


# ---------------- item 7: never-observed text is a soft expectation ----------------
def test_unobserved_expected_text_becomes_a_soft_check(shop, scope):
    spec, rep = run({"title": "Duplicate subscription is reported",
                     "steps": [{"action": "goto", "value": "/"},
                               {"action": "fill", "value": "{{unique.email}}", "description": "Enter an email",
                                "locator": {"strategy": "role", "role": "textbox", "value": "Enter your email"}},
                               {"action": "click", "locator": {"strategy": "role", "role": "button", "value": "Subscribe"}},
                               {"action": "assert_validation_message", "value": "already subscribed"},
                               {"action": "assert_text", "value": "Free shipping"}]}, shop, scope)
    assert spec["steps"][3].get("soft") is True
    assert not spec["steps"][4].get("soft")  # observed on the site, so a hard check
    assert any("never observed" in i for i in rep.inferred_items) and not rep.needs_review


# ---------------- item 9: locators are bound to observed, usable elements ----------------
def test_invented_locator_next_to_a_valid_reference_is_replaced(shop, scope):
    spec, rep = run({"title": "Contact form rejects an invalid email",
                     "steps": [{"action": "goto", "value": "/pages/contact"},
                               {"action": "fill", "value": "x", "locator": {"strategy": "testid", "value": "contact-email",
                                                                            "element_ref": "E-040"},
                                "fallback_locators": [{"strategy": "role", "role": "checkbox", "value": "Out of stock (0)"}]},
                               {"action": "click", "locator": {"strategy": "role", "role": "button", "value": "",
                                                               "element_ref": "E-041"}},
                               {"action": "assert_validation_message"}]}, shop, scope)
    fill, click = spec["steps"][1], spec["steps"][2]
    assert fill["locator"]["strategy"] == "role" and fill["locator"]["value"] == "Email"
    assert [f["value"] for f in fill["fallback_locators"]] == ["#contact-email", "contact-email"]  # AI fallback dropped
    assert click["locator"]["value"] == "Send message"  # an empty role name matches every button
    assert not rep.needs_review


def test_what_the_locator_matches_wins_over_a_stale_reference(shop, scope):
    spec, _ = run({"title": "Open contact page",
                   "steps": [{"action": "goto", "value": "/"},
                             {"action": "click", "locator": {"strategy": "role", "role": "link", "value": "Contact",
                                                             "element_ref": "E-020"}},  # key from an older map
                             {"action": "assert_url", "value": "/pages/contact"}]}, shop, scope)
    assert spec["steps"][1]["locator"]["element_ref"] == "E-003"


def test_unusable_elements_need_review(shop, scope):
    _, rep = run({"title": "Pause the slideshow", "steps": [
        {"action": "goto", "value": "/"},
        {"action": "click", "locator": {"strategy": "role", "role": "button", "value": "Pause slideshow"}},
        {"action": "assert_http_ok"}]}, shop, scope)
    assert rep.needs_review and "not visible to users" in rep.review_reasons[0]
    _, rep = run({"title": "Enter a message", "steps": [
        {"action": "goto", "value": "/collections/all"},
        {"action": "fill", "value": "Hi", "locator": {"strategy": "role", "role": "checkbox", "value": "Out of stock (0)"}},
        {"action": "assert_http_ok"}]}, shop, scope)
    assert rep.needs_review and "fill cannot apply" in rep.review_reasons[0]


def test_footer_field_is_rebound_to_the_page_the_step_runs_on(shop, scope):
    spec, rep = run({"title": "Newsletter on a product page", "steps": [
        {"action": "goto", "value": "/products/novofine-32g"},
        {"action": "fill", "value": "{{unique.email}}", "locator": {"strategy": "css", "value": "input#nl-email",
                                                                    "element_ref": "N1-email"}},
        {"action": "assert_http_ok"}]}, shop, scope)
    assert spec["steps"][1]["locator"]["element_ref"] == "N3-email" and not rep.needs_review
    _, rep = run({"title": "Add to cart from the catalog", "steps": [
        {"action": "goto", "value": "/collections/all"},
        {"action": "click", "locator": {"strategy": "css", "value": "button[name=add]"}},
        {"action": "assert_http_ok"}]}, shop, scope)
    assert rep.needs_review and "not on /collections/all" in rep.review_reasons[0]


def test_step_description_must_match_its_target(shop, scope):
    # TC-0134: 'Click Add to Cart' bound to the AVAILABILITY filter.
    _, rep = run({"title": "Adding a product updates the cart", "steps": [
        {"action": "goto", "value": "/collections/all"},
        {"action": "click", "description": "Click Add to Cart button on product page",
         "locator": {"strategy": "role", "role": "button", "value": "AVAILABILITY"}},
        {"action": "assert_http_ok"}]}, shop, scope)
    assert rep.needs_review and "'Add to Cart' but its locator targets 'AVAILABILITY'" in rep.review_reasons[0]
    # A fill description quoting the typed value is not a target name.
    _, rep = run({"title": "Search for quoted text", "steps": [
        {"action": "goto", "value": "/"},
        {"action": "fill", "value": "it's", "description": "Search for 'it's \"quoted\"'",
         "locator": {"strategy": "role", "role": "textbox", "value": "Enter your email"}},
        {"action": "assert_http_ok"}]}, shop, scope)
    assert not rep.needs_review


# ---------------- items 11, 12, 13b: titles and auth claims must be true ----------------
def test_authenticated_claims_need_credentials_or_a_login(shop, scope):
    steps = [{"action": "goto", "value": "/pages/contact", "description": "Open the contact page as authenticated user"},
             {"action": "assert_http_ok"}]
    _, rep = run({"title": "Contact page for members", "steps": steps}, shop, scope)
    assert rep.needs_review and "signed-in user" in rep.review_reasons[0]
    spec, rep = run({"title": "Contact page for members", "steps": steps}, shop, scope, has_credentials=True)
    assert not rep.needs_review and spec["requires_auth"] is True


def test_requires_auth_is_cleared_for_public_pages_and_credentials_are_reported(shop, scope):
    spec, rep = run({"title": "SEO on contact", "requires_auth": True,
                     "steps": [{"action": "goto", "value": "/pages/contact"}, {"action": "assert_http_ok"}]}, shop, scope)
    assert spec["requires_auth"] is False and any("requires_auth cleared" in i for i in rep.issues)
    _, rep = run({"title": "Login with valid credentials", "steps": [
        {"action": "goto", "value": "/account/login"}, {"action": "fill", "value": "{{credential.username}}"},
        {"action": "assert_http_ok"}]}, shop, scope)
    assert any("reported Blocked" in i for i in rep.issues)


def test_navigation_title_must_match_the_pages_visited(shop, scope):
    # TC-0030: 'between home and product catalog' that starts on a product page and goes home.
    _, rep = run({"title": "Verify navigation between home and product catalog", "steps": [
        {"action": "goto", "value": "/products/novofine-32g"}, {"action": "assert_http_ok"}]}, shop, scope)
    assert rep.needs_review and "never opens it" in rep.review_reasons[0]
    _, rep = run({"title": "Verify navigation between home and product catalog", "steps": [
        {"action": "goto", "value": "/"}, {"action": "click", "locator": {"strategy": "role", "role": "link", "value": "Catalog"}},
        {"action": "assert_url", "value": "/collections/all"}]}, shop, scope)
    assert not rep.needs_review
    # Not a navigation title: adding to cart does not have to open /cart.
    _, rep = run({"title": "Adding a product updates the cart counter", "steps": [
        {"action": "goto", "value": "/products/novofine-32g"},
        {"action": "click", "locator": {"strategy": "role", "role": "button", "value": "Add to cart"}},
        {"action": "assert_http_ok"}]}, shop, scope)
    assert not rep.needs_review


# ---------------- item 8: broken assertions are repaired or rejected ----------------
def test_broken_assertions(shop, scope):
    spec, _ = run({"title": "SEO title", "steps": [
        {"action": "goto", "value": "/"},
        {"action": "assert_attribute", "value": "title=Shop | Smile more", "locator": {"strategy": "title", "value": "Shop | Smile more"}},
        {"action": "assert_attribute", "value": "description", "locator": {"strategy": "css", "value": "meta[name=\"description\"]"}}]},
        shop, scope)
    assert spec["steps"][1]["action"] == "assert_title" and spec["steps"][1]["value"] == "Shop | Smile more"
    assert spec["steps"][2]["value"] == "content"
    _, rep = run({"title": "Empty", "steps": [{"action": "goto", "value": "/"}, {"action": "assert_text", "value": "//"}]},
                 shop, scope)
    assert rep.blocking


# ---------------- item 13a: checks that could never pass, or expect what discovery saw not happen ----------------
def test_value_of_a_form_control_is_asserted_as_a_property(shop, scope):
    spec, _ = run({"title": "Sorting by price", "steps": [
        {"action": "goto", "value": "/collections/all"},
        {"action": "assert_attribute", "value": "value=price-ascending",
         "locator": {"strategy": "role", "role": "combobox", "value": "SORT"}},
        {"action": "assert_attribute", "value": "href=/cart", "locator": {"strategy": "role", "role": "link", "value": "Catalog"}}]},
        shop, scope)
    assert spec["steps"][1]["action"] == "assert_value" and spec["steps"][1]["value"] == "price-ascending"
    assert spec["steps"][2]["action"] == "assert_attribute"  # a link's href really is an attribute


def test_required_message_on_a_field_seen_accepting_empty_is_soft(scope):
    login = {"page_key": "P-1", "route": "/account/login", "url": BASE + "/account/login", "title": "Login",
             "visible_text": "Login", "headings": [], "states": [], "status_code": 200, "page_kinds": ["login"],
             "elements": [{"element_key": "E-1", "element_type": "input", "role": "textbox", "accessible_name": "Email",
                           "field_name": "customer[email]", "input_type": "email", "form_key": "F-1",
                           "validation": {"type": "email"}, "visible": True,
                           "locators": [{"strategy": "role", "role": "textbox", "value": "Email"}]},
                          {"element_key": "E-2", "element_type": "button", "role": "button", "accessible_name": "Sign in",
                           "form_key": "F-1", "visible": True, "locators": [{"strategy": "role", "role": "button", "value": "Sign in"}]}],
             "forms": [{"form_key": "F-1", "validation_observed": [
                 {"name": "customer[email]", "probes": [{"input": "(empty)", "valid": True, "message": ""}]}]}]}
    m = {"pages": [login]}
    spec, rep = validate_test({"title": "Login form requires both fields", "expected_result": "x", "steps": [
        {"action": "goto", "value": "/account/login"},
        {"action": "click", "locator": {"strategy": "role", "role": "button", "value": "Sign in"}},
        {"action": "assert_validation_message", "locator": {"strategy": "role", "role": "textbox", "value": "Email"}}]},
        m, scope, BASE, indexes=build_index(m))
    assert spec["steps"][2]["soft"] is True and any("accepted empty" in i for i in rep.inferred_items)
    # The same field with an invalid value: discovery did see a message for that, so it stays a hard check.
    spec, _ = validate_test({"title": "Login email format", "expected_result": "x", "steps": [
        {"action": "goto", "value": "/account/login"},
        {"action": "fill", "value": "not-an-email", "locator": {"strategy": "role", "role": "textbox", "value": "Email"}},
        {"action": "click", "locator": {"strategy": "role", "role": "button", "value": "Sign in"}},
        {"action": "assert_validation_message", "locator": {"strategy": "role", "role": "textbox", "value": "Email"}}]},
        m, scope, BASE, indexes=build_index(m))
    assert not spec["steps"][3].get("soft")


def test_select_option_description_may_name_the_option(scope):
    sort = {"element_key": "E-1", "element_type": "dropdown", "tag": "select", "role": "combobox", "accessible_name": "Sort",
            "visible": True, "options": [{"value": "created-descending", "label": "Date, new to old"}],
            "locators": [{"strategy": "role", "role": "combobox", "value": "Sort"}]}
    m = {"pages": [{"page_key": "P-1", "route": "/collections/all", "url": BASE + "/collections/all", "title": "Products",
                    "visible_text": "Sort Date, new to old", "headings": [], "states": [], "forms": [], "status_code": 200,
                    "page_kinds": ["catalog"], "elements": [sort]}]}
    steps = [{"action": "goto", "value": "/collections/all"},
             {"action": "select_option", "value": "created-descending", "description": "Select 'Date, new to old'",
              "locator": {"strategy": "role", "role": "combobox", "value": "Sort"}},
             {"action": "assert_value", "value": "created-descending", "locator": {"strategy": "role", "role": "combobox", "value": "Sort"}}]
    _, rep = validate_test({"title": "Sort by date", "expected_result": "x", "steps": steps}, m, scope, BASE, indexes=build_index(m))
    assert not rep.needs_review


def test_stale_reference_is_not_used_when_it_names_another_control(shop, scope):
    # Acceptance run: a control that is no longer recorded carried an element key that now belongs to 'Contact'.
    spec, rep = run({"title": "Stop the carousel", "steps": [
        {"action": "goto", "value": "/"},
        {"action": "click", "locator": {"strategy": "role", "role": "button", "value": "Stop carousel", "element_ref": "E-003"}},
        {"action": "assert_http_ok"}]}, shop, scope)
    assert spec["steps"][1]["locator"]["value"] == "Stop carousel" and spec["steps"][1]["locator"]["element_ref"] is None
    assert rep.needs_review and "never observed" in rep.review_reasons[0]


def test_page_showing_what_the_test_typed_is_a_soft_expectation(shop, scope):
    # TC-0083: search for 'Confirm', then expect the results to contain 'Confirm'.
    spec, rep = run({"title": "Search returns results", "steps": [
        {"action": "goto", "value": "/"},
        {"action": "fill", "value": "Free shipping", "locator": {"strategy": "role", "role": "textbox", "value": "Enter your email"}},
        {"action": "press", "value": "Enter", "locator": {"strategy": "role", "role": "textbox", "value": "Enter your email"}},
        {"action": "assert_text", "value": "Free shipping"}]}, shop, scope)
    assert spec["steps"][3]["soft"] is True and any("value the test entered" in i for i in rep.inferred_items)


def test_after_a_submit_the_last_known_page_binds_the_check(scope):
    # TC-0082: after 'Sign in' the 'Email' check belongs to the login form, not the contact form's 'Email'.
    def field(key, form, name, route):
        return {"element_key": key, "element_type": "input", "role": "textbox", "accessible_name": name, "field_name": f"{form}[email]",
                "input_type": "email", "form_key": form, "validation": {"type": "email"}, "visible": True,
                "locators": [{"strategy": "role", "role": "textbox", "value": name}]}
    contact = {"page_key": "P-1", "route": "/pages/contact", "url": BASE + "/pages/contact", "title": "Contact", "visible_text": "Email",
               "headings": [], "states": [], "status_code": 200, "page_kinds": ["contact"],
               "elements": [field("E-1", "contact", "Email", "/pages/contact")], "forms": [{"form_key": "contact", "validation_observed": []}]}
    login = {"page_key": "P-2", "route": "/account/login", "url": BASE + "/account/login", "title": "Login", "visible_text": "Email",
             "headings": [], "states": [], "status_code": 200, "page_kinds": ["login"],
             "elements": [field("E-2", "customer", "Email", "/account/login"),
                          {"element_key": "E-3", "element_type": "button", "role": "button", "accessible_name": "Sign in",
                           "form_key": "customer", "visible": True, "locators": [{"strategy": "role", "role": "button", "value": "Sign in"}]}],
             "forms": [{"form_key": "customer", "validation_observed": [{"name": "customer[email]",
                                                                         "probes": [{"input": "(empty)", "valid": True, "message": ""}]}]}]}
    m = {"pages": [contact, login]}
    spec, _ = validate_test({"title": "Login form requires both fields", "expected_result": "x", "steps": [
        {"action": "goto", "value": "/account/login"},
        {"action": "click", "locator": {"strategy": "role", "role": "button", "value": "Sign in"}},
        {"action": "assert_validation_message", "locator": {"strategy": "role", "role": "textbox", "value": "EMAIL"}}]},
        m, scope, BASE, indexes=build_index(m))
    assert spec["steps"][2]["locator"]["element_ref"] == "E-2" and spec["steps"][2]["soft"] is True


def test_url_expected_from_a_clicked_links_href_is_soft(shop, scope):
    # TC-0335: 'Search' links to /search, but the theme opens a drawer instead of navigating.
    spec, _ = run({"title": "Navigate to the catalog via 'Catalog'", "steps": [
        {"action": "goto", "value": "/"},
        {"action": "click", "locator": {"strategy": "role", "role": "link", "value": "Catalog"}},
        {"action": "assert_url", "value": "/collections/all"}]}, shop, scope)
    assert spec["steps"][2]["soft"] is True
