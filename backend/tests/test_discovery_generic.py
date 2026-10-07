"""Part 2: discovery that works on different kinds of sites (crawl control, single-page apps, overlays, safety)."""
from types import SimpleNamespace

from app.services.discovery.crawlcontrol import (
    TrapGuard,
    canonical_url,
    parse_sitemap,
    sitemap_urls_from_robots,
    url_template,
)
from app.services.discovery.crawler import DESTRUCTIVE_PATH_RE, _read_only_query, normalize_url, route_of
from app.services.execution.overlays import OverlayPolicy
from app.services.generation.validator import _path as validator_path


def test_canonical_urls_drop_sessions_and_tracking_but_keep_client_routes():
    assert canonical_url("https://S.com/shop/?utm_source=x&sid=abc&color=red&size=m") == "https://s.com/shop/?color=red&size=m"
    assert canonical_url("https://s.com/cart;jsessionid=XYZ?x=1") == "https://s.com/cart?x=1"
    assert canonical_url("https://s.com/#/settings") == "https://s.com/#/settings"
    assert canonical_url("https://s.com/about#team") == "https://s.com/about"  # an in-page anchor is the same page


def test_templates_fold_slugs_ids_and_dates():
    assert url_template("https://s.com/collections/mugs/products/blue-mug") == "/collections/*/products/*"
    assert url_template("https://s.com/orders/123/items/9") == "/orders/*/items/*"
    assert url_template("https://s.com/2026/10/03/") == "/*/*/*"
    assert url_template("https://s.com/#/projects/42") == "#/projects/*"
    assert url_template("https://s.com/pages/about-us") != url_template("https://s.com/pages/contact")  # distinct pages


def test_a_large_site_is_sampled_per_template_and_counted():
    g = TrapGuard(samples_per_template=3)
    visited = []
    for i in range(5000):
        url = f"https://s.com/products/item-{i}"
        ok, _ = g.admit(url)
        if ok:
            g.visited(url)
            visited.append(url)
    s = g.summary()
    assert len(visited) == 3 and s["pages_found"] == 5000 and s["templates"][0]["found"] == 5000
    assert s["skipped"]["template_sampled"] == 4997


def test_crawl_traps_are_contained():
    g = TrapGuard(samples_per_template=3, max_query_variants=3)
    ok = []
    for day in range(1, 30):
        for q in ("", "?sort=date&view=list", "?sort=title&view=grid", "?view=grid&type=talk"):
            url = f"https://s.com/calendar/2026/10/{day:02d}/{q}"
            if g.admit(url)[0]:
                g.visited(url)
                ok.append(url)
    assert len(ok) <= 6  # three days and three filtered views, not 116 pages
    assert g.admit("https://s.com/a/b/a/b/a/b/a/b") == (False, "path_trap")
    # Single-parameter page identities (WordPress ?p=12) are pages, not filter variants.
    assert all(g.admit(f"https://s.com/?p={i}")[0] for i in range(2))


