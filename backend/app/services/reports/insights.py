"""Human-oriented report insights: quality score, release verdict, quality areas, plain-language findings,
reproduction steps and fix guidance. Everything here is derived deterministically from observed results;
AI output is only attached (and labelled) where it exists.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any
from urllib.parse import urlparse

from app.services.reports.summary import clip

PRIORITY_WEIGHT = {"P0": 4, "P1": 3, "P2": 2, "P3": 1}
SEVERITY_PENALTY = {"Critical": 12, "High": 6, "Medium": 3, "Low": 1}

# Quality areas shown to readers, mapped from test categories.
AREAS: list[tuple[str, str, tuple[str, ...], str]] = [
    ("functionality", "Functionality & user journeys", ("functional", "regression", "api"),
     "Core features work: buttons, dialogs, carts, filters, forms and end-to-end journeys."),
    ("forms", "Forms & input validation", ("validation", "negative", "boundary"),
     "Forms accept valid data, reject invalid data with clear messages and handle limits safely."),
    ("navigation", "Navigation & links", ("navigation", "links"),
     "Menus, in-page links, calls-to-action and page-to-page navigation reach the right place; no broken links."),
    ("accessibility", "Accessibility (WCAG 2.1 AA)", ("accessibility",),
     "People using screen readers, keyboards or with low vision can use the site."),
    ("performance", "Performance", ("performance",),
     "Pages load quickly and are not too heavy for mobile networks."),
    ("responsive", "Responsive design & devices", ("responsive",),
     "Layouts work on phones, tablets and desktops without sideways scrolling or cut-off content."),
    ("security", "Security & access control", ("security", "authentication", "session"),
     "HTTPS, security headers, login/logout and protected pages behave safely."),
    ("seo", "SEO & metadata", ("seo",), "Search engines and link previews get correct titles, descriptions and language."),
    ("content", "Content & media", ("content", "error_handling"),
     "Images, contact details and error pages are correct and professional."),
]
CATEGORY_TO_AREA = {c: key for key, _, cats, _ in AREAS for c in cats}

PLAIN_ERROR = {
    "Application": "The website itself misbehaved (server error, script crash or missing resource).",
    "Assertion": "The website behaved differently from what the test expected.",
    "Quality": "An automated quality audit found issues that do not meet the standard.",
    "Locator": "The test could not find or operate its target element - a problem in the test, not in the site.",
    "Unverified": "The test expected something that was never observed on the site; a person needs to decide.",
    "Timeout": "The page or an action took too long to respond.",
    "Environment": "The test environment could not be reached (network, DNS or server availability).",
    "Authentication": "The test could not stay logged in or was refused access.",
    "Scope": "The test tried to leave the approved testing scope and was stopped for safety.",
    "Unknown": "The cause could not be determined automatically.",
}


def area_of(category: str) -> str:
    return CATEGORY_TO_AREA.get(category, "functionality")


# The grade and the verdict tell one story: Not ready = F, Release with caution = C at best, Ready = A or B.
_GRADE_CAP = {"blocked": "F", "caution": "C", "unknown": "–"}


def align_grade(score: dict, v: dict) -> dict:
    """Cap the score's grade by the verdict level and say why when it is capped."""
    order = "ABCDF"
    grade = score.get("grade", "–")
    cap = _GRADE_CAP.get(v.get("level", ""))
    if cap == "–":
        return {**score, "grade": "–"}
    if cap and grade in order and order.index(grade) < order.index(cap):
        return {**score, "grade": cap, "grade_capped": f"grade limited to {cap} by the release verdict ({v.get('label')})"}
    return score


def is_test_issue(r: dict) -> bool:
    """The failure needs a test change, not a site change (see reports/summary.py)."""
    from app.services.reports.summary import TEST_ISSUE, outcome_bucket

    return (r.get("bucket") or outcome_bucket(r)) == TEST_ISSUE


def grade_for(score: float | None) -> str:
    if score is None:
        return "–"
    return "A" if score >= 90 else "B" if score >= 80 else "C" if score >= 70 else "D" if score >= 55 else "F"


def quality_score(finals: list[dict]) -> dict:
    """Priority-weighted pass rate in which each distinct cause of a confirmed defect counts once (the same header
    problem on eight pages is one failure, not eight), minus a penalty per distinct cause. Test issues, noise, blocked
    runs and open questions are not counted (audit item 19)."""
    from app.services.reports.summary import PASSED, annotate, distinct_causes

    rows = [r if "bucket" in r else annotate([dict(r)])[0] for r in finals]
    passes = [r for r in rows if r["bucket"] == PASSED]
    causes = distinct_causes(rows)
    if not passes and not causes:
        return {"score": None, "grade": "–", "basis": "Nothing in this run evaluated the product (no passes and no confirmed defects)."}
    pass_w = sum(PRIORITY_WEIGHT.get(r["priority"], 2) for r in passes)
    total_w = pass_w + sum(c["weight"] for c in causes.values())
    weighted = 100.0 * pass_w / total_w
    penalty = min(40, sum(SEVERITY_PENALTY.get(c["severity"], 0) for c in causes.values()) * 0.5)
    score = max(0, round(weighted - penalty))
    return {"score": score, "grade": grade_for(score), "weighted_pass_rate": round(weighted, 1), "severity_penalty": round(penalty, 1),
            "counted_tests": len(passes), "distinct_causes": len(causes),
            "basis": f"Based on {len(passes)} passing test case(s) and {len(causes)} distinct defect cause(s), each cause "
                     "counted once however many pages show it: priority-weighted pass rate (P0×4, P1×3, P2×2, P3×1) minus half a "
                     "point per severity point of each cause (Critical 12, High 6, Medium 3, Low 1), capped at 40."}


