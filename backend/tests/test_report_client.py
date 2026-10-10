"""Client-ready report (review of qa-report-RUN-2026-000027): correct fix texts, honest counts and wording, one
cause = one finding = one severity = one recommendation, and a client mode without internal details."""
from types import SimpleNamespace

from app.services.analysis.coverage import coverage_gaps, page_template
from app.services.reports.builder import client_reason, developer_recommendations, methodology, page_coverage
from app.services.reports.insights import axe_rule, build_insights, fix_guidance, seo_fix
from app.services.reports.summary import annotate, clip

SITE = "https://www.zahrun.com"


def violation(rule, target, count=1, impact="serious"):
    return {"id": rule, "impact": impact, "help": rule, "count": count, "tags": ["wcag2a"],
            "samples": [{"target": target}], "helpUrl": f"https://dequeuniversity.com/rules/axe/4.10/{rule}"}


def a11y_row(test_id, page, priority, violations):
    return {"test_id": test_id, "title": f"Accessibility scan {page}", "category": "accessibility", "priority": priority,
            "status": "FAILED", "error_type": "Quality", "url": SITE + page, "target_url": page, "risk": "",
            "audit": {"type": "accessibility", "violations": violations}, "check_failures": [], "step_log": [],
            "ai": {"bucket": "application_defect"}, "error_message": "violations", "verification": {"independent": "agreed"}}


def seo_row(test_id, page):
    return {"test_id": test_id, "title": f"SEO {page}", "category": "seo", "priority": "P3", "status": "FAILED",
            "error_type": "Quality", "url": SITE + page, "target_url": page, "risk": "",
            "audit": {"type": "seo", "required_issues": ["No <h1> heading"]}, "check_failures": [], "step_log": [],
            "ai": {"bucket": "application_defect"}, "error_message": "No <h1> heading", "verification": {"independent": "agreed"}}


def run27_rows():
    header = [violation("link-name", 'a[rel="nofollow"]'), violation("color-contrast", ".announcement-text", 6)]
    rows = [a11y_row("TC-0277", "/", "P1", header)] + \
        [a11y_row(f"TC-02{90 + i}", p, "P2", header) for i, p in enumerate(["/collections/all", "/pages/contact", "/pages/faqs"])] + \
        [a11y_row("TC-0298", "/pages/about-us", "P2", header + [violation("image-alt", 'img[width="2400"]', impact="critical")])] + \
        [seo_row(f"TC-034{5 + i}", p) for i, p in enumerate(["/pages/contact", "/pages/about-us", "/pages/faqs"])] + \
        [{"test_id": "TC-0341", "title": "Repeated newsletter signup", "category": "validation", "priority": "P2",
          "status": "SKIPPED", "error_type": "", "url": "", "target_url": "/", "risk": "", "audit": {},
          "check_failures": [], "step_log": [], "ai": None, "error_message": ""}]
    return annotate(rows)


# ---- 1: fix texts put things where they belong
def test_h1_goes_in_the_body_and_head_items_in_the_head():
    assert "page body" in seo_fix("No <h1> heading") and "<head>" not in seo_fix("No <h1> heading")
    assert "<head>" in seo_fix("Missing meta description") and "<html>" in seo_fix("Missing lang attribute on <html>")
    tips = fix_guidance({"type": "seo", "required_issues": ["No <h1> heading"], "recommendations": []}, "seo", "Quality")
    assert tips == [seo_fix("No <h1> heading")]


# ---- 2: tested pages never exceed discovered pages
def test_page_counts_are_bounded_by_discovery():
    app_map = {"pages": [{"route": "/"}, {"route": "/collections/all"}, {"route": "/collections/4mm"},
                         {"route": "/collections/x/products/a"}, {"route": "/collections/x/products/b"}]}
    rows = [{"url": SITE + "/", "bucket": "passed"}, {"url": SITE + "/collections/all?sort_by=price-ascending", "bucket": "passed"},
            {"url": SITE + "/search?q=pen", "bucket": "passed"}, {"url": SITE + "/collections/x/products/a", "bucket": "passed"},
            {"url": "", "target_url": "/collections/4mm", "bucket": "skipped"}]
    pc = page_coverage(rows, app_map)
    assert pc["tested"] <= pc["discovered"] and pc["tested"] == 3 and pc["other_addresses"] == ["/search"]
    assert pc["untested_same_template"] == 2  # /collections/4mm and product b share tested templates
    assert page_template("/collections/x/products/a") == "/collections/*/products/*"


