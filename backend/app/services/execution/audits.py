"""Standard website quality audits, exposed as read-only test actions.

Each audit returns (passed, message, details). `details` is stored with the step result and
rendered in the report (violations, metrics, offending elements) so both QA engineers and
developers can see exactly what to fix. None of these audits mutate the application.
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

from playwright.async_api import Page

from app.services.execution.verification import fetch_in_scope
from app.services.scope import Scope

ASSETS = Path(__file__).resolve().parents[2] / "assets"
IMPACT_ORDER = ["minor", "moderate", "serious", "critical"]

AuditResult = tuple[bool, str, dict[str, Any]]


def _checks(items: list[dict]) -> dict:
    """items: [{name, status: passed|failed|warning, detail}] -> summary counted as individual checks."""
    return {"total": len(items), "passed": sum(1 for i in items if i["status"] != "failed"),
            "failed": sum(1 for i in items if i["status"] == "failed"),
            "warnings": sum(1 for i in items if i["status"] == "warning"), "items": items[:200]}


@lru_cache(maxsize=1)
def _axe_source() -> str:
    return (ASSETS / "axe.min.js").read_text(encoding="utf-8")


async def _scroll_through(page: Page, max_steps: int = 12) -> None:
    """Scroll the page so lazy-loaded images/sections load, then return to the top."""
    try:
        await page.evaluate("""async (n) => {
            const h = () => document.documentElement.scrollHeight;
            for (let i = 0; i < n && window.scrollY + innerHeight < h(); i++) {
                window.scrollBy(0, innerHeight); await new Promise(r => setTimeout(r, 120));
            }
            window.scrollTo(0, 0);
        }""", max_steps)
    except Exception:
        pass


# ---------------------------------------------------------------------------------------------- accessibility
async def audit_accessibility(page: Page, threshold: str | None) -> AuditResult:
    """axe-core WCAG 2.0/2.1 A + AA scan. Fails on violations at or above the threshold impact (default: serious)."""
    level = (threshold or "serious").strip().lower()
    min_idx = IMPACT_ORDER.index(level) if level in IMPACT_ORDER else 2
    # evaluate() runs through the DevTools protocol, so the page's CSP cannot block the injected engine.
    if not await page.evaluate("() => typeof window.axe !== 'undefined'"):
        await page.evaluate(_axe_source())
    raw = await page.evaluate("""async () => {
        const r = await axe.run(document, {runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']},
                                           resultTypes: ['violations']});
        return {violations: r.violations.map(v => ({id: v.id, impact: v.impact, help: v.help, description: v.description,
                 helpUrl: v.helpUrl, tags: v.tags.filter(t => t.startsWith('wcag')),
                 count: v.nodes.length, samples: v.nodes.slice(0, 3).map(n => ({target: n.target.join(' '),
                 html: (n.html || '').slice(0, 160), fix: (n.failureSummary || '').slice(0, 300)}))})),
                passes: r.passes ? r.passes.map(p => ({id: p.id, help: p.help})) : [], url: location.href};
    }""")
    violations = sorted(raw["violations"], key=lambda v: -IMPACT_ORDER.index(v["impact"] or "minor"))
    blocking = [v for v in violations if IMPACT_ORDER.index(v["impact"] or "minor") >= min_idx]
    counts = {i: sum(1 for v in violations if v["impact"] == i) for i in reversed(IMPACT_ORDER)}
    items = [{"name": f"{v['id']}: {v['help']}", "detail": f"{v['impact']} · {v['count']} element(s)",
              "status": "failed" if IMPACT_ORDER.index(v["impact"] or "minor") >= min_idx else "warning"} for v in violations]
    items += [{"name": f"{p_['id']}: {p_['help']}", "detail": "rule passed", "status": "passed"} for p_ in raw["passes"]]
    details = {"type": "accessibility", "standard": "WCAG 2.1 A/AA (axe-core 4.10)", "threshold": IMPACT_ORDER[min_idx],
               "violations": violations, "counts": counts, "checks": _checks(items)}
    if blocking:
        top = ", ".join(f"{v['id']} ({v['impact']}, {v['count']} element{'s' if v['count'] != 1 else ''})" for v in blocking[:4])
        return False, f"{len(blocking)} accessibility violation type(s) at '{IMPACT_ORDER[min_idx]}' or worse: {top}", details
    msg = "No accessibility violations at or above threshold" + (f" ({len(violations)} lower-impact issue(s) noted)" if violations else "")
    return True, msg, details


# ---------------------------------------------------------------------------------------------- performance
_BUDGET_RE = re.compile(r"(load_ms|dcl_ms|lcp_ms|weight_kb|requests|ttfb_ms)\s*<=?\s*(\d+)")
DEFAULT_BUDGET = "ttfb_ms<=800;dcl_ms<=2500;load_ms<=4000;lcp_ms<=2500;weight_kb<=3000;requests<=100"


# Timings vary run to run: a measurement within this share of its budget is noted, not failed (2,507 ms vs 2,500 ms).
TIMING_TOLERANCE = 0.05


TIMING_KEYS = ("ttfb_ms", "dcl_ms", "load_ms", "lcp_ms")
SLOW_LINK_KBPS = 200  # below this, page timings measure the test machine's connection, not the site


async def _measure(page: Page) -> dict:
    try:
        await page.wait_for_load_state("load", timeout=15000)
    except Exception:
        pass
    return await page.evaluate(_MEASURE_JS)


_MEASURE_JS = """() => new Promise(resolve => {
        let lcp = null;
        try {
            new PerformanceObserver(list => { const e = list.getEntries(); if (e.length) lcp = e[e.length - 1].startTime; })
                .observe({type: 'largest-contentful-paint', buffered: true});
        } catch (e) {}
        setTimeout(() => {
            const nav = performance.getEntriesByType('navigation')[0] || {};
            const res = performance.getEntriesByType('resource');
            const docBytes = nav.transferSize || nav.encodedBodySize || 0;
            const bytes = res.reduce((a, r) => a + (r.transferSize || r.encodedBodySize || 0), docBytes);
            const byType = {};
            res.forEach(r => { const t = r.initiatorType || 'other'; byType[t] = (byType[t] || 0) + (r.transferSize || r.encodedBodySize || 0); });
            const largest = res.map(r => ({url: r.name.slice(0, 160), kb: Math.round((r.transferSize || r.encodedBodySize || 0) / 1024)}))
                .sort((a, b) => b.kb - a.kb).slice(0, 5);
            // The tester's own connection: download speed of the larger files (a slow link is not a slow site).
            const big = res.filter(r => (r.transferSize || 0) > 20000 && r.responseEnd > r.responseStart);
            const bigMs = big.reduce((a, r) => a + (r.responseEnd - r.responseStart), 0);
            const kbps = bigMs > 0 ? Math.round(big.reduce((a, r) => a + r.transferSize, 0) / 1024 / (bigMs / 1000)) : null;
            resolve({resource_urls: res.map(r => r.name), doc_status: nav.responseStatus || 0, download_kbps: kbps,
                     ttfb_ms: Math.round(nav.responseStart || 0), dcl_ms: Math.round(nav.domContentLoadedEventEnd || 0),
                     load_ms: Math.round(nav.loadEventEnd || 0), lcp_ms: lcp === null ? null : Math.round(lcp),
                     weight_kb: Math.round(bytes / 1024), document_kb: Math.round(docBytes / 1024), requests: res.length + 1,
                     by_type_kb: Object.fromEntries(Object.entries(byType).map(([k, v]) => [k, Math.round(v / 1024)])), largest});
        }, 600);
    })"""


class SiteNotAnswering(Exception):
    """The site answered with server errors while an audit measured it: no verdict on the site's quality."""