def verdict(score: dict, finals: list[dict], counts: dict | None = None) -> dict:
    """Release verdict from confirmed application defects only; numbers come from the same counts as the inventory."""
    from app.services.reports.summary import NEEDS_REVIEW, SKIPPED, annotate, headline_counts

    rows = [r if "bucket" in r else annotate([dict(r)])[0] for r in finals]
    hc = counts or headline_counts(rows)
    s = score.get("score")
    review = hc["by_bucket"].get(NEEDS_REVIEW, 0)
    review_note = f" {review} result(s) still need review, so this verdict is provisional." if review else ""
    if hc.get("critical_causes") or hc.get("p0_causes"):
        return {"level": "blocked", "label": "Not ready for release",
                "reason": f"{hc['critical_causes']} critical issue(s) and {hc['p0_causes']} P0 issue(s) were confirmed "
                          f"({_affected(rows, lambda c: c['severity'] == 'Critical' or c['weight'] == 4)}) and must be "
                          f"fixed first.{review_note}"}
    runnable = hc["total"] - hc["by_bucket"].get(SKIPPED, 0)
    if s is not None and s < 55 and not (runnable and hc["evaluated"] / runnable < 0.5):
        return {"level": "blocked", "label": "Not ready for release",
                "reason": f"The quality score is {s}/100, below the release threshold of 55.{review_note}"}
    if s is None or (runnable and hc["evaluated"] / runnable < 0.5):
        return {"level": "unknown", "label": "No verdict",
                "reason": f"Only {hc['evaluated']} of {runnable} test case(s) evaluated the product; the rest were blocked, "
                          "affected by the environment, test issues or open questions. Resolve those and re-run."}
    high = hc.get("causes_by_severity", {}).get("High", 0)
    if high or s < 80:
        return {"level": "caution", "label": "Release with caution",
                "reason": (f"{_describe_causes(rows, 'High')} should be fixed or explicitly accepted before release."
                           if high else "Overall quality is below the release threshold.") + review_note}
    if review:
        return {"level": "caution", "label": "Release with caution",
                "reason": f"No confirmed high-severity defects, but {review} result(s) need review before release."}
    return {"level": "ready", "label": "Ready for release",
            "reason": "No critical or high-severity defects were confirmed in the tested scope."}


def _cause_groups(rows: list[dict], keep) -> tuple[list[dict], set[str]]:
    from app.services.reports.summary import distinct_causes

    by_id = {r["test_id"]: r for r in rows}
    causes = [c for c in distinct_causes(rows).values() if keep(c)]
    pages = {by_id[t].get("url") or by_id[t].get("target_url") or "" for c in causes for t in c["tests"]} - {""}
    return causes, pages


def _affected(rows: list[dict], keep) -> str:
    _, pages = _cause_groups(rows, keep)
    return f"affecting {len(pages)} page{'s' if len(pages) != 1 else ''}"


def _describe_causes(rows: list[dict], severity: str) -> str:
    """'4 high-severity accessibility issues, affecting 8 pages': causes counted once, pages listed separately."""
    by_id = {r["test_id"]: r for r in rows}
    causes, pages = _cause_groups(rows, lambda c: c["severity"] == severity)
    areas = Counter(_AREA_WORDS.get(cause_area(c["key"], by_id[c["tests"][0]]["category"]), "other") for c in causes)
    n = len(causes)
    noun = f"issue{'s' if n != 1 else ''}"
    what = (f"{n} {severity.lower()}-severity {next(iter(areas))} {noun}" if len(areas) == 1 else
            f"{n} {severity.lower()}-severity {noun} ({', '.join(f'{k} {a}' for a, k in areas.most_common())})")
    return f"{what}, affecting {len(pages)} page{'s' if len(pages) != 1 else ''},"


def access_verdict(app_map: dict | None, verdict_: dict) -> dict:
    """When the site blocked automated browsers, the verdict says so instead of counting zero tests."""
    access = (app_map or {}).get("access") or {}
    if access.get("blocked"):
        return {"level": "unknown", "label": "No verdict",
                "reason": f"The site blocked automated browsers ({access.get('reason')}), so nothing could be evaluated. "
                          "The platform does not try to get past bot protection; ask the site owner to allow the test "
                          "traffic (for example by an allowlisted IP or a test environment), then re-run."}
    return verdict_


_LOGIN_ROUTE = re.compile(r"log[-_ ]?in|sign[-_ ]?in|(^|/)auth\b|(^|/)account/login", re.I)


def _route(url: str) -> str:
    from urllib.parse import urlparse

    u = urlparse(url or "")
    return ((u.path or "/").rstrip("/") or "/") + ("#" + u.fragment if u.fragment.startswith("/") else "")


