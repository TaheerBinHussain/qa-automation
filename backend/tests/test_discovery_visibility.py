"""Discovery records what a visitor can see and use (audit items 6, 9, 10)."""
import asyncio

import pytest

from app.services.discovery.crawler import form_purpose, form_signature, mark_global_forms

PAGE = """<!doctype html><html><head><title>Store</title><style>
  .label-up { text-transform: uppercase; }
  .sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
  .fade { opacity: 0; margin-top: 300px; }
  #cover { position: fixed; top: 0; left: 0; width: 400px; height: 60px; background: #fff; z-index: 10; }
</style></head><body>
<header><div id="cover">Announcement</div><button style="position:absolute;top:10px;left:10px">Under banner</button>
  <div class="sr-only"><button>Pause slideshow</button></div>
</header>
<div id="age-gate" style="display:none" role="dialog"><h2>Confirm your age</h2><button>I am over 18</button></div>
<div class="fade"><h2>Faded heading</h2><button>Faded button</button></div>
<main style="margin-top:80px"><h1>Welcome</h1>
  <form action="/contact#contact_form" id="contact_form">
    <label for="e" class="label-up">Email</label><input id="e" name="contact[email]" type="email">
    <label for="m" class="label-up">Message</label><textarea id="m" name="contact[body]"></textarea>
    <button type="submit">Send message</button>
  </form>
</main>
<footer><form action="/contact#newsletter-footer"><input name="contact[email]" type="email" aria-label="Enter your email">
  <button type="submit">Subscribe</button></form></footer>
</body></html>"""


@pytest.mark.browser
def test_extraction_keeps_only_what_visitors_can_see_and_use():
    from playwright.async_api import async_playwright

    from app.services.discovery.extract import EXTRACT_JS

    async def run():
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            page = await (await b.new_context(viewport={"width": 1366, "height": 768})).new_page()
            await page.set_content(PAGE)
            out = await page.evaluate(EXTRACT_JS)
            await b.close()
            return out

    out = asyncio.run(run())
    headings = [h["text"] for h in out["headings"]]
    assert headings == ["Welcome"]  # the hidden age gate and the transparent block are not content
    assert "Confirm your age" in out["hidden_texts"] and "Faded heading" in out["hidden_texts"]
    assert "Confirm your age" not in out["visible_text"]

    by_name = {e["accessible_name"]: e for e in out["elements"]}
    assert "Pause slideshow" not in by_name or not by_name["Pause slideshow"]["visible"]  # 1 px screen-reader helper
    assert "Faded button" not in by_name and "I am over 18" not in by_name
    # Accessible names come from DOM text, not the upper-cased rendering.
    assert by_name["Email"]["label"] == "Email" and by_name["Message"]["element_type"] == "textarea"
    assert by_name["Under banner"]["covered_by"].startswith("div#cover")
    assert by_name["Send message"]["covered_by"] == ""

    contact, newsletter = out["forms"]
    assert contact["region"] == "main" and newsletter["region"] == "footer"
    assert contact["visible"] and newsletter["visible"]
    assert newsletter["control_signature"] == "contact[email]:email" and newsletter["submit_name"] == "Subscribe"


def _form(action, controls, submit="Subscribe", **kw):
    return {"action": action, "control_signature": controls, "submit_name": submit, "submit_text": submit.upper(), **kw}


def test_form_purpose_comes_from_the_form_not_the_page():
    email = {"input_type": "email", "field_name": "contact[email]", "label": "", "accessible_name": "Enter your email"}
    newsletter = _form("/contact#newsletter-footer", "contact[email]:email", text_excerpt="ENTER YOUR EMAIL SUBSCRIBE")
    assert form_purpose(newsletter, [email]) == "newsletter"  # also when it sits on /cart
    contact = _form("/contact#contact_form", "", "Send message", text_excerpt="NAME EMAIL PHONE MESSAGE")
    fields = [{"input_type": "text", "field_name": "contact[name]"}, email, {"tag": "textarea", "field_name": "contact[body]"}]
    assert form_purpose(contact, fields) == "contact"
    assert form_purpose(_form("/search", "q:search", "Search"), [{"input_type": "search", "field_name": "q"}]) == "search"
    assert form_purpose(_form("/account/login", "", "Sign in", password_fields=1), [email]) == "login"
    # Shopify's login form contains a "Create account" link (acceptance run, 2026-10-03).
    assert form_purpose(_form("/account/login", "", "Sign in", password_fields=1,
                              text_excerpt="EMAIL PASSWORD Forgot password? SIGN IN Create account"), [email]) == "login"
    assert form_purpose(_form("/cart/add", "id:select", "Add to cart"), []) == "add_to_cart"
    assert form_purpose(_form("", "filter.v.availability:checkbox", ""),
                        [{"input_type": "checkbox"}, {"input_type": "checkbox"}]) == "filter"