# ---- 3: a global form tested once is covered
def test_global_form_counts_once_and_is_covered_when_tested_once():
    def page(key, route, form_key):
        return {"page_key": key, "route": route, "page_kinds": ["content"],
                "forms": [{"form_key": form_key, "global_key": "G-1", "purpose": "newsletter", "fields": [f"E-{form_key}"]}]}

    app_map = {"pages": [page("P1", "/", "F-001"), page("P2", "/pages/faqs", "F-002"), page("P3", "/pages/contact", "F-003")]}
    tested = [{"id": "t1", "category": c, "target_url": "/", "source": {},
               "steps": [{"action": "fill", "locator": {"element_ref": "E-F-001"}}]} for c in ("functional",)]
    tested.append({"id": "t2", "category": "navigation", "target_url": "/pages/faqs", "source": {}, "steps": []})
    tested.append({"id": "t3", "category": "navigation", "target_url": "/pages/contact", "source": {}, "steps": []})
    gaps = coverage_gaps(app_map, tested)
    assert not any("newsletter" in g or "F-00" in g for g in gaps)
    gaps = coverage_gaps(app_map, tested[1:])  # nobody exercised it: one gap, not one per page
    assert sum("newsletter" in g for g in gaps) == 1 and any("on 3 page(s)" in g for g in gaps)


# ---- 5-8: one cause, one finding, one severity, all pages, impact per rule
def test_one_finding_per_cause_with_all_pages_and_one_severity():
    rows = run27_rows()
    ins = build_insights(rows)
    by = {f["headline"]: f for f in ins["key_findings"]}
    contrast = by[axe_rule({"id": "color-contrast"})[0]]
    assert len(contrast["pages"]) == 5 and contrast["severity"] == "High"  # High on the home page -> High everywhere
    assert {r["severity"] for r in rows if r["test_id"].startswith("TC-02")} == {"High"}
    assert by[axe_rule({"id": "image-alt"})[0]]["severity"] == "Medium"  # only on a P2 page
    assert "low vision" in contrast["what_it_means"] and "cannot use the page" not in contrast["what_it_means"]
    assert len(ins["key_findings"]) == len({k for r in rows for k, _ in __import__(
        "app.services.reports.summary", fromlist=["x"]).defect_causes(r)})
    recs = developer_recommendations(ins["key_findings"], [], rows)
    contrast_recs = [r for r in recs if "contrast" in r["title"]]
    assert len(contrast_recs) == 1 and len(contrast_recs[0]["pages"]) == 5 and contrast_recs[0]["priority"] == "high"


# ---- 10: tone follows severity
def test_assessment_tone_matches_severities():
    rows = run27_rows()
    text = build_insights(rows)["assessment"]
    assert "1 SEO issue on 3 pages (Low: minor)" in text
    for word in ("significant", "considerable", "serious"):
        assert word not in text.lower()


# ---- 9: methodology describes this run
def test_methodology_states_what_happened():
    run = SimpleNamespace(config={"safety": {"environment_type": "production", "skipped": 8}})
    tests = [SimpleNamespace(origin="heuristic", approval_mode="bulk", approved_at=1)] * 3
    rules_only = {"a": SimpleNamespace(provider="rules")}
    text = " ".join(methodology(run, [{}] * 3, tests, [1, 2, 3], rules_only, None))
    assert "No test needed a retry" in text and "no AI interpretation was needed" in text
    assert "retried" not in text.lower().replace("needed a retry", "")
    text = " ".join(methodology(run, [{}] * 3, tests, [1, 2, 3, 4], {"a": SimpleNamespace(provider="openai")}, None))
    assert "1 failed attempt(s) were retried" in text and "explained by an AI model" in text


# ---- 12: plain wording for clients
def test_client_reasons_have_no_setting_names():
    for reason in ["Safe mode: login attempts on a production site need opt-in (allow_login_attempts)",
                   "Safe mode: this test would create data on the production site (a subscription, message or account); "
                   "it needs opt-in (allow_data_creation)",
                   "Safe mode: security probes on a production site need opt-in (allow_security_probes)"]:
        plain = client_reason(reason)
        assert "allow_" not in plain and "opt-in" not in plain and plain.startswith("Not run on the live site")


# ---- 14: never cut mid-word
def test_clip_cuts_at_a_word_boundary():
    text = "The test could not operate its target: this is a test problem, not a site defect."
    out = clip(text, 75)
    assert out.endswith("…") and out[:-1].split()[-1] in text.split() and len(out) <= 75


# ---- 13, 15: template rules
def test_template_shows_not_run_and_lets_long_cards_break():
    from pathlib import Path

    tpl = (Path(__file__).resolve().parents[1] / "app" / "templates" / "report.html").read_text()
    card = next(line for line in tpl.splitlines() if line.strip().startswith(".card {"))
    assert "break-inside: auto" in card and "avoid" not in card  # a card taller than the page left page 9 blank
    assert tpl.count("not run") >= 3  # conditions drill-down, inventory and execution log


def test_verdict_counts_causes_not_tests_or_pages():
    """RUN-27 v2 said '8 high-severity defect(s)' while listing 4 High causes."""
    rows = run27_rows() + annotate([{"test_id": f"P{i}", "title": "x", "category": "navigation", "priority": "P1",
                                     "status": "PASSED", "url": "", "target_url": "/",
                                     "step_log": [{"action": "assert_url", "is_check": True}]} for i in range(60)])
    ins = build_insights(rows)
    high = [f for f in ins["key_findings"] if f["severity"] == "High"]
    assert ins["verdict"]["reason"].startswith(f"{len(high)} high-severity accessibility issues, affecting 5 pages,")
    assert "defect(s)" not in ins["verdict"]["reason"]
