"""Part 4: test generation that does not assume an online store or English."""
from app.services.discovery.sitekind import assumes_store, site_profile
from app.services.generation.generator import PAGE_BUDGET, compact_page
from app.services.generation.validator import _words, title_key
from app.services.llm.prompts import TEST_GENERATION


def page(kinds=(), **signals):
    return {"page_kinds": list(kinds), "signals": signals, "forms": []}


def test_site_kind_from_structure_not_words():
    store = [page(["catalog"], jsonld_types=["Product"], prices=3, qty_inputs=1, lang="de"), page(["home"], lang="de")]
    assert site_profile(store)["kind"] == "store" and site_profile(store)["has_store"]
    blog = [page(["content"], jsonld_types=["BlogPosting"], articles=1, times=1, rss=True, lang="ar", dir="rtl")] * 3
    p = site_profile(blog)
    assert p["kind"] == "content" and not p["has_store"] and p["language"] == "ar" and p["direction"] == "rtl"
    docs = [page(["content"], code_blocks=6, nav_links=80)] * 2
    assert site_profile(docs)["kind"] == "docs"
    app = [{**page(["dashboard"]), "requires_auth": True}, page(["login"], password_fields=1)]
    assert site_profile(app)["kind"] == "webapp"
    brochure = [page(["home"]), page(["content"])]
    assert site_profile(brochure)["kind"] == "marketing"


def test_store_tests_are_flagged_on_sites_without_a_shop():
    assert assumes_store({"title": "Add a product to the cart and checkout", "steps": []})
    assert not assumes_store({"title": "Read the latest article", "steps": [{"description": "Open the archive"}]})


def test_validator_flags_store_assumptions(monkeypatch):
    from app.services.generation.validator import validate_test
    from app.services.scope import Scope

    s = Scope(allowed_domains=["blog.test"])
    s._resolved_ok.add("blog.test")
    app_map = {"pages": [{"page_key": "P1", "route": "/", "url": "https://blog.test/", "elements": [], "forms": [],
                          "page_kinds": ["home"], "states": [], "visible_text": "Notes"}],
               "site": {"kind": "content", "has_store": False}}
    spec, rep = validate_test({"title": "Add an item to the cart", "expected_result": "x", "category": "functional",
                               "steps": [{"action": "goto", "value": "/"}, {"action": "assert_http_ok"}]},
                              app_map, s, "https://blog.test", has_credentials=False)
    assert "needs-review" in spec["tags"] and any("Assumes an online store" in i for i in rep.issues)


def test_titles_and_words_in_any_script():
    assert title_key("Page 'القائمة' loads without errors") != title_key("Page 'من نحن' loads without errors")
    assert title_key("Seite 'Über uns' lädt") != title_key("Seite 'Kontakt' lädt")
    assert {"إرسال", "الطلب"} <= _words("Click إرسال الطلب")
    assert {"提交", "订单"} <= _words("点击提交订单")
    assert title_key("Page 'About' loads without errors") == title_key("page about loads without errors")


def test_very_large_pages_stay_within_the_ai_budget():
    p = {"page_key": "P-1", "route": "/", "forms": [], "states": [],
         "elements": [{"element_key": f"E{i}", "element_type": "link", "accessible_name": f"Item {i}",
                       "locators": [{"strategy": "role", "role": "link", "value": f"Item {i}"}], "visible": True}
                      for i in range(3000)], "visible_text": "word " * 50000}
    v = compact_page(p)
    assert len(v["elements"]) == PAGE_BUDGET["elements"] and len(v["text"]) <= PAGE_BUDGET["text"]
    assert v["truncated"]["elements"] == f"showing {PAGE_BUDGET['elements']} of 3000"


def test_prompt_handles_kind_language_and_direction():
    sys = TEST_GENERATION.system
    assert "application.site" in sys and 'features include "products" or "cart"' in sys
    assert "right-to-left" in sys and "in the site's own" in sys and "assert_validation_message and NO value" in sys


def test_search_term_in_any_script():
    from app.services.generation.heuristic import _Builder

    def link(name, href):
        return {"element_key": "E1", "element_type": "link", "accessible_name": name, "href": href, "visible": True,
                "locators": [{"strategy": "role", "role": "link", "value": name}]}
    for name, expected in (("قهوة عربية", "قهوة"), ("Холодный кофе", "Холодный"), ("抹茶ラテ", "抹茶ラテ"), ("茶", "test")):
        b = _Builder({"pages": [{"page_key": "P1", "route": "/menu", "page_kinds": ["catalog"], "elements": [
            link(name, "https://x.test/products/1")], "forms": [], "headings": []}]}, False)
        assert b._search_term() == expected