async def audit_performance(page: Page, budget: str | None, classifier=None, samples_n: int = 3) -> AuditResult:
    """Measures real navigation timings, Largest Contentful Paint, transfer size and request count against a budget.

    The request budget counts the site's own requests only; platform and third-party requests (pixels, apps,
    analytics) are reported as information. Timing budgets allow a small tolerance; each timing is the median of
    three loads."""
    budgets = {k: int(v) for k, v in _BUDGET_RE.findall(budget or DEFAULT_BUDGET)}
    # Timings vary from load to load: measure three loads and use the middle value of each timing, so one slow load
    # never becomes a finding. Size and request counts come from the first (cold) load.
    m = await _measure(page)
    samples = [m]
    for _ in range(max(0, samples_n - 1)):
        try:
            await page.reload(wait_until="load", timeout=30000)
            samples.append(await _measure(page))
        except Exception:
            break
    # A load the server answered with an error (a 503 from an overloaded host) measures the error page, not the site.
    good = [x for x in samples if not (x.get("doc_status") or 0) >= 500 and x.get("doc_status") != 429]
    if not good:
        raise SiteNotAnswering(f"the server answered HTTP {samples[0].get('doc_status')} on every load: performance not judged")
    if len(good) < len(samples):
        m = {**good[0], "dropped_error_loads": len(samples) - len(good)}
        samples = good
    m["timing_samples"] = {k: [x.get(k) for x in samples] for k in TIMING_KEYS}
    for k in TIMING_KEYS:
        vals = sorted(v for v in (x.get(k) for x in samples) if v is not None)
        m[k] = vals[len(vals) // 2] if vals else None
    m["samples"] = len(samples)
    speeds = sorted(x["download_kbps"] for x in samples if x.get("download_kbps"))
    m["download_kbps"] = speeds[len(speeds) // 2] if speeds else None
    slow_link = m["download_kbps"] is not None and m["download_kbps"] < SLOW_LINK_KBPS
    from app.services.execution.origin import FIRST_PARTY, PLATFORM, PLATFORM_TELEMETRY, OriginClassifier

    oc = classifier or OriginClassifier(page.url)
    urls = m.pop("resource_urls", [])
    for u in urls:
        oc.observe_url(u)
    origins = [oc.classify_url(u) for u in urls]
    m["requests_total"] = m["requests"]
    m["requests"] = 1 + sum(1 for o in origins if o == FIRST_PARTY)  # the document plus the site's own resources
    m["requests_platform"] = sum(1 for o in origins if o in (PLATFORM, PLATFORM_TELEMETRY))
    m["requests_third_party"] = m["requests_total"] - m["requests"] - m["requests_platform"]
    labels = {"ttfb_ms": "time to first byte", "dcl_ms": "DOM ready", "load_ms": "full load", "lcp_ms": "largest contentful paint",
              "weight_kb": "page weight", "requests": "first-party requests"}
    over, tolerated = [], []
    for k, limit in budgets.items():
        v = m.get(k)
        if v is None or v <= limit or (slow_link and k in TIMING_KEYS):
            continue
        if k.endswith("_ms") and v <= limit * (1 + TIMING_TOLERANCE):
            tolerated.append({"metric": k, "value": v, "budget": limit})
        else:
            over.append({"metric": k, "value": v, "budget": limit})
    over_keys = {o["metric"] for o in over}
    tolerated_keys = {o["metric"] for o in tolerated}
    items = [{"name": f"{labels[k]} ≤ {limit}",
              "detail": f"measured {m.get(k)}" + (f" (middle of {m['samples']} loads: {m['timing_samples'][k]})"
                                                   if k in TIMING_KEYS and m.get("samples", 1) > 1 else "") +
                        (" (within the 5% timing tolerance)" if k in tolerated_keys else "") +
                        (f"; plus {m['requests_platform']} platform and {m['requests_third_party']} third-party requests "
                         "(information)" if k == "requests" else ""),
              "status": "failed" if k in over_keys else ("warning" if m.get(k) is None or k in tolerated_keys or
                                                           (slow_link and k in TIMING_KEYS) else "passed")}
             for k, limit in budgets.items()]
    if slow_link:
        for i in items:
            if any(i["name"].startswith(labels[k]) for k in TIMING_KEYS):
                i["detail"] += f"; not judged: the test machine downloaded at {m['download_kbps']} KB/s"
    details = {"type": "performance", "metrics": m, "budget": budgets, "over_budget": over, "within_tolerance": tolerated,
               "checks": _checks(items)}
    if over:
        parts = [f"{labels[o['metric']]} {o['value']}{'KB' if o['metric'].endswith('kb') else ('ms' if o['metric'].endswith('ms') else '')}"
                 f" > budget {o['budget']}" for o in over]
        return False, "Performance budget exceeded: " + "; ".join(parts), details
    if slow_link:
        details["timings_not_judged"] = f"the test machine's connection downloaded at {m['download_kbps']} KB/s"
        return True, (f"Timings not judged: the test machine's connection was slow ({m['download_kbps']} KB/s); page "
                      f"weight {m.get('weight_kb')} KB and request count within budget"), details
    return True, f"Within budget (load {m.get('load_ms')} ms, LCP {m.get('lcp_ms')} ms, {m.get('weight_kb')} KB)", details


# ---------------------------------------------------------------------------------------------- SEO
async def audit_seo(page: Page, mode: str | None) -> AuditResult:
    info = await page.evaluate("""() => {
        const meta = n => (document.querySelector(`meta[name="${n}"]`) || {}).content || '';
        const prop = n => (document.querySelector(`meta[property="${n}"]`) || {}).content || '';
        return {title: document.title || '', description: meta('description'), viewport: meta('viewport'),
                robots: meta('robots'), lang: document.documentElement.lang || '',
                h1: Array.from(document.querySelectorAll('h1')).map(h => h.innerText.trim().slice(0, 80)),
                canonical: (document.querySelector('link[rel=canonical]') || {}).href || '',
                og_title: prop('og:title'), og_description: prop('og:description'), og_image: prop('og:image'),
                favicon: !!document.querySelector('link[rel~=icon]'),
                images_without_alt: Array.from(document.images).filter(i => !i.hasAttribute('alt')).length,
                charset: document.characterSet};
    }""")
    required, advisory = [], []
    t = info["title"]
    if not t:
        required.append("Missing <title>")
    elif not 10 <= len(t) <= 70:
        advisory.append(f"Title length {len(t)} characters (recommended 10-70)")
    if not info["description"]:
        required.append("Missing or empty meta description")
    elif not 50 <= len(info["description"]) <= 160:
        advisory.append(f"Meta description length {len(info['description'])} (recommended 50-160)")
    if "width=device-width" not in info["viewport"]:
        required.append("Missing responsive viewport meta tag")
    if not info["lang"]:
        required.append("Missing lang attribute on <html>")
    if len(info["h1"]) == 0:
        required.append("No <h1> heading")
    elif len(info["h1"]) > 1:
        advisory.append(f"{len(info['h1'])} <h1> headings (one is recommended)")
    if "noindex" in info["robots"].lower():
        advisory.append("Page is marked noindex")
    for k, label in (("canonical", "canonical URL"), ("og_title", "Open Graph title"), ("og_image", "Open Graph image")):
        if not info[k]:
            advisory.append(f"Missing {label}")
    if not info["favicon"]:
        advisory.append("No favicon declared")
    if info["images_without_alt"]:
        advisory.append(f"{info['images_without_alt']} image(s) without alt text")
    strict = (mode or "").lower() == "strict"
    failures = required + (advisory if strict else [])
    names = ["Title present", "Title length 10-70", "Meta description present", "Meta description length 50-160",
             "Responsive viewport meta", "Language attribute", "Has an H1", "Single H1", "Indexable (no noindex)",
             "Canonical URL", "Open Graph title", "Open Graph image", "Favicon", "Images have alt text"]
    keys = ["Missing <title>", "Title length", "Missing or empty meta description", "Meta description length", "viewport", "lang",
            "No <h1>", "<h1> headings", "noindex", "canonical", "Open Graph title", "Open Graph image", "favicon", "alt text"]
    items = []
    for name, key in zip(names, keys):
        hit_req = next((x for x in required if key.lower() in x.lower()), None)
        hit_adv = next((x for x in advisory if key.lower() in x.lower()), None)
        items.append({"name": name, "detail": hit_req or hit_adv or "ok",
                      "status": "failed" if hit_req or (strict and hit_adv) else ("warning" if hit_adv else "passed")})
    details = {"type": "seo", "page": info, "required_issues": required, "recommendations": advisory, "checks": _checks(items)}
    if failures:
        return False, "SEO/metadata issues: " + "; ".join(failures[:6]), details
    return True, "Essential metadata present" + (f" ({len(advisory)} recommendation(s))" if advisory else ""), details


# ---------------------------------------------------------------------------------------------- security
async def audit_security(page: Page, scope: Scope, mode: str | None) -> AuditResult:
    url = page.url
    parsed = urlparse(url)
    host = parsed.hostname or ""
    # Local/sandbox hosts (localhost, docker service names, *.local) are not expected to use HTTPS.
    local = host in ("localhost", "127.0.0.1") or "." not in host or host.endswith((".local", ".internal", ".test"))
    if not scope.is_url_allowed(url):
        return False, "Current page is outside the testing scope", {"type": "security"}
    resp = await page.context.request.get(url, max_redirects=0, timeout=15000)
    h = {k.lower(): v for k, v in resp.headers.items()}
    mixed = await page.evaluate("""() => location.protocol === 'https:' ?
        performance.getEntriesByType('resource').map(r => r.name).filter(n => n.startsWith('http:')).slice(0, 10) : []""")
    # Only an https page posting to http is a downgrade; a plain-http site is already covered by the HTTPS rule.
    insecure_forms = await page.evaluate("""() => location.protocol === 'https:' ?
        Array.from(document.forms).filter(f => (f.getAttribute('action') || '').trim().toLowerCase().startsWith('http:')).length : 0""")
    required, advisory = [], []
    if parsed.scheme != "https" and not local:
        required.append("Page is not served over HTTPS")
    if parsed.scheme == "https" and "strict-transport-security" not in h:
        advisory.append("No Strict-Transport-Security (HSTS) header")
    if h.get("x-content-type-options", "").lower() != "nosniff":
        required.append("Missing X-Content-Type-Options: nosniff")
    csp = h.get("content-security-policy", "")
    if "x-frame-options" not in h and "frame-ancestors" not in csp:
        required.append("No clickjacking protection (X-Frame-Options or CSP frame-ancestors)")
    if not csp:
        advisory.append("No Content-Security-Policy header")
    if "referrer-policy" not in h:
        advisory.append("No Referrer-Policy header")
    if "server" in h and re.search(r"\d", h["server"]):
        advisory.append(f"Server header discloses version: {h['server'][:60]}")
    if "x-powered-by" in h:
        advisory.append(f"X-Powered-By discloses technology: {h['x-powered-by'][:60]}")
    if mixed:
        required.append(f"{len(mixed)} insecure (http) resource(s) loaded on an https page")
    if insecure_forms:
        required.append(f"{insecure_forms} form(s) submit over plain http")
    cookies = [c for c in await page.context.cookies(url) if parsed.scheme == "https"]
    weak_cookies = [c["name"] for c in cookies if not c.get("secure") or not c.get("httpOnly")]
    if weak_cookies:
        advisory.append(f"Cookies without Secure/HttpOnly: {', '.join(weak_cookies[:5])}")
    shown = {k: h.get(k, "") for k in ("strict-transport-security", "content-security-policy", "x-content-type-options",
                                        "x-frame-options", "referrer-policy", "permissions-policy", "server")}
    details = {"type": "security", "url": url, "headers": shown, "required_issues": required, "recommendations": advisory,
               "mixed_content": mixed}
    sec_items = [("Served over HTTPS", "HTTPS"), ("HSTS header", "Strict-Transport-Security"), ("X-Content-Type-Options: nosniff", "nosniff"),
                 ("Clickjacking protection", "clickjacking"), ("Content-Security-Policy", "Content-Security-Policy"),
                 ("Referrer-Policy", "Referrer-Policy"), ("No server version disclosure", "Server header"),
                 ("No X-Powered-By disclosure", "X-Powered-By"), ("No mixed content", "insecure (http) resource"),
                 ("Forms submit over HTTPS", "form(s) submit"), ("Secure / HttpOnly cookies", "Cookies without")]
    strict = (mode or "").lower() == "strict"
    items = []
    for name, key in sec_items:
        hr = next((x for x in required if key.lower() in x.lower()), None)
        ha = next((x for x in advisory if key.lower() in x.lower()), None)
        items.append({"name": name, "detail": hr or ha or "ok",
                      "status": "failed" if hr or (strict and ha) else ("warning" if ha else "passed")})
    details["checks"] = _checks(items)
    failures = required + (advisory if strict else [])
    if failures:
        return False, "Security issues: " + "; ".join(failures[:5]), details
    return True, "Transport and security headers OK" + (f" ({len(advisory)} recommendation(s))" if advisory else ""), details


# ---------------------------------------------------------------------------------------------- links & images
_TEL = re.compile(r"^tel:\+?[\d\s().-]{6,20}$")
_MAIL = re.compile(r"^mailto:[^@\s]+@[^@\s]+\.[^@\s]+")


def _section_fragment(frag: str) -> bool:
    """Whether "#frag" names a section of the page. "#print?share=print&nb=1" is a script's command (a share button), not
    a section id (proof run 5)."""
    return not re.search(r"[?=&/]", frag)


_VISIBLE_JS = """() => { window.__qaShown = new Set(Array.from(document.querySelectorAll('body *')).filter((e) => {
    const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== 'hidden'; })); }"""
_NEWLY_VISIBLE_JS = """() => { const was = window.__qaShown || new Set();
    return Array.from(document.querySelectorAll('body *')).filter((e) => { if (was.has(e)) return false;
      const r = e.getBoundingClientRect(); if (!(r.width > 0 && r.height > 0) || getComputedStyle(e).visibility === 'hidden') return false;
      return /^(INPUT|SELECT|TEXTAREA|BUTTON|FORM|DIALOG)$/.test(e.tagName) || (e.innerText || '').trim().length > 0; }).length; }"""


async def link_opens_in_place(page: Page, link) -> bool:
    """Whether clicking this "#name" link shows something that was hidden (a form or panel that opens in place, at the
    same address): such a link works although no element has that id (Zahrun: "Forgot password?" → #recover)."""
    try:
        before = page.url.split("#")[0]
        await page.evaluate(_VISIBLE_JS)
        await link.click(timeout=3000)
        await page.wait_for_timeout(700)
        if page.url.split("#")[0] != before:
            return True  # it leads to another page: not a dead in-page link
        return (await page.evaluate(_NEWLY_VISIBLE_JS)) > 0
    except Exception:
        return False


async def _drop_links_that_open_in_place(page: Page, missing: list[dict]) -> list[dict]:
    """Of the "#name" links without a target, keep those that really do nothing. Each is clicked on the page itself
    (an in-page link sends nothing); the page is opened again afterwards so later checks see it as it was."""
    if not missing:
        return missing
    url, kept, tried = page.url, [], 0
    for m in missing:
        if m.get("idx") is None or tried >= 12:
            kept.append(m)
            continue
        link = page.locator("a[href]").nth(m["idx"])
        try:
            if not await link.is_visible():
                continue  # a link nobody can see or click is not a dead end for a visitor
        except Exception:
            kept.append(m)
            continue
        tried += 1
        if not await link_opens_in_place(page, link):
            kept.append(m)
        try:  # the page as it was, for the next link and for the checks that follow
            await page.goto(url, wait_until="domcontentloaded", timeout=20000)
            await page.wait_for_timeout(300)
        except Exception:
            pass
    return [{k: v for k, v in m.items() if k != "idx"} for m in kept]


async def audit_links(page: Page, scope: Scope, limit: str | None) -> AuditResult:
    """Checks every link: in-scope URLs must respond < 400; tel:/mailto: must be well-formed; #anchors must exist.

    `limit` may carry the site's soft-404 fingerprint ("soft404:<title of its not-found page>"): a link that answers
    200 with that page is broken too (sites that never send 404)."""
    soft404 = ""
    if (limit or "").startswith("soft404:"):
        soft404, limit = limit[len("soft404:"):].strip(), ""
    max_checks = int(limit) if (limit or "").isdigit() else 60
    links = await page.evaluate("""() => Array.from(document.querySelectorAll('a[href]')).map((a, idx) => ({idx,
        href: a.href, raw: a.getAttribute('href'), text: (a.innerText || a.getAttribute('aria-label') || '').trim().slice(0, 60)}))""")
    anchors = set(await page.evaluate("() => Array.from(document.querySelectorAll('[id],[name]')).map(e => e.id || e.getAttribute('name'))"))
    checked: dict[str, int | str] = {}
    broken, malformed, missing_anchor, external, needs_login = [], [], [], [], []
    base = page.url.split("#")[0]
    for l in links:
        raw, href = l["raw"] or "", l["href"]
        if raw.startswith("#"):
            frag = raw[1:]
            if frag.startswith(("/", "!/")):
                continue  # a single-page app's client-side route, not an in-page anchor
            if frag and frag.lower() != "top" and frag not in anchors and _section_fragment(frag):
                missing_anchor.append({"href": raw, "text": l["text"], "idx": l["idx"]})  # "#top" always works
            continue
        if href.startswith("tel:"):
            if not _TEL.match(href.replace("%20", " ")):
                malformed.append({"href": href, "text": l["text"], "problem": "invalid phone number format"})
            continue
        if href.startswith("mailto:"):
            if not _MAIL.match(href) and not re.match(r"mailto:\?(subject|body)=", href, re.I):
                # "mailto:?subject=…&body=…" (share by email) has no address on purpose: the visitor picks one
                # (RFC 6068; proof run 5).
                malformed.append({"href": href, "text": l["text"], "problem": "invalid email address"})
            continue
        if href.startswith("javascript:") or not href.startswith(("http://", "https://")):
            continue
        target = href.split("#")[0]
        if target == base:
            frag = urlparse(href).fragment
            if frag and frag.lower() != "top" and frag not in anchors and _section_fragment(frag):
                missing_anchor.append({"href": href, "text": l["text"], "idx": l["idx"]})
            continue
        if not scope.is_url_allowed(target):
            external.append({"href": href[:200], "text": l["text"]})
            continue
        if target in checked or len(checked) >= max_checks:
            continue
        try:
            r, _, off_site = await fetch_in_scope(page.context.request, target, scope)
            checked[target] = r.status
            if off_site:
                external.append({"href": href[:200], "text": l["text"], "redirects_to": off_site[:200]})
            elif r.status in (401, 403, 407):
                needs_login.append({"href": target, "text": l["text"], "status": r.status})  # protected, not broken
            elif r.status == 405:
                pass  # "method not allowed": the address exists for another method (an API endpoint), not broken
            elif r.status >= 400:
                broken.append({"href": target, "text": l["text"], "status": r.status})
            elif soft404 and "html" in (r.headers.get("content-type") or ""):
                m = re.search(r"<title[^>]*>(.*?)</title>", (await r.text())[:20000], re.I | re.S)
                if m and _norm_title(m.group(1)) == _norm_title(soft404):
                    broken.append({"href": target, "text": l["text"], "status": f"{r.status} but shows the not-found page"})
        except Exception as exc:
            checked[target] = "error"
            broken.append({"href": target, "text": l["text"], "status": str(exc)[:80]})
    missing_anchor = await _drop_links_that_open_in_place(page, missing_anchor)
    bad_hrefs = {b["href"] for b in broken} | {m["href"] for m in malformed} | {m["href"] for m in missing_anchor}
    items = [{"name": f"{(l['text'] or l['raw'] or '')[:50]} → {l['href'][:120]}",
              "detail": "outside scope, not fetched" if any(e["href"] == l["href"][:200] for e in external) else "ok",
              "status": "failed" if (l["href"] in bad_hrefs or l["href"].split("#")[0] in bad_hrefs or l["raw"] in bad_hrefs)
              else ("warning" if any(e["href"] == l["href"][:200] for e in external) else "passed")}
             for l in links if not (l["href"] or "").startswith("javascript:")]
    details = {"type": "links", "checks": _checks(items), "total_links": len(links), "checked": len(checked), "broken": broken,
               "malformed": malformed, "missing_anchors": missing_anchor,
               "external_not_checked": external[:30], "needs_login": needs_login[:30],
               "note": "External links are listed but not requested (outside testing scope). Links answering 401/403 need a "
                       "login and are not counted as broken."}
    problems = broken + malformed + missing_anchor
    if problems:
        parts = []
        if broken:
            parts.append(f"{len(broken)} broken link(s) e.g. {broken[0]['href']} -> {broken[0]['status']}")
        if malformed:
            parts.append(f"{len(malformed)} malformed tel/mailto link(s)")
        if missing_anchor:
            parts.append(f"{len(missing_anchor)} in-page link(s) to missing sections e.g. {missing_anchor[0]['href']}")
        return False, "; ".join(parts), details
    return True, f"{len(links)} links OK ({len(checked)} fetched, {len(external)} external not fetched)", details


def _norm_title(t: str) -> str:
    import html as _html

    return re.sub(r"\s+", " ", _html.unescape(t or "")).strip().lower()


async def audit_images(page: Page, classifier=None) -> AuditResult:
    """Images the site shows that fail to load. Tracking pixels and third-party images a visitor cannot see are
    recorded as noise: a failing ad pixel is not a broken page (fixture 'store', planted noise)."""
    await _scroll_through(page)
    try:  # an image still downloading on a slow host is not a broken image: wait until every image has settled
        await page.wait_for_function("() => Array.from(document.images).every(i => i.complete)", timeout=10000)
    except Exception:
        pass
    await page.wait_for_timeout(400)
    imgs = await page.evaluate("""() => Array.from(document.images).map(i => { const r = i.getBoundingClientRect();
        return {src: (i.currentSrc || i.src || '').slice(0, 160), complete: i.complete,
        loaded: i.complete && i.naturalWidth > 0, alt: i.getAttribute('alt'), w: i.naturalWidth, h: i.naturalHeight,
        shown_w: i.clientWidth, lazy: i.loading === 'lazy', rendered: i.getClientRects().length > 0 && i.clientWidth > 0,
        box_w: Math.round(r.width), box_h: Math.round(r.height),
        attr_w: parseInt(i.getAttribute('width') || '0', 10), attr_h: parseInt(i.getAttribute('height') || '0', 10),
        visible: getComputedStyle(i).visibility !== 'hidden' && getComputedStyle(i).display !== 'none' && r.width > 0}; })""")
    # A lazy image the page never displayed (closed panel, inactive slide) is not requested by the browser: not broken.
    hidden_lazy = [i for i in imgs if not i["loaded"] and i["src"] and i["lazy"] and not i.get("rendered")]

    def origin(i: dict) -> str:
        return classifier.classify_url(i["src"], "image") if classifier is not None else "first_party"

    def is_pixel(i: dict) -> bool:
        return (0 < i["attr_w"] <= 2 and 0 < i["attr_h"] <= 2) or (i["visible"] and i["box_w"] <= 2 and i["box_h"] <= 2)

    def counts(i: dict) -> bool:
        if is_pixel(i):
            return False
        if origin(i) in ("first_party", "unknown"):
            return True
        return i["visible"] and i["box_w"] >= 24 and i["box_h"] >= 24  # a third-party image the visitor sees broken

    # Still downloading after the wait (a slow host): not judged; only an image the browser gave up on is broken.
    pending = [i for i in imgs if not i["complete"] and i["src"] and i not in hidden_lazy]
    failed = [i for i in imgs if not i["loaded"] and i["src"] and i not in hidden_lazy and i not in pending]
    broken = [i for i in failed if counts(i)]
    noise = [i for i in failed if i not in broken]
    oversized = [i for i in imgs if i["loaded"] and i["shown_w"] and i["w"] > 2.5 * i["shown_w"] and i["w"] > 1200]
    no_alt = [i for i in imgs if i["alt"] is None]

    def status(i: dict) -> tuple[str, str]:
        if i["loaded"] or not i["src"]:
            return "passed", "loaded"
        if i in hidden_lazy:
            return "passed", "not displayed (lazy, never requested)"
        if i in pending:
            return "warning", "still loading after 10 s: not judged"
        if i in noise:
            return "passed", f"failed to load, not counted ({'tracking pixel' if is_pixel(i) else origin(i).replace('_', ' ')})"
        return "failed", "failed to load"

    items = [{"name": (i["src"] or "(inline image)")[:120], "detail": status(i)[1], "status": status(i)[0]} for i in imgs]
    details = {"type": "images", "checks": _checks(items), "total": len(imgs), "broken": broken[:20],
               "not_displayed_lazy": len(hidden_lazy), "not_counted": [{"src": i["src"], "origin": origin(i),
                                                                       "pixel": is_pixel(i)} for i in noise][:20],
               "missing_alt": [i["src"] for i in no_alt][:20],
               "oversized": [{"src": i["src"], "natural_width": i["w"], "displayed_width": i["shown_w"]} for i in oversized][:10]}
    if broken:
        return False, f"{len(broken)} of {len(imgs)} image(s) failed to load, e.g. {broken[0]['src'][:100]}", details
    extra = []
    if noise:
        extra.append(f"{len(noise)} tracking pixel or hidden third-party image(s) failed, not counted")
    if no_alt:
        extra.append(f"{len(no_alt)} without alt text")
    if oversized:
        extra.append(f"{len(oversized)} much larger than displayed")
    return True, f"All {len(imgs) - len(noise)} image(s) the page shows loaded" + (f" ({'; '.join(extra)})" if extra else ""), details


# ---------------------------------------------------------------------------------------------- layout & keyboard
async def assert_no_horizontal_scroll(page: Page) -> AuditResult:
    await page.wait_for_timeout(300)
    r = await page.evaluate("""() => {
        const vw = document.documentElement.clientWidth;
        const sw = document.documentElement.scrollWidth;
        const off = [];
        if (sw > vw + 1) {
            for (const el of document.querySelectorAll('body *')) {
                const b = el.getBoundingClientRect();
                // Right-to-left pages overflow on the left (negative left), left-to-right ones on the right.
                if ((b.right > vw + 1 || b.left < -1) && b.width > 0 && getComputedStyle(el).position !== 'fixed') {
                    off.push({tag: el.tagName.toLowerCase(), id: el.id || '', cls: (el.className && el.className.baseVal === undefined ? String(el.className) : '').slice(0, 60),
                              right: Math.round(b.right), text: (el.innerText || '').trim().slice(0, 40)});
                    if (off.length >= 8) break;
                }
            }
        }
        return {viewport_width: vw, content_width: sw, offenders: off};
    }""")
    details = {"type": "layout", **r}
    if r["content_width"] > r["viewport_width"] + 1:
        return False, (f"Content is {r['content_width']}px wide in a {r['viewport_width']}px viewport "
                       f"(horizontal scrolling); widest element: {r['offenders'][0]['tag'] if r['offenders'] else 'unknown'}"), details
    return True, f"Layout fits the {r['viewport_width']}px viewport", details


async def audit_keyboard(page: Page, presses: str | None) -> AuditResult:
    n = int(presses) if (presses or "").isdigit() else 15
    await page.evaluate("() => { document.activeElement && document.activeElement.blur && document.activeElement.blur(); window.scrollTo(0,0); }")
    total_focusable = await page.evaluate("""() => Array.from(document.querySelectorAll(
        'a[href], button, input:not([type=hidden]), select, textarea, [tabindex]:not([tabindex="-1"])'))
        .filter(e => e.offsetParent !== null && !e.disabled).length""")
    stops, no_indicator = [], []
    for _ in range(min(n, max(total_focusable, 1))):
        await page.keyboard.press("Tab")
        info = await page.evaluate("""() => {
            const e = document.activeElement;
            if (!e || e === document.body) return null;
            const s = getComputedStyle(e);
            const visible = (s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) > 0) || (s.boxShadow && s.boxShadow !== 'none');
            return {tag: e.tagName.toLowerCase(), name: (e.innerText || e.getAttribute('aria-label') || e.value || '').trim().slice(0, 40),
                    focus_visible: visible};
        }""")
        if info is None:
            continue
        stops.append(info)
        if not info["focus_visible"]:
            no_indicator.append(info)
    items = [{"name": f"Tab stop {n + 1}: {st_['tag']} '{st_['name']}'", "detail": "focus visible" if st_["focus_visible"] else "no visible focus",
              "status": "passed" if st_["focus_visible"] else "failed"} for n, st_ in enumerate(stops)]
    if total_focusable and not stops:
        items = [{"name": "Tab reaches interactive elements", "detail": "no element received focus", "status": "failed"}]
    details = {"type": "keyboard", "checks": _checks(items), "focusable_elements": total_focusable, "tab_stops": stops,
               "without_visible_focus": no_indicator}
    if total_focusable and not stops:
        return False, "Keyboard Tab does not reach any interactive element", details
    if stops and len(no_indicator) > len(stops) / 2:
        return False, f"{len(no_indicator)} of {len(stops)} focused elements show no visible focus indicator (WCAG 2.4.7)", details
    return True, f"Keyboard reaches {len(stops)} element(s) with visible focus", details


async def assert_in_viewport(page: Page, locator) -> AuditResult:
    await page.wait_for_timeout(500)  # allow smooth scrolling to finish
    box = await locator.bounding_box()
    vh = await page.evaluate("() => innerHeight")
    details = {"type": "viewport", "box": box, "viewport_height": vh}
    if box is None:
        return False, "Target element is not rendered", details
    if box["y"] + box["height"] < 0 or box["y"] > vh:
        return False, f"Target element is outside the visible area (top at {round(box['y'])}px, viewport {vh}px)", details
    return True, "Target section is scrolled into view", details