def run_validity(rows: list[dict], app_map: dict | None, session: dict | None = None) -> list[str]:
    """Why this run cannot be scored ([] when it can). A score from a run that was signed out, never reached its pages,
    met a failing host or lost its addresses would be confidently wrong (Pilot: 62 bugs of that shape)."""
    app_map = app_map or {}
    reasons: list[str] = []
    if session and session.get("status") == "failed":
        reasons.append(f"the signed-in session was not valid before the run ({session.get('reason') or 'no session'})")
    elif session and session.get("status") == "lost":
        reasons.append(f"the signed-in session was lost during the run ({session.get('reason') or 'it ended'})")
    pages = app_map.get("pages", [])
    if (app_map.get("access") or {}).get("blocked"):
        return []  # reported as "No verdict" with its own reason
    found = (app_map.get("crawl") or {}).get("pages_found", 0)
    if not pages:
        reasons.append("discovery mapped no pages")
    elif len(pages) <= 1 and found >= 5:
        reasons.append(f"discovery mapped only {len(pages)} page of the {found} it found")
    auth = app_map.get("authentication") or {}
    if auth.get("status") == "failed":
        # A test login was configured and did not work: the signed-in part of the site was never seen or tested.
        why = (auth.get("reason") or "").splitlines()[0][:160]
        reasons.append(f"signing in with the test account failed ({why})" if why else "signing in with the test account failed")
    ran = [r for r in rows if r.get("bucket") not in ("skipped", "blocked")]
    def _lost(url: str) -> bool:
        # A redacted session id (";jsessionid=[REDACTED]", "?sid=[REDACTED]") is privacy, not damage; a redacted host or
        # page path means results can no longer be tied to their pages.
        u = urlparse(url or "")
        return "[REDACTED" in (u.netloc or "") or "[REDACTED" in re.sub(r";[^/]*", "", u.path or "") or \
            (url or "").startswith("[REDACTED")
    if any(_lost(r.get("url") or "") for r in ran):
        reasons.append("the addresses in the results were redacted, so results cannot be tied to their pages")
    login_routes = {_route(p.get("url") or p.get("route", "")) for p in pages if "login" in (p.get("page_kinds") or [])}
    signed = [r for r in ran if r.get("requires_auth") and r.get("category") not in ("authentication", "session", "security")]
    on_login = [r for r in signed if _route(r.get("url", "")) in login_routes or (
        _LOGIN_ROUTE.search(_route(r.get("url", ""))) and _route(r.get("url", "")) != _route(r.get("target_url", "")))
        or "ended on a login page" in str((r.get("verification") or {}).get("reason", ""))]
    if len(signed) >= 3 and len(on_login) >= 0.5 * len(signed):
        reasons.append(f"{len(on_login)} of {len(signed)} tests for signed-in pages ended on the login page: the run was "
                       "not signed in")
    targeted = [r for r in ran if r.get("target_url") and r.get("url") and "qa-nonexistent" not in r.get("target_url", "")]
    if len({_route(r["target_url"]) for r in targeted}) >= 5:
        ends = Counter(_route(r["url"]) for r in targeted if _route(r["url"]) != _route(r["target_url"]))
        if ends:
            route, n = ends.most_common(1)[0]
            if n >= 0.7 * len(targeted):
                reasons.append(f"{n} of {len(targeted)} tests did not reach their page and ended on {route}")
    if len(ran) >= 5:
        env = sum(1 for r in ran if r.get("bucket") == "environment")
        if env >= 0.3 * len(ran):
            reasons.append(f"the site did not answer normally: {env} of {len(ran)} tests met server errors or refusals")
        slow = sum(1 for r in ran if r.get("error_type") == "Timeout")
        if slow >= 0.25 * len(ran):
            reasons.append(f"the network or the site was too slow: {slow} of {len(ran)} tests timed out")
    return reasons


def invalid_verdict(reasons: list[str]) -> dict:
    return {"level": "not_valid", "label": "Run not valid",
            "reason": "This run cannot be scored: " + "; ".join(reasons) + ". Fix the cause and run again; no result "
                      "of this run should be read as a pass or a defect."}


def reproduce_steps(snapshot: dict, failed_index: int | None) -> list[str]:
    out = []
    for i, st in enumerate(snapshot.get("steps", []), start=1):
        desc = st.get("description") or st.get("action", "")
        val = st.get("value")
        if st.get("action") == "goto" and val:
            desc = f"Open {val}"
        elif st.get("action") == "fill" and val is not None and "{{credential" not in str(val):
            desc = f"{desc} — enter: {str(val)[:60]}"
        out.append(("➜ " if failed_index == i else "") + desc)
    return out