def test_repeated_forms_are_marked_global_once():
    def page(key, route, forms):
        return {"page_key": key, "route": route, "forms": forms}

    def nl(fk):
        f = _form("/contact#newsletter-footer", "contact[email]:email", form_key=fk, purpose="newsletter", region="footer")
        f["signature"] = form_signature(f)
        return f

    contact = _form("/contact#contact_form", "contact[body]:textarea|contact[email]:email", "Send message", form_key="F-9",
                    purpose="contact")
    contact["signature"] = form_signature(contact)
    pages = [page("P-001", "/", [nl("F-1")]), page("P-002", "/cart", [nl("F-2")]), page("P-003", "/pages/contact", [nl("F-3"), contact]),
             page("P-004", "/blogs/blog", [nl("F-4")])]
    globals_ = mark_global_forms(pages)
    assert len(globals_) == 1
    g = globals_[0]
    assert g["purpose"] == "newsletter" and g["pages"] == 4 and g["first_route"] == "/" and g["form_keys"] == ["F-1", "F-2", "F-3", "F-4"]
    assert all(p["forms"][0]["global_key"] == "G-001" for p in pages)
    assert "global_key" not in contact  # a form on one page is page-specific


def test_locators_do_not_depend_on_prices_or_counts():
    from app.services.discovery.crawler import build_locators, stable_name

    name = ("Add To Cart NovoFine 32G 4mm Pen Needles – 100 Count | Ultra-Thin Insulin Needles Regular price $55.96 "
            "Sale price $49.99 Save 11%")
    assert stable_name(name) == "Add To Cart NovoFine 32G 4mm Pen Needles – 100 Count | Ultra-Thin Insulin Needles"
    assert stable_name("In stock (11)") == "" and stable_name("Cart (1)") == "Cart"
    assert stable_name("Subscribe") == "Subscribe"
    locs = build_locators({"element_type": "link", "role": "link", "accessible_name": name, "text": name,
                           "href": "https://www.zahrun.com/collections/all/products/novofine-32g-4mm", "css": "div > a"})
    assert locs[0] == {"strategy": "css", "value": 'a[href$="/collections/all/products/novofine-32g-4mm"]'}
    assert locs[1]["strategy"] == "role" and "$" not in locs[1]["value"]
    assert not any(l["strategy"] == "text" for l in locs)


def test_global_form_is_tested_where_its_fields_are_visible():
    def page(key, route, fields):
        f = {"form_key": f"F-{key}", "action": "/search", "control_signature": "q:search", "submit_name": "Search",
             "fields": fields, "purpose": "search"}
        f["signature"] = form_signature(f)
        return {"page_key": key, "route": route, "forms": [f]}

    # Acceptance run 2026-10-03: the header search sits in a closed drawer everywhere except /search.
    g = mark_global_forms([page("P-001", "/", []), page("P-002", "/cart", []), page("P-003", "/search", ["E-9"])])[0]
    assert g["first_page"] == "P-003" and g["first_route"] == "/search"


def test_a_long_form_with_a_password_field_is_not_a_login_form():
    """Final round 1 (practice-automation /form-fields/): a feedback form with name, password, drinks, colours, email
    and a message was called the login form, and "Login form requires both fields" passed on it."""
    f = lambda t, n: {"input_type": t, "field_name": n, "tag": "textarea" if t == "textarea" else "input"}  # noqa: E731
    long_form = [f("text", "name"), f("password", "password"), f("checkbox", "drink"), f("radio", "colour"),
                 f("email", "email"), f("textarea", "message")]
    assert form_purpose(_form("/form-fields/", "", "Submit", password_fields=1), long_form) != "login"
    assert form_purpose(_form("/x", "", "Send", password_fields=1), [f("text", "a"), f("text", "b"), f("text", "c"),
                                                                     f("password", "p")]) != "login"
    # A real one: name, password, a remember-me box; also with a one-time code.
    assert form_purpose(_form("/login", "", "Sign in", password_fields=1),
                        [f("text", "username"), f("password", "password"), f("checkbox", "remember")]) == "login"
    assert form_purpose(_form("/login", "", "Sign in", password_fields=1),
                        [f("email", "email"), f("password", "password"), f("text", "code")]) == "login"
