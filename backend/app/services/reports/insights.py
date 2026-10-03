"""Human-oriented report insights: quality score, release verdict, quality areas, plain-language findings,
reproduction steps and fix guidance. Everything here is derived deterministically from observed results;
AI output is only attached (and labelled) where it exists.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any
from urllib.parse import urlparse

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
    if hc["critical_defects"] or hc["p0_defects"]:
        return {"level": "blocked", "label": "Not ready for release",
                "reason": f"{hc['critical_defects']} critical defect(s) and {hc['p0_defects']} P0 defect(s) were confirmed "
                          f"and must be fixed first.{review_note}"}
    runnable = hc["total"] - hc["by_bucket"].get(SKIPPED, 0)
    if s is not None and s < 55 and not (runnable and hc["evaluated"] / runnable < 0.5):
        return {"level": "blocked", "label": "Not ready for release",
                "reason": f"The quality score is {s}/100, below the release threshold of 55.{review_note}"}
    if s is None or (runnable and hc["evaluated"] / runnable < 0.5):
        return {"level": "unknown", "label": "No verdict",
                "reason": f"Only {hc['evaluated']} of {runnable} test case(s) evaluated the product; the rest were blocked, "
                          "affected by the environment, test issues or open questions. Resolve those and re-run."}
    high = hc["defects_by_severity"].get("High", 0)
    if high or s < 80:
        return {"level": "caution", "label": "Release with caution",
                "reason": (f"{high} high-severity defect(s) should be fixed or explicitly accepted before release."
                           if high else "Overall quality is below the release threshold.") + review_note}
    if review:
        return {"level": "caution", "label": "Release with caution",
                "reason": f"No confirmed high-severity defects, but {review} result(s) need review before release."}
    return {"level": "ready", "label": "Ready for release",
            "reason": "No critical or high-severity defects were confirmed in the tested scope."}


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
        for v in d.get("violations", [])[:5]:
            tips.append(f"{v['help']} — {v['count']} element(s), e.g. `{(v.get('samples') or [{}])[0].get('target', '')}` "
                        f"({', '.join(v.get('tags', [])[:2])}). Guide: {v.get('helpUrl', '')}")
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
            tips.append(f"{i} — add it in the page <head>.")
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
    # Key findings: confirmed defects only, one per cluster (same cause, one conclusion), most severe first.
    order = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3, "": 4}
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        if r["bucket"] == DEFECT:
            audit_type = (r.get("audit") or {}).get("type")
            # One finding per audit type (the same header problems on eight pages), otherwise one per analysis cluster.
            groups[f"audit|{audit_type}" if audit_type else
                   (r.get("ai") or {}).get("cluster_key") or r.get("signature") or r["test_id"]].append(r)
    findings = []
    for rs in groups.values():
        rs.sort(key=lambda r: order.get(r["severity"], 4))
        head = rs[0]
        ai = head.get("ai") or {}
        findings.append({
            "headline": plain_headline(head), "severity": head["severity"],
            "area": dict((a[0], a[1]) for a in AREAS).get(area_of(head["category"]), ""),
            "tests": [r["test_id"] for r in rs], "where": head.get("url") or head.get("target_url", ""),
            "test_condition": head.get("test_condition", ""),
            "failed_checks": [f"{r['test_id']}: {f['check']}" for r in rs for f in r.get("check_failures", [])][:8],
            "what_it_means": head.get("risk") or PLAIN_ERROR.get(head["error_type"], ""),
            "what_happened": ai.get("hypothesis") or head.get("error_message", "")[:300],
            "evidence": ai.get("evidence", [])[:3],
            "how_to_fix": (ai.get("developer_actions") or fix_guidance(head.get("audit"), head["category"], head["error_type"]))[:3],
            "security_finding": bool(ai.get("security_finding")),
        })
    findings.sort(key=lambda f: order.get(f["severity"], 4))

    def _why(r: dict) -> str:
        ai = r.get("ai") or {}
        return (ai.get("hypothesis") or r.get("error_message", ""))[:240]

    def _action(r: dict) -> str:
        return ((r.get("ai") or {}).get("test_actions") or [""])[0][:240]

    review = [{"test_id": r["test_id"], "title": r["title"], "why": _why(r), "action": _action(r),
               "evidence": (r.get("ai") or {}).get("evidence", [])[:2]} for r in rows if r["bucket"] == NEEDS_REVIEW]
    maintenance = [{"test_id": r["test_id"], "title": r["title"], "reason": _why(r), "action": _action(r),
                    "origin": r.get("origin", "")} for r in rows if r["bucket"] == TEST_ISSUE]
    not_evaluated = [{"test_id": r["test_id"], "title": r["title"], "bucket": r["bucket"], "reason": _why(r)}
                     for r in rows if r["bucket"] in (BLOCKED, ENVIRONMENT, SKIPPED)]
    return {"score": score, "verdict": v, "areas": areas, "key_findings": findings[:15], "needs_review": review,
            "test_maintenance": maintenance, "not_evaluated": not_evaluated, "plain_error_types": PLAIN_ERROR}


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