def fix_guidance(details: dict | None, category: str, error_type: str) -> list[str]:
    """Concrete, standard remediation advice for audit findings (independent of AI)."""
    d = details or {}
    t = d.get("type")
    tips: list[str] = []
    if t == "accessibility":
        for v in d.get("violations", [])[:6]:
            tips.append(axe_rule(v)[2])
    elif t == "performance":
        m = d.get("metrics", {})
        if (m.get("document_kb") or 0) > 500:
            tips.append(f"The HTML document itself is {m['document_kb']} KB — move inline/base64 images and large scripts into "
                        "separate, cacheable files.")
        if (m.get("weight_kb") or 0) > 3000:
            tips.append("Compress and resize images (WebP/AVIF, correct dimensions), enable gzip/brotli and remove unused code.")
        if (m.get("lcp_ms") or 0) > 2500:
            tips.append("Speed up the largest visible element: preload the hero image, avoid render-blocking CSS/JS, use a CDN.")
        if (m.get("requests") or 0) > 100:
            tips.append("Reduce the number of requests: bundle assets, lazy-load below-the-fold media, drop unused third-party tags.")
        for big in (m.get("largest") or [])[:2]:
            if big.get("kb", 0) > 300:
                tips.append(f"Largest resource: {big['url'][:90]} ({big['kb']} KB).")
    elif t == "security":
        fixes = {"nosniff": "Add header `X-Content-Type-Options: nosniff`.",
                 "clickjacking": "Add `Content-Security-Policy: frame-ancestors 'self'` (or `X-Frame-Options: SAMEORIGIN`).",
                 "HTTPS": "Serve the site over HTTPS and redirect http→https.",
                 "HSTS": "Add `Strict-Transport-Security: max-age=31536000; includeSubDomains` once HTTPS is stable.",
                 "Content-Security-Policy": "Define a Content-Security-Policy limiting script/style sources.",
                 "insecure (http) resource": "Load every resource over https (mixed content).",
                 "Referrer-Policy": "Add `Referrer-Policy: strict-origin-when-cross-origin`."}
        for issue in d.get("required_issues", []) + d.get("recommendations", []):
            tip = next((v for k, v in fixes.items() if k.lower() in issue.lower()), None)
            if tip and tip not in tips:
                tips.append(tip)
        if tips:
            tips.append("Static hosts that cannot set headers (e.g. GitHub Pages) need a CDN/proxy such as Cloudflare to add them.")
    elif t == "seo":
        for i in d.get("required_issues", []) + d.get("recommendations", [])[:3]:
            tip = seo_fix(i)
            if tip not in tips:
                tips.append(tip)
    elif t == "links":
        for b in d.get("broken", [])[:5]:
            tips.append(f"Fix or remove the broken link {b['href']} (status {b['status']}).")
        for m in d.get("missing_anchors", [])[:5]:
            tips.append(f"Link {m['href']} points to a section id that does not exist.")
        for m in d.get("malformed", [])[:5]:
            tips.append(f"Correct {m['href']}: {m['problem']}.")
    elif t == "images":
        for b in d.get("broken", [])[:5]:
            tips.append(f"Image failed to load: {b['src']}")
    elif t == "layout":
        off = (d.get("offenders") or [{}])[0]
        tips.append(f"An element is wider than the {d.get('viewport_width')}px screen ({off.get('tag', '')}"
                    f"{'#' + off['id'] if off.get('id') else ''}): use max-width:100%, flexible units and media queries.")
    elif t == "keyboard":
        tips.append("Give every interactive element a visible :focus-visible style and keep a logical tab order (WCAG 2.4.7).")
    if not tips:
        tips = {"Application": ["Check server logs / browser console around the failing step and handle the error gracefully."],
                "Assertion": ["Compare the actual behaviour with the specification; fix the site or update the test's expectation."],
                "Locator": ["The page structure changed: re-run discovery and update the test, or add stable data-testid attributes."],
                "Timeout": ["Investigate slow responses at this step; re-run to rule out a transient network issue."],
                "Environment": ["Verify the environment is reachable and healthy, then re-run."]}.get(error_type, [])
    return tips[:6]


# Where each SEO item lives: most metadata is in <head>, but the <h1> is visible page content in <body>.
SEO_FIXES: list[tuple[str, str, str]] = [
    # (issue prefix, fix, why it matters)
    ("No <h1> heading", "Add one visible <h1> heading in the page body, usually the page's main title.",
     "The main heading tells search engines and screen-reader users what the page is about; without it the page is "
     "slightly harder to understand and rank."),
    ("<h1> headings", "Keep a single <h1> in the page body and use <h2>–<h6> for the other headings.",
     "Several top-level headings blur what the page is mainly about."),
    ("Missing <title>", "Add a <title> element inside the page <head>.",
     "The title is the clickable text in search results and the browser tab."),
    ("Title length", "Make the <title> (in the page <head>) 10–70 characters long.",
     "Titles outside this range are cut off or uninformative in search results."),
    ("meta description", "Add a <meta name=\"description\" content=\"…\"> tag with real text inside the page <head>.",
     "Search engines show the description under the title; without it they pick text from the page."),
    ("Meta description length", "Make the meta description (in the page <head>) 50–160 characters long.",
     "Descriptions outside this range are cut off or too thin in search results."),
    ("Missing responsive viewport", "Add <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"> inside the <head>.",
     "Without it phones show the desktop layout zoomed out."),
    ("Missing lang attribute", "Add a lang attribute to the <html> element, e.g. <html lang=\"en\">.",
     "Screen readers and search engines use it to pick the language."),
    ("Page is marked noindex", "Remove the robots noindex meta tag from the <head> if the page should appear in search.",
     "The page is excluded from search results."),
    ("No favicon", "Declare a favicon with <link rel=\"icon\"> inside the <head>.", "Browser tabs and bookmarks show a blank icon."),
    ("image(s) without alt", "Add an alt attribute to each content image (alt=\"\" for decorative ones).",
     "Search engines and screen-reader users cannot tell what the images show."),
    ("Missing ", "Add the missing tag inside the page <head>.", "Link previews and search results have less information."),
]