def test_sitemaps_and_robots():
    urls, kids = parse_sitemap('<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                               '<url><loc>https://s.com/a</loc></url><url><loc> https://s.com/b </loc></url></urlset>')
    assert urls == ["https://s.com/a", "https://s.com/b"] and kids == []
    urls, kids = parse_sitemap('<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><sitemap><loc>https://s.com/'
                               'posts.xml</loc></sitemap></sitemapindex>')
    assert urls == [] and kids == ["https://s.com/posts.xml"]
    assert parse_sitemap("<html>not xml") == ([], [])
    assert sitemap_urls_from_robots("User-agent: *\nSitemap: https://s.com/sm.xml\n") == ["https://s.com/sm.xml"]


def test_single_page_app_routes_are_pages():
    assert normalize_url("https://s.com/#/pricing") == "https://s.com/#/pricing"
    assert normalize_url("https://s.com/#/") == "https://s.com/"  # the app's root route is the home page
    assert normalize_url("https://s.com/faq#shipping") == "https://s.com/faq"
    assert route_of("https://s.com/#/pricing") == "/#/pricing"
    assert validator_path("/#/pricing") == "/#/pricing" and validator_path("https://s.com/#/pricing/") == "/#/pricing"
    assert validator_path("/faq#shipping") == "/faq"


def _req(method, body=""):
    return SimpleNamespace(method=method, post_data=body)


def test_graphql_reads_are_allowed_and_mutations_blocked_during_discovery():
    assert _read_only_query(_req("POST", '{"query": "{ products { id } }"}'))
    assert _read_only_query(_req("POST", '[{"query": "query Q { me { id } }"}]'))
    assert not _read_only_query(_req("POST", '{"query": "mutation { deleteProject(id: 1) }"}'))
    assert not _read_only_query(_req("POST", "name=x&email=y"))


def test_destructive_links_in_several_languages_and_query_actions():
    for path in ("/account/delete", "/konto/löschen/", "/compte/supprimer", "/cuenta/eliminar", "/item?action=delete&id=4",
                 "/list?op=unsubscribe"):
        assert DESTRUCTIVE_PATH_RE.search(path + "?"), path
    assert not DESTRUCTIVE_PATH_RE.search("/blog/how-to-remove-stains-from-mugs?")


def test_overlay_policy_defaults_are_privacy_preserving():
    p = OverlayPolicy.from_settings(None)
    assert p.dismiss and p.cookie_choice == "reject" and not p.confirm_age_gate
    p = OverlayPolicy.from_settings({"cookie_choice": "ACCEPT", "confirm_age_gate": True, "click_selectors": ["#x"] * 20})
    assert p.cookie_choice == "accept" and p.confirm_age_gate and len(p.click_selectors) == 10


# ---------------- found by the pilot (RUN-2026-000029, the-internet) ----------------
def test_trailing_slashes_are_kept_because_servers_route_them_differently():
    """/add_remove_elements/ works on the-internet; /add_remove_elements is a 404 (7 false defects)."""
    assert normalize_url("https://x.test/add_remove_elements/") == "https://x.test/add_remove_elements/"
    assert canonical_url("https://x.test/add_remove_elements/") == "https://x.test/add_remove_elements/"
    assert normalize_url("https://x.test/") == "https://x.test/"


def test_links_and_images_are_audited_on_every_page_template():
    from app.services.generation.heuristic import audit_kind, generate_heuristic

    pages = [{"page_key": f"P{i}", "route": f"/example-{i}", "url": f"https://x.test/example-{i}", "title": f"Example {i}",
              "page_kinds": ["content"], "elements": [], "forms": [], "headings": [], "states": []} for i in range(20)]
    pages.append({**pages[0], "page_key": "P99", "route": "/gone", "url": "https://x.test/gone", "status_code": 404})
    tests = generate_heuristic({"pages": pages}, has_credentials=False)
    linked = {t["target_url"] for t in tests if audit_kind(t) == "links"}
    assert len(linked) == 20 and "/gone" not in linked  # not only the first 8 key pages; error pages excluded


def test_a_page_discovery_never_found_needs_a_person():
    import json

    from app.services.generation.validator import build_index, validate_test
    from app.services.scope import Scope

    m = {"pages": [{"page_key": "P1", "route": "/", "url": "https://x.test/", "elements": [], "forms": [], "states": [],
                    "page_kinds": ["home"], "visible_text": "Welcome"},
                   {"page_key": "P2", "route": "/products/blue", "url": "https://x.test/products/blue", "elements": [],
                    "forms": [], "states": [], "page_kinds": ["catalog"], "visible_text": "Blue"}]}
    s = Scope(allowed_domains=["x.test"])
    s._resolved_ok.add("x.test")

    def run(route, category="functional"):
        spec = {"title": "t", "expected_result": "x", "category": category, "steps": [{"action": "goto", "value": route},
                                                                                       {"action": "assert_http_ok"}]}
        return validate_test(json.loads(json.dumps(spec)), m, s, "https://x.test", indexes=build_index(m))[0]
    assert "needs-review" in run("/contact")["tags"]  # an AI's guess
    assert "needs-review" not in run("/products/red")["tags"]  # same template as an observed page
    assert "needs-review" not in run("/qa-nonexistent-page-404", "error_handling")["tags"]


def test_file_uploads_are_data_creation():
    from app.services.execution.safety import CREATES_DATA, classify_test

    steps = [{"action": "goto", "value": "/upload"}, {"action": "upload_file", "value": "sample.txt"},
             {"action": "click", "description": "Upload"}]
    assert CREATES_DATA in classify_test(steps)


def test_cause_labels_are_plain_and_errors_win_over_the_audit_that_saw_them():
    from app.services.reports.summary import defect_causes

    row = {"bucket": "application_defect", "test_id": "x", "url": "https://x.test/a/", "audit": {"type": "images", "broken": []},
           "error_message": "HTTP error observed: main document returned HTTP 404"}
    assert defect_causes(row) == [("http|document /a/ 404", "Page /a/ answers HTTP 404")]
    perf = {"bucket": "application_defect", "test_id": "y",
            "audit": {"type": "performance", "over_budget": [{"metric": "dcl_ms", "value": 3573, "budget": 2500}]}}
    assert defect_causes(perf)[0][1] == "DOM ready: 3573 ms (budget 2500 ms)"
    from app.services.generation.heuristic import _name
    assert _name({"element_key": "E-0082", "element_type": "select", "css": "select:nth-of-type(1)"}) == "the dropdown"


def test_pages_that_share_one_title_still_get_their_own_checks():
    """the-internet titles every page "The Internet": 28 of 30 link checks were dropped as duplicates (RUN-30)."""
    from app.services.generation.heuristic import audit_kind, generate_heuristic
    from app.services.generation.validator import build_index, dedupe, validate_test
    from app.services.scope import Scope

    names = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel", "india", "juliet", "kilo", "lima"]
    pages = [{"page_key": f"P{i}", "route": f"/{n}", "url": f"https://x.test/{n}", "title": "The Site",
              "page_kinds": ["content"], "elements": [], "forms": [], "headings": [], "states": []} for i, n in enumerate(names)]
    m = {"pages": pages}
    s = Scope(allowed_domains=["x.test"])
    s._resolved_ok.add("x.test")
    idx = build_index(m)
    reps = [(str(i), validate_test(t, m, s, "https://x.test", indexes=idx)[1])
            for i, t in enumerate(generate_heuristic(m, has_credentials=False))]
    kept = [i for i, _ in reps if i not in dedupe(reps)]
    tests = generate_heuristic(m, has_credentials=False)
    assert sum(audit_kind(tests[int(i)]) == "links" for i in kept) == 12
    assert "No broken links: The Site (/delta)" in {t["title"] for t in tests}


def test_pages_linking_to_a_page_discovery_found_broken_are_checked_first():
    from app.services.generation.heuristic import audit_kind, generate_heuristic

    names = [f"page-{chr(97 + i)}{chr(97 + j)}" for i in range(9) for j in range(9)]  # 81 distinct templates
    pages = [{"page_key": f"P{i}", "route": f"/{n}", "url": f"https://x.test/{n}", "title": n, "page_kinds": ["content"],
              "elements": [], "forms": [], "headings": [], "states": [], "links": []} for i, n in enumerate(names)]
    pages[-1]["links"] = [{"href": "https://x.test/users/1", "text": "View profile", "internal": True}]
    pages.append({**pages[0], "page_key": "PX", "route": "/users/1", "url": "https://x.test/users/1", "status_code": 404,
                  "links": []})
    linked = [t["target_url"] for t in generate_heuristic({"pages": pages}, has_credentials=False, max_tests=500)
              if audit_kind(t) == "links"]
    assert linked[0] == f"/{names[-1]}" and len(linked) == 60


# ---------------------------------------------------------------- found by the pilot (RUN-2026-000031, saucedemo)
def test_static_files_from_other_hosts_load_but_nothing_else_is_sent():
    from app.services.scope import Scope

    s = Scope(allowed_domains=["shop.test"], allow_private=True)
    assert s.is_request_allowed("http://127.0.0.2/font.woff2", "font", "GET")
    assert s.is_request_allowed("http://127.0.0.2/ui.js", "script", "GET")
    assert not s.is_request_allowed("http://127.0.0.2/api/events", "fetch", "GET")  # data requests stay blocked
    assert not s.is_request_allowed("http://127.0.0.2/upload", "image", "POST")
    assert not s.is_request_allowed("http://127.0.0.2/page", "document", "GET")  # never a page visit
    assert not s.is_request_allowed("https://www.googletagmanager.com/gtm.js", "script", "GET")  # trackers stay blocked
    assert s.auto_allowed == {"127.0.0.2": 2}
    off = Scope(allowed_domains=["shop.test"], allow_private=True, allow_static_assets=False)
    assert not off.is_request_allowed("http://127.0.0.2/font.woff2", "font", "GET")


def test_errors_after_a_script_the_platform_blocked_do_not_count():
    """RUN-2026-000030: "tinymce is not defined" because the platform blocked the TinyMCE CDN."""
    from app.services.execution.browser import PageTelemetry
    from app.services.execution.origin import OriginClassifier

    t = PageTelemetry(classifier=OriginClassifier("https://x.test/"))
    t.console.append({"type": "pageerror", "text": "tinymce is not defined", "t_ms": 5, "page": "https://x.test/tinymce",
                      "stack": "at init (https://x.test/tinymce:9:3)"})
    t.console.append({"type": "pageerror", "text": "boom", "t_ms": 6, "page": "https://x.test/other",
                      "stack": "at f (https://x.test/app.js:1:1)"})
    t.blocked_scripts.append({"url": "https://cdn.tiny.cloud/tinymce.min.js", "page": "https://x.test/tinymce"})
    assert [c["text"] for c in t.console_errors()] == ["boom"]
    assert any(o.get("cause") for o in t.observations())


def test_titles_must_match_what_the_steps_check():
    from app.services.generation.validator import ValidationReport, _check_claims

    def run(title, steps):
        spec, rep = {"title": title, "steps": steps}, ValidationReport()
        _check_claims(spec, steps, rep)
        return spec, rep

    go = {"action": "goto", "value": "/p"}
    spec, rep = run("Verify links on Disappearing Elements page", [go, {"action": "assert_visible", "description": "About"}])
    assert spec["steps"][-1]["action"] == "audit_links"
    spec, rep = run("Verify broken images handling", [go, {"action": "assert_text", "value": "Broken Images"}])
    assert spec["steps"][-1]["action"] == "audit_images"
    spec, rep = run("Page 'Broken Images' loads without errors", [go, {"action": "assert_http_ok"}])
    assert len(spec["steps"]) == 2 and spec["title"].startswith("Page")  # a page name is not a claim
    spec, rep = run("Verify checkbox form submission", [go, {"action": "check"}, {"action": "assert_checked"}])
    assert rep.needs_review
    spec, rep = run("Submit form F-004 on /upload with valid data",
                    [go, {"action": "click", "description": "Submit the form"}, {"action": "assert_http_ok"}])
    assert spec["title"].endswith("no errors (outcome not checked)")
    steps = [go, {"action": "uncheck"}, {"action": "assert_disabled", "description": "Verify the first checkbox is unchecked"}]
    run("Verify checkbox state change", steps)
    assert steps[-1]["action"] == "assert_unchecked"
    _, rep = run("Verify broken image links", [go, {"action": "assert_http_ok", "description": "asdf.jpg returns a 404 error"},
                                               {"action": "audit_images"}])
    assert rep.needs_review
    _, rep = run("Verify images", [go, {"action": "assert_http_ok", "description": "Verify there are no broken image links"},
                                   {"action": "audit_images"}])
    assert not rep.needs_review  # "no broken ..." is what assert_http_ok checks (Pilot 2, the-internet TC-0020)
    spec, rep = run("Verify input field for adding todos is visible and functional",
                    [go, {"action": "assert_visible", "description": "The input is shown"}])
    assert spec["title"].endswith("shown (behaviour not checked)")  # nothing was typed (release bar: TodoMVC)
    _, rep = run("Verify link navigation", [go, {"action": "click"}, {"action": "assert_url", "value": "Elemental Selenium"}])
    assert rep.needs_review
    mail = {"strategy": "text", "value": "info@x.test"}  # release bar round 2, site 2 (CURA)
    spec, _ = run("Verify email format validation", [go, {"action": "assert_attribute", "locator": mail,
                                                          "value": "href=mailto:info@x.test"}])
    assert spec["title"].endswith("shown (behaviour not checked)")
    spec, _ = run("Verify email link functionality", [go, {"action": "click", "locator": mail},
                                                      {"action": "assert_attribute", "locator": mail,
                                                       "value": "href=mailto:info@x.test"}])
    assert spec["title"].endswith("shown (behaviour not checked)")
    spec, _ = run("Verify menu works", [go, {"action": "click", "locator": {"strategy": "css", "value": "#toggle"}},
                                        {"action": "assert_visible", "locator": {"strategy": "text", "value": "Home"}}])
    assert spec["title"] == "Verify menu works"  # a check of what the click revealed stays as it is


def test_pages_served_with_404_that_the_app_shows_are_one_low_finding():
    from app.services.discovery.crawlcontrol import is_error_page
    from app.services.reports.summary import defect_causes, distinct_causes

    assert not is_error_page({"status_code": 404, "app_rendered": True}) and is_error_page({"status_code": 404})
    msg = "HTTP error observed: the page answers HTTP 404 when opened directly, although the app shows it"
    rows = [{"bucket": "application_defect", "test_id": f"T{i}", "url": f"https://x.test/{p}", "error_message": msg,
             "priority": "P1", "severity": "High"} for i, p in enumerate(["cart.html", "inventory.html"])]
    assert len({k for r in rows for k, _ in defect_causes(r)}) == 1
    assert list(distinct_causes(rows).values())[0]["severity"] == "Low"


# ---------------- found by the pilot (Pilot 2, the-internet RUN-2026-000032) ----------------
def test_a_dead_page_gets_no_regression_test_of_its_own():
    from app.services.generation.heuristic import generate_heuristic

    pages = [{"page_key": "P1", "route": "/menu", "url": "https://x.test/menu", "title": "Menu", "page_kinds": ["content"],
              "elements": [], "forms": [], "headings": [], "states": [],
              "links": [{"href": "https://x.test/about/", "internal": True}]},
             {"page_key": "P2", "route": "/about/", "url": "https://x.test/about/", "title": "Not Found", "status_code": 404,
              "page_kinds": ["content"], "elements": [], "forms": [], "headings": [], "states": [], "links": [],
              "network_errors": [{"url": "https://x.test/about/", "status": 404}]}]
    titles = [t["title"] for t in generate_heuristic({"pages": pages}, has_credentials=False)]
    assert not any("/about/" in t for t in titles) and "No broken links: Menu" in titles


def test_audits_give_no_verdict_on_a_server_error_page_and_dead_anchors_are_low():
    """Pilot 2 RUN-33: accessibility scans judged Heroku's 503 page ("frame has no title", "no lang") as Critical."""
    import asyncio
    from types import SimpleNamespace

    import pytest

    from app.services.execution.actions import StepFailure, _run_audit
    from app.services.reports.summary import distinct_causes

    ctx = SimpleNamespace(page=None, telemetry=SimpleNamespace(last_document_status=503, wait_for_quiet=lambda *a, **k: _done()))
    with pytest.raises(StepFailure) as e:
        asyncio.run(_run_audit(ctx, "audit_accessibility", "serious"))
    assert e.value.kind == "environment"
    row = {"bucket": "application_defect", "test_id": "T", "priority": "P1", "severity": "High",
           "audit": {"type": "links", "missing_anchors": [{"href": "#edit"}]}}
    assert list(distinct_causes([row]).values())[0]["severity"] == "Low"


async def _done():
    return True


def test_a_page_named_in_the_title_counts_by_its_kind_or_address_and_quoted_names_are_not_pages():
    """Pilot 2 saucedemo: "'Open Menu → Dynamic Catalog' shows ..." and a test opening /dynamic-catalog-spinner.html
    were held for "never opens the catalog page"."""
    from app.services.generation.validator import ValidationReport, _check_title_matches_steps, build_index

    m = {"pages": [{"page_key": "P1", "route": "/inventory.html", "url": "https://x.test/inventory.html",
                    "page_kinds": ["catalog"], "elements": [], "forms": [], "states": []}]}
    idx = build_index(m)
    for title, visited in [("'Open Menu → Dynamic Catalog' shows 'Lazy Load'", ["/cart.html"]),
                           ("Verify navigation to cart from dynamic catalog", ["/dynamic-catalog-spinner.html", "/cart.html"]),
                           ("Navigate from the catalog to the cart", ["/inventory.html", "/cart.html"])]:
        rep = ValidationReport()
        _check_title_matches_steps({"title": title}, visited, idx, rep)
        assert not rep.needs_review, title
    rep = ValidationReport()
    _check_title_matches_steps({"title": "Navigate from home to the catalog"}, ["/"], idx, rep)
    assert rep.needs_review


def test_pages_reach_their_own_sister_hosts_but_never_other_sites():
    """Pilot 3 Toolshop: its pages load all data from api-with-bugs.<site>; with only the target host allowed they were
    empty and the login (which posts to the API host) failed."""
    from app.services.scope import Scope

    s = Scope(allowed_domains=["with-bugs.example.com"], allow_private=True, allow_static_assets=False)
    s._resolved_ok.update({"api-with-bugs.example.com"})
    assert s.is_request_allowed("https://api-with-bugs.example.com/products", "fetch", "GET")
    assert s.is_request_allowed("https://api-with-bugs.example.com/users/login", "xhr", "POST")
    assert not s.is_request_allowed("https://api-with-bugs.example.com/", "document", "GET")  # never a page visit
    assert not s.is_request_allowed("https://api.other.test/x", "fetch", "GET")
    off = Scope(allowed_domains=["with-bugs.example.com"], allow_private=True, allow_site_family=False,
                allow_static_assets=False)
    assert not off.is_request_allowed("https://api-with-bugs.example.com/products", "fetch", "GET")


def test_a_goto_to_a_hash_route_runs_on_that_page():
    """Pilot 3 Toolshop: 23 tests held because '/#/contact' was read as '/' ("observed on /#/contact, not on /")."""
    import json

    from app.services.generation.validator import build_index, validate_test
    from app.services.scope import Scope

    field = {"element_key": "E1", "element_type": "input", "tag": "input", "role": "textbox", "accessible_name": "Email address",
             "label": "Email address", "test_id": "", "placeholder": "", "input_type": "email", "field_name": "email",
             "css": "#email", "xpath": "", "text": "", "validation": {}, "options": [], "form_key": "", "href": "",
             "is_destructive": False, "visible": True, "locators": [{"strategy": "css", "value": "#email"}]}
    m = {"pages": [{"page_key": "P1", "route": "/", "url": "https://x.test/", "elements": [], "forms": [], "states": [],
                    "page_kinds": ["home"], "visible_text": "Home"},
                   {"page_key": "P2", "route": "/#/contact", "url": "https://x.test/#/contact", "elements": [field],
                    "forms": [], "states": [], "page_kinds": ["contact"], "visible_text": "Contact"}]}
    s = Scope(allowed_domains=["x.test"])
    s._resolved_ok.add("x.test")
    spec = {"title": "Email format on contact form", "expected_result": "x", "category": "validation",
            "steps": [{"action": "goto", "value": "https://x.test/#/contact"},
                      {"action": "fill", "value": "not-an-email", "locator": {"strategy": "css", "value": "#email"}},
                      {"action": "assert_validation_message"}]}
    spec, rep = validate_test(json.loads(json.dumps(spec)), m, s, "https://x.test", indexes=build_index(m))
    assert not any("not on /" in i for i in rep.issues), rep.issues


def test_a_shop_without_product_schema_is_still_a_shop():
    from app.services.discovery.sitekind import site_profile

    page = {"route": "/#/product/1", "page_kinds": ["catalog"], "forms": [],
            "signals": {"prices": 1, "qty_inputs": 0, "jsonld_types": [], "og_type": "", "lang": "en"},
            "elements": [{"element_type": "button", "accessible_name": "Add to cart", "text": "Add to cart", "visible": True}]}
    assert site_profile([page])["has_store"]


def test_prices_in_plain_text_and_a_store_kind_mean_a_shop():
    """Pilot 3 automationexercise: prices as plain text ("Rs. 500") and a store-kind site with has_store False."""
    from app.services.discovery.sitekind import site_profile

    page = {"route": "/products", "page_kinds": ["catalog"], "forms": [], "visible_text": "Blue Top Rs. 500 Add to cart",
            "signals": {"prices": 0, "qty_inputs": 0, "jsonld_types": [], "og_type": "", "lang": "en"},
            "elements": [{"element_type": "link", "accessible_name": "Add to cart", "text": "Add to cart", "visible": True}]}
    assert site_profile([page])["has_store"]
