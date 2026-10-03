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
    assert canonical_url("https://S.com/shop/?utm_source=x&sid=abc&color=red&size=m") == "https://s.com/shop?color=red&size=m"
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