def _seo_entry(issue: str) -> tuple[str, str]:
    for prefix, fix, why in SEO_FIXES:
        if prefix in issue:
            return fix, why
    return f"{issue}: correct it in the page markup.", "Search engines get less information about the page."


def seo_fix(issue: str) -> str:
    return _seo_entry(issue)[0]


# Plain impact and fix per axe-core rule (item 5: say what each rule means for people, not a blanket claim).
AXE_RULES: dict[str, tuple[str, str, str]] = {
    # rule id: (headline, impact, fix with {sample})
    "color-contrast": ("Low-contrast text",
                       "Text with too little contrast is hard to read for people with low vision and on bright screens "
                       "(WCAG 1.4.3).",
                       "Raise the contrast between text and background to at least 4.5:1 (3:1 for large text) for `{sample}`."),
    "link-name": ("A link has no readable name",
                  "Screen-reader users hear a link without a name and cannot tell where it leads (WCAG 2.4.4).",
                  "Give the link visible text or an aria-label describing its destination: `{sample}`."),
    "aria-valid-attr-value": ("An ARIA attribute has an invalid value",
                              "Screen readers may announce the control's state or target incorrectly (WCAG 4.1.2).",
                              "Correct the ARIA attribute value on `{sample}` (e.g. aria-controls must name an existing id; "
                              "aria-expanded must be \"true\" or \"false\")."),
    "list": ("A list's structure is invalid",
             "Screen readers announce the list's items and their count incorrectly (WCAG 1.3.1).",
             "Wrap the list items of `{sample}` in a <ul> or <ol>, with no other elements directly inside the list."),
    "listitem": ("List items outside a list",
                 "Screen readers announce the menu's items and their count incorrectly (WCAG 1.3.1).",
                 "Place `{sample}` inside a <ul> or <ol>."),
    "image-alt": ("An image has no text alternative",
                  "Screen-reader users get no description of the image (WCAG 1.1.1).",
                  "Add an alt attribute describing `{sample}` (alt=\"\" if it is purely decorative)."),
    "label": ("A form field has no label",
              "Screen-reader users cannot tell what to enter in the field (WCAG 1.3.1, 4.1.2).",
              "Associate a visible <label> (or aria-label) with `{sample}`."),
    "button-name": ("A button has no readable name",
                    "Screen-reader users hear only \"button\" and cannot tell what it does (WCAG 4.1.2).",
                    "Give `{sample}` visible text or an aria-label."),
    "html-has-lang": ("The page language is not declared",
                      "Screen readers may read the page with the wrong pronunciation (WCAG 3.1.1).",
                      "Add lang=\"en\" (or the right language) to the <html> element."),
    "document-title": ("The page has no title", "Screen-reader users cannot identify the page or tab (WCAG 2.4.2).",
                       "Add a descriptive <title> inside the page <head>."),
    "frame-title": ("An embedded frame has no title", "Screen-reader users cannot tell what the embedded content is (WCAG 4.1.2).",
                    "Add a title attribute to `{sample}`."),
    "aria-hidden-focus": ("Hidden content can still receive keyboard focus",
                          "Keyboard and screen-reader users land on controls they cannot see or hear (WCAG 4.1.2).",
                          "Remove focusable elements from `{sample}` or remove aria-hidden."),
}


def axe_rule(v: dict) -> tuple[str, str, str]:
    """(headline, impact, fix) for one axe-core violation."""
    sample = ((v.get("samples") or [{}])[0] or {}).get("target", "")
    head, impact, fix = AXE_RULES.get(v.get("id", ""), (
        v.get("help") or v.get("id", "Accessibility rule"),
        f"{v.get('help') or v.get('id')} ({v.get('impact') or 'unknown'} impact according to axe-core).",
        f"{v.get('help') or v.get('id')}: see {v.get('helpUrl', 'the axe-core rule description')} (example `{{sample}}`)."))
    return head, impact, fix.format(sample=sample) if "{sample}" in fix else fix


def plain_headline(f: dict) -> str:
    d = f.get("audit") or {}
    t = d.get("type")
    if t == "accessibility":
        c = d.get("counts", {})
        return f"Accessibility barriers: {c.get('critical', 0)} critical and {c.get('serious', 0)} serious issue type(s)"
    if t == "performance":
        return "Pages are slower or heavier than recommended"
    if t == "security":
        return "Missing browser security protections"
    if t == "seo":
        return "Search-engine metadata is incomplete"
    if t == "links":
        return "Broken or incorrect links"
    if t == "layout":
        return f"Layout breaks on {d.get('viewport_width')}px-wide screens"
    if t == "images":
        return "Images fail to load"
    if f["error_type"] == "Application":
        return f"Site error while: {f['title']}"
    return f["title"]


