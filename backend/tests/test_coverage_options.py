"""Part 6: coverage options per project, reported honestly."""
from types import SimpleNamespace

from app.api.routes.runs import coverage_profiles
from app.services.reports.builder import coverage_notes
from app.workers.handlers import run_profiles

ENV = SimpleNamespace(browser="chromium", viewport_width=1366, viewport_height=768)


def test_one_combination_keeps_the_single_default_profile():
    assert coverage_profiles({}, ENV) == []
    assert run_profiles({"browser": "chromium", "viewport_tuple": [1366, 768]}) == [
        {"key": "", "browser": "chromium", "viewport": [1366, 768], "label": "chromium 1366x768"}]


def test_browsers_times_screen_sizes():
    s = {"coverage": {"browsers": ["chromium", "firefox"], "viewports": [{"name": "desktop", "width": 1366, "height": 768},
                                                                         {"name": "phone", "width": 375, "height": 812}]}}
    keys = [p["key"] for p in coverage_profiles(s, ENV)]
    assert keys == ["chromium-1366x768", "chromium-375x812", "firefox-1366x768", "firefox-375x812"]


def test_whatever_is_not_selected_is_listed_as_not_tested():
    cfg = {"browser": "chromium", "viewport": "1366x768", "coverage": {"audits": {"performance": False, "seo": False},
                                                                       "accessibility_scope": "key_pages"}}
    notes = " ".join(coverage_notes(cfg, []))
    assert "Firefox" in notes and "WebKit" in notes and "Phone screen size" in notes
    assert "Performance budget" in notes and "SEO and metadata" in notes and "key pages only" in notes
    cfg = {"profiles": [{"browser": "firefox", "viewport": [375, 812], "label": "Firefox phone 375x812"}],
           "coverage": {"accessibility_scope": "per_template"}}
    notes = " ".join(coverage_notes(cfg, []))
    assert "Phone screen size" not in notes and "Chromium" in notes and "key pages only" not in notes


def test_deselected_audits_are_not_generated_and_scans_cover_each_template():
    from app.services.generation.heuristic import audit_kind, generate_heuristic

    def pg(i, route, title):
        return {"page_key": f"P{i}", "route": route, "url": "https://s.test" + route, "title": title, "page_kinds": ["content"],
                "elements": [], "forms": [], "headings": [], "states": []}
    pages = [pg(1, "/", "Home")] + [pg(i, f"/blog/post-{i}", f"Post {i}") for i in range(2, 12)] + \
        [pg(20 + i, f"/page-{i}", f"Page {i}") for i in range(9)]
    tests = generate_heuristic({"pages": pages}, has_credentials=False,
                               coverage={"audits": {"performance": False}, "accessibility_scope": "per_template"})
    kinds = [audit_kind(t) for t in tests]
    assert "performance" not in kinds
    scanned = {t["target_url"] for t in tests if audit_kind(t) == "accessibility"}
    assert sum(r.startswith("/blog/") for r in scanned) == 1 and {f"/page-{i}" for i in range(9)} <= scanned