# What each area should cover, and how to tell from the run whether it was (audit item 23).
AREA_ASPECTS: dict[str, list[tuple[str, Any]]] = {
    "functionality": [("core journeys and interactions", lambda rs: any(r["category"] in ("functional", "regression") for r in rs)),
                      ("API behaviour", lambda rs: any(r["category"] == "api" for r in rs))],
    "forms": [("invalid and boundary input", lambda rs: any(r["category"] in ("validation", "negative", "boundary") for r in rs))],
    "navigation": [("navigation between pages", lambda rs: any(r["category"] == "navigation" for r in rs)),
                   ("broken links audit", lambda rs: _ran(rs, "links"))],
    "accessibility": [("WCAG scan", lambda rs: _ran(rs, "accessibility")), ("keyboard access", lambda rs: _ran(rs, "keyboard"))],
    "performance": [("page speed and weight", lambda rs: _ran(rs, "performance"))],
    "responsive": [("layout on phone, tablet and wide screens", lambda rs: _ran(rs, "layout"))],
    "security": [("HTTPS and security headers", lambda rs: _ran(rs, "security")),
                 ("script injection (XSS) check", lambda rs: any(s["action"] == "assert_no_script_execution"
                                                                 for r in rs for s in r.get("step_log", []))),
                 ("login, logout and protected pages", lambda rs: any(r["category"] in ("authentication", "session")
                                                                       and r.get("bucket") in ("passed", "application_defect")
                                                                       for r in rs))],
    "seo": [("titles, descriptions and headings", lambda rs: _ran(rs, "seo"))],
    "content": [("images load", lambda rs: _ran(rs, "images")), ("error pages", lambda rs: any(r["category"] == "error_handling" for r in rs))],
}


def _ran(rows: list[dict], audit_type: str) -> bool:
    return any((r.get("audit") or {}).get("type") == audit_type and r.get("bucket") in ("passed", "application_defect")
               for r in rows)


def build_insights(results: list[dict], *, counts: dict | None = None, pages_discovered: int = 0) -> dict[str, Any]:
    """results: annotated rows (see reports/summary.py). Everything here derives from their buckets."""
    from app.services.reports.summary import (
        BLOCKED,
        DEFECT,
        ENVIRONMENT,
        NEEDS_REVIEW,
        PASSED,
        SKIPPED,
        TEST_ISSUE,
        annotate,
        headline_counts,
    )

    rows = [r if "bucket" in r else annotate([r])[0] for r in results]
    hc = counts or headline_counts(rows)
    score = quality_score(rows)
    v = verdict(score, rows, hc)
    score = align_grade(score, v)
    areas = []
    for key, name, cats, desc in AREAS:
        rs = [r for r in rows if area_of(r["category"]) == key]
        aspects = AREA_ASPECTS.get(key, [])
        tested = [label for label, ran in aspects if rs and ran(rs)]
        not_tested = [label for label, ran in aspects if not (rs and ran(rs))]
        defects = [r for r in rs if r["bucket"] == DEFECT]
        passed = [r for r in rs if r["bucket"] == PASSED]
        worst = next((s for s in ("Critical", "High", "Medium", "Low") if any(r["severity"] == s for r in defects)), "")
        if key == "accessibility" and pages_discovered:
            scanned = len({r.get("url") for r in rs if (r.get("audit") or {}).get("type") == "accessibility"})
            tested = [f"WCAG scan on {scanned} of {pages_discovered} discovered page(s)" if t == "WCAG scan" else t for t in tested]
        status = ("fail" if defects else "review" if any(r["bucket"] == NEEDS_REVIEW for r in rs)
                  else "pass" if any(not r["smoke_only"] for r in passed) else "smoke" if passed else "not_run")
        areas.append({"key": key, "name": name, "description": desc, "tests": len(rs), "passed": len(passed),
                      "defects": len(defects), "failed": len(defects),
                      "needs_review": sum(1 for r in rs if r["bucket"] == NEEDS_REVIEW),
                      "not_evaluated": sum(1 for r in rs if r["bucket"] in (TEST_ISSUE, BLOCKED, ENVIRONMENT)),
                      "worst_severity": worst, "status": status, "tested": tested, "not_tested": not_tested})
    # Key findings: one per distinct cause (the same unit the score and the cover count), most severe first. Each
    # lists every page and test that shows it, its own impact and its own fix (items 5-8).
    order = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3, "": 4}
    findings = cause_findings(rows)
    findings.sort(key=lambda f: (order.get(f["severity"], 4), -len(f["pages"]), f["headline"]))

    def _why(r: dict) -> str:
        ai = r.get("ai") or {}
        rv = r.get("review") or {}
        decided = (f"Decided by {rv.get('by') or 'a reviewer'}: the test is wrong" + (f" ({rv['note']}). " if rv.get("note") else ". ")
                   if rv.get("decision") == "test_issue" else "")
        return clip(decided + (ai.get("hypothesis") or r.get("error_message", "")), 400)

    def _action(r: dict) -> str:
        return clip(((r.get("ai") or {}).get("test_actions") or [""])[0], 400)

    review = [{"test_id": r["test_id"], "title": r["title"], "why": _why(r), "action": _action(r),
               "evidence": (r.get("ai") or {}).get("evidence", [])[:2]} for r in rows if r["bucket"] == NEEDS_REVIEW]
    maintenance = [{"test_id": r["test_id"], "title": r["title"], "reason": _why(r), "action": _action(r),
                    "origin": r.get("origin", "")} for r in rows if r["bucket"] == TEST_ISSUE]
    not_evaluated = [{"test_id": r["test_id"], "title": r["title"], "bucket": r["bucket"], "reason": _why(r)}
                     for r in rows if r["bucket"] in (BLOCKED, ENVIRONMENT, SKIPPED)]
    from app.services.reports.summary import NOT_CHECKED, not_checked_reason, possible_issues

    not_checked = [{"test_id": r["test_id"], "title": r["title"], "reason": not_checked_reason(r)}
                   for r in rows if r["bucket"] == NOT_CHECKED]
    return {"score": score, "verdict": v, "areas": areas, "key_findings": findings, "needs_review": review,
            "not_checked": not_checked, "possible_issues": possible_issues(rows),
            "test_maintenance": maintenance, "not_evaluated": not_evaluated, "plain_error_types": PLAIN_ERROR,
            "assessment": run_assessment(hc, findings, score)}


def _page(r: dict) -> str:
    return r.get("url") or r.get("target_url") or ""


def cause_findings(rows: list[dict]) -> list[dict]:
    """One finding per distinct defect cause (see summary.defect_causes), with all affected pages and tests."""
    from app.services.reports.summary import defect_causes, distinct_causes

    causes = distinct_causes(rows)
    by_key: dict[str, dict] = {}
    for r in rows:
        audit = r.get("audit") or {}
        for key, label in defect_causes(r):
            if key in getattr(causes, "same_as", {}):  # a broken link to a page that is itself reported: one finding
                key, label = causes.same_as[key], causes[key]["label"]
            f = by_key.get(key)
            if f is None:
                f = by_key[key] = _new_finding(key, label, r, audit, causes[key]["severity"])
            if r["test_id"] not in f["tests"]:
                f["tests"].append(r["test_id"])
            page = _page(r)
            if page and page not in f["pages"]:
                f["pages"].append(page)
            v = next((v for v in audit.get("violations", []) if key.startswith(f"a11y|{v.get('id')}|")), None)
            if v is not None:
                f["elements_max"] = max(f.get("elements_max", 0), v.get("count") or 0)
            f["failed_checks"] += [f"{r['test_id']}: {c['check']}" for c in r.get("check_failures", [])
                                   if f"{r['test_id']}: {c['check']}" not in f["failed_checks"]]
    out = list(by_key.values())
    for f in out:
        f["where"] = f["pages"][0] if f["pages"] else ""
        f["failed_checks"] = f["failed_checks"][:12]
        if f.get("elements_max"):
            f["what_happened"] = (f"Found on {len(f['pages'])} page(s), up to {f['elements_max']} element(s) per page "
                                  f"(e.g. `{f['sample']}`).")
    return out


def cause_area(key: str, category: str) -> str:
    """Area key of a cause: the site's own script and request errors are functionality problems, whichever test
    (page load, navigation, form) happened to see them."""
    if key.startswith(("script|", "http|")):
        return "functionality"
    return area_of(category)


def _new_finding(key: str, label: str, r: dict, audit: dict, severity: str) -> dict:
    t = audit.get("type")
    base = {"key": key, "severity": severity, "tests": [], "pages": [], "failed_checks": [], "sample": "", "rule": "",
            "area": dict((a[0], a[1]) for a in AREAS).get(cause_area(key, r["category"]), ""), "security_finding": False,
            "test_condition": r.get("test_condition", ""), "evidence": []}
    if t == "accessibility":
        v = next((v for v in audit.get("violations", []) if key.startswith(f"a11y|{v.get('id')}|")), {})
        head, impact, fix = axe_rule(v)
        sample = ((v.get("samples") or [{}])[0] or {}).get("target", "")
        return {**base, "headline": head, "rule": f"axe-core rule {v.get('id', '')} ({', '.join(v.get('tags', [])[:3])})",
                "what_it_means": impact, "what_happened": "", "how_to_fix": [fix] + ([f"Rule guide: {v['helpUrl']}"]
                                                                                    if v.get("helpUrl") else []),
                "sample": sample, "guide": v.get("helpUrl", "")}
    if t == "seo":
        fix, why = _seo_entry(label)
        return {**base, "headline": label.replace("No <h1> heading", "Page has no <h1> heading"), "rule": "SEO audit",
                "what_it_means": why, "what_happened": f"The SEO audit reported: {label}.", "how_to_fix": [fix]}
    if key.startswith(("script|", "http|")):
        t = ""  # the error itself is the cause, whichever audit test happened to see it
    if t in ("performance", "security", "links", "images", "layout"):
        head = label if t in ("links", "images", "performance") else \
            f"{plain_headline({'audit': audit, 'error_type': r['error_type'], 'title': r['title']})}: {label}"
        return {**base, "headline": head,
                "rule": f"{t} audit", "what_it_means": r.get("risk") or PLAIN_ERROR.get(r["error_type"], ""),
                "what_happened": clip(r.get("error_message", ""), 400),
                "how_to_fix": fix_guidance(audit, r["category"], r["error_type"])[:4],
                "security_finding": t == "security"}
    ai = r.get("ai") or {}
    rv = r.get("review") or {}
    if rv.get("decision") == "defect":  # decided by a person on a result the platform could not decide
        base["evidence"] = [f"Confirmed as a defect by {rv.get('by') or 'a reviewer'} on {(rv.get('at') or '')[:10]}"
                            + (f": {rv['note']}" if rv.get("note") else "")]
        return {**base, "headline": plain_headline(r), "what_it_means": r.get("risk") or PLAIN_ERROR.get(r["error_type"], ""),
                "what_happened": clip(r.get("error_message", ""), 400), "how_to_fix": [rv.get("note")] if rv.get("note") else
                fix_guidance(audit, r["category"], r["error_type"])[:2]}
    return {**base, "headline": label if key.startswith(("script|", "http|")) else plain_headline(r), "what_it_means": r.get("risk") or PLAIN_ERROR.get(r["error_type"], ""),
            "what_happened": clip(ai.get("hypothesis") or r.get("error_message", ""), 400),
            "evidence": ai.get("evidence", [])[:3],
            "how_to_fix": (ai.get("developer_actions") or fix_guidance(audit, r["category"], r["error_type"]))[:3],
            "security_finding": bool(ai.get("security_finding"))}


_SEVERITY_WORDS = {"Critical": "Critical: blocks release", "High": "High: fix before release",
                   "Medium": "Medium: fix soon", "Low": "Low: minor"}
_AREA_WORDS = {"accessibility": "accessibility", "seo": "SEO", "performance": "performance", "security": "security",
               "navigation": "navigation", "forms": "form", "functionality": "functional", "content": "content",
               "responsive": "layout"}


def run_assessment(hc: dict, findings: list[dict], score: dict) -> str:
    """Overall assessment worded from the measured severities, never stronger than they are (item 10)."""
    from app.services.reports.summary import DEFECT, NEEDS_REVIEW, PASSED, SKIPPED, TEST_ISSUE

    b = hc["by_bucket"]
    parts = [f"{b.get(PASSED, 0)} of {hc['total']} test cases passed."]
    if findings:
        area_key = {name: key for key, name, _, _ in AREAS}
        groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
        for f in findings:
            groups[(f["severity"], f["area"])].append(f)
        order = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3, "": 4}
        lines = []
        for (sev, area), fs in sorted(groups.items(), key=lambda kv: (order.get(kv[0][0], 4), kv[0][1])):
            pages = len({p for f in fs for p in f["pages"]})
            what = _AREA_WORDS.get(area_key.get(area, ""), "other")
            lines.append(f"{len(fs)} {what} issue{'s' if len(fs) != 1 else ''} on {pages} page{'s' if pages != 1 else ''} "
                         f"({_SEVERITY_WORDS.get(sev, sev)})")
        parts.append(f"{b.get(DEFECT, 0)} test cases found {len(findings)} distinct confirmed "
                     f"cause{'s' if len(findings) != 1 else ''}: " + "; ".join(lines) + ".")
    else:
        parts.append("No application defects were confirmed in the tested scope.")
    rest = []
    if b.get(NEEDS_REVIEW):
        rest.append(f"{b[NEEDS_REVIEW]} result(s) need a person to decide whether the site or the test is wrong")
    if b.get("possible_issue"):
        rest.append(f"{b['possible_issue']} reported a possible issue that a second, independent check did not confirm "
                    "(listed separately, not counted)")
    if b.get("not_checked"):
        rest.append(f"{b['not_checked']} passed without evidence of what its title says (not counted as a pass)")
    if b.get(TEST_ISSUE):
        rest.append(f"{b[TEST_ISSUE]} failed because of the test itself")
    if b.get(SKIPPED):
        rest.append(f"{b[SKIPPED]} were not run to protect the live site")
    if rest:
        parts.append("Not counted against the site: " + "; ".join(rest) + ".")
    return " ".join(parts)


NOISE_ORIGIN_LABELS = {
    "platform_telemetry": "Platform analytics / telemetry beacons",
    "platform": "Hosting-platform scripts",
    "third_party": "Third-party scripts and services",
    "first_party": "First-party requests cancelled by the browser",
    "browser": "Browser-internal pages",
    "unknown": "Injected code with no source",
    "ignored": "Ignored by a project rule",
}


def _noise_source(o: dict) -> str:
    if o.get("kind") == "request":
        p = urlparse(o.get("url") or "")
        path = re.sub(r"[0-9a-f]{8,}|\d+", "#", p.path or "/")[:70]
        return f"{p.hostname or ''}{path}"
    return re.sub(r"\s+", " ", o.get("text") or "")[:90]


def noise_summary(observation_lists: list[list[dict]], *, platform: str = "", environment_results: int = 0) -> dict:
    """Run-level view of recorded-but-not-counted background noise, so a noisy run is visible without failing tests."""
    by_origin: Counter = Counter()
    sources: Counter = Counter()
    origin_of: dict[str, str] = {}
    for obs in observation_lists:
        for o in obs or []:
            by_origin[o.get("origin", "unknown")] += 1
            key = _noise_source(o)
            sources[key] += 1
            origin_of[key] = o.get("origin", "unknown")
    return {
        "platform": platform,
        "total": sum(by_origin.values()),
        "tests_with_noise": sum(1 for obs in observation_lists if obs),
        "tests": len(observation_lists),
        "environment_results": environment_results,
        "by_origin": [{"origin": k, "label": NOISE_ORIGIN_LABELS.get(k, k), "count": n} for k, n in by_origin.most_common()],
        "top_sources": [{"source": k, "origin": origin_of[k], "count": n} for k, n in sources.most_common(8)],
    }
