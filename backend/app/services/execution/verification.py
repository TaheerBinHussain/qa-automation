"""Self-checks that stop one platform bug from becoming a wrong report.

* Pass verification: a pass counts only if its checks observed something (an image audit on a page with no images, or
  a signed-in test that ended on a login page, proves nothing). Otherwise the result is "not checked".
* Independent confirmation: before a failure can be reported as a confirmed defect it is re-checked a second way in a
  fresh browser session: the broken resource fetched directly, the page loaded by a plain visitor, the audit measured
  again on a plain load, or the whole test repeated. If the two ways disagree, or no second way is possible, the result
  is "not checked" with the reason, never a defect.
"""
from __future__ import annotations

import re
import uuid
from typing import Any
from urllib.parse import urljoin, urlparse

AGREED, DISAGREED, NOT_POSSIBLE = "agreed", "disagreed", "not_possible"

_SCRIPT_ERR = re.compile(r"uncaught first-party script error\(s\): (.+)$", re.S)
_DOC_ERR = re.compile(r"main document returned HTTP (\d{3})|answers HTTP (\d{3}) when opened directly")
_REQ_ERR = re.compile(r"(?:required (?:script|stylesheet) failed|HTTP error observed): GET (\S+) ->")
_STATUS_ERR = re.compile(r"Expected HTTP (\d{3}) for (\S+), got (\d{3})")
# "rule": a rule-based functional check that acts and judges on its own, repeated as is on a plain load. ("rule_flow"
# depends on the steps before it and is confirmed by repeating the whole test.)
_AUDIT_TYPES = {"accessibility", "seo", "security", "performance", "keyboard", "layout", "horizontal_scroll", "rule"}


# ------------------------------------------------------------------------------------------------- pass verification
def _action(st) -> str:
    return (st.get("action") if isinstance(st, dict) else getattr(st, "action", "")) or ""


def _loc_key(st) -> str:
    loc = st.get("locator") if isinstance(st, dict) else getattr(st, "locator", None)
    if loc is None:
        return ""
    if hasattr(loc, "model_dump"):
        loc = loc.model_dump()
    return f"{loc.get('strategy')}|{loc.get('role') or ''}|{loc.get('value') or ''}"


def unchecked_pass_reason(steps: list[dict], step_results: list[dict], *, requires_auth: bool, on_login_page: bool,
                          category: str = "") -> str:
    """Why a passing test proves nothing ('' if it observed what it checks)."""
    if requires_auth and on_login_page and category not in ("authentication", "session", "security"):
        return "the test was meant for a signed-in page but ended on a login page"
    acted = [i for i, st in enumerate(steps) if (st.get("action") if isinstance(st, dict) else getattr(st, "action", ""))
             in ("click", "dblclick", "press", "select_option", "check", "uncheck", "go_back", "go_forward")]
    if acted:
        after = [e for e in step_results[acted[0] + 1:] if e and str(e.get("action", "")).startswith(("assert_", "audit_"))
                 and e.get("action") not in ("assert_http_ok", "assert_no_console_errors")]
        if after and all(e.get("non_discriminating") for e in after):
            return ("its checks after the action were already true before it (for example text that is always in the "
                    "menu), so they prove nothing about what the action did")
        # Checks only of the element the action used (still shown, same link address) say nothing about its effect
        # (release bar round 2: "Verify filtering products by category" clicked a link and checked that link).
        used = {_loc_key(steps[i]) for i in acted} - {""}
        later = [st for st in steps[acted[0] + 1:] if str(_action(st)).startswith(("assert_", "audit_"))
                 and _action(st) not in ("assert_http_ok", "assert_no_console_errors")]
        if used and later and all(_action(st) in ("assert_visible", "assert_attribute", "assert_enabled")
                                  and _loc_key(st) in used for st in later):
            return "its checks after the action only look at the element it used, not at what using it did"
    for st, entry in zip(steps, step_results):
        action = st.get("action") if isinstance(st, dict) else getattr(st, "action", "")
        if not str(action).startswith("audit_") or not entry:
            continue
        details = entry.get("details") or {}
        checks = details.get("checks") or {}
        if details.get("not_judged"):
            return f"the check could not judge: {details['not_judged']}"
        if "total" in checks and checks["total"] == 0:
            what = {"audit_images": "images", "audit_links": "links", "audit_keyboard": "focusable elements"}.get(
                str(action), "items")
            return f"the page had no {what} to check ({entry.get('description') or action})"
    return ""


# ---------------------------------------------------------------------------------------------------- pass evidence
async def observe_step(page, step, meta: dict, telemetry=None) -> str:
    """What a step that just passed observed, read from the page itself. Empty when nothing could be read."""
    a = step.action
    try:
        if a == "goto" and meta.get("observed"):
            return str(meta["observed"])  # an expected status was checked
        if a in ("assert_url", "goto", "go_back", "go_forward", "wait_for_url"):
            return page.url
        if a == "assert_title":
            return await page.title()
        if a == "assert_http_ok":
            status = getattr(telemetry, "last_document_status", None)
            return f"HTTP {status}" if status else ""
        if a == "assert_no_console_errors":
            return "no script error reported by the browser"
        if a.startswith("audit_") or a == "assert_no_horizontal_scroll":
            d = meta.get("audit") or {}
            c = d.get("checks") or {}
            if d.get("not_judged"):
                return ""
            head = f"{c.get('passed', 0)} of {c.get('total', 0)} checks" if c.get("total") else ""
            return "; ".join(x for x in (head, str(d.get("message") or "")) if x)
        if a in ("assert_text", "assert_not_text") and step.locator is None:
            if a == "assert_not_text":
                return f"the page does not show '{step.value}'"
            text = await page.inner_text("body", timeout=3000)
            want = str(step.value or "").strip().lower()
            line = next((ln.strip() for ln in text.splitlines() if want and want in ln.lower()), "")
            return line[:200] or (str(step.value) if want and want in text.lower() else "")
        if a == "assert_count":
            return f"{step.value} matching element(s)"
        used = (meta.get("locator") or {}).get("used") or ""
        seen = str(meta.get("observed") or "")  # what the check itself read: a value, a state, a status, "not shown"
        if seen:
            return f"found {used}: {seen}" if used else seen
        if used and (a.startswith("assert_") or a in ("click", "dblclick", "fill", "type", "select_option", "check",
                                                        "uncheck", "press", "hover")):
            return f"found {used}"
    except Exception:
        return ""
    return ""


# Quoted names, paired left to right ('/' to '/x/' via 'Y' is three names, not " to " and " via ").
_QUOTED = re.compile(r"(?<![A-Za-z0-9])['\"‘“]([^'\"’”]+?)['\"’”](?![A-Za-z0-9])")
_ROUTE = re.compile(r"(?<![\w'\"./:])(/[\w\-./#%~]+)")
_SMOKE = {"assert_http_ok", "assert_no_console_errors"}


def _norm(s: Any) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().lower().rstrip("….")


def pass_evidence(title: str, steps: list[dict], step_results: list[dict]) -> tuple[list[dict], str]:
    """(evidence, gap). Evidence: one entry per passed check with what it observed. Gap: why the evidence does not
    cover what the title names ('' when it does): a name in quotes that no step observed, or a page the test never
    reached. A pass with a gap is "not checked"."""
    evidence, pool, urls = [], [], []
    for st, entry in zip(steps, step_results):
        if not entry or entry.get("status") != "passed":
            continue
        a = str(st.get("action") or "")
        loc = st.get("locator") or {}
        if entry.get("url"):
            urls.append(str(entry["url"]).lower())
        pool += [st.get("value"), loc.get("value"), (entry.get("locator_used") or {}).get("used"), entry.get("observed")]
        pool += [fl.get("value") for fl in (st.get("fallback_locators") or [])[:3]]
        d = entry.get("details") or {}
        pool += [it.get("name") for it in ((d.get("checks") or {}).get("items") or [])[:40]] + [d.get("message")]
        if not a.startswith(("assert_", "audit_")) and not (a == "goto" and st.get("expect_status") is not None):
            continue  # a goto that expects a status is a check too (the not-found test)
        observed = str(entry.get("observed") or "")
        if a == "assert_url" and not observed.lower().startswith(("http://", "https://")):
            continue  # a blank or internal page is not the site (proof run 3: "leads to blank")
        if a.startswith("audit_") and (d.get("not_judged") or (d.get("checks") or {}).get("total") == 0):
            continue
        if not observed:
            continue
        evidence.append({"step": entry.get("step_index"), "check": a, "expected": str(st.get("value") or "")[:120],
                         "target": str(loc.get("value") or "")[:120], "observed": observed[:200]})
    if not evidence:
        return [], "it recorded no evidence of what it checked"
    own = [st for st in steps if str(st.get("action") or "").startswith(("assert_", "audit_"))
           and st.get("action") not in _SMOKE]
    if own and all(e["check"] in _SMOKE for e in evidence):
        # Its own checks left nothing on record: "the page loaded" is not evidence of what the title says (final
        # round 1: "panel can be closed" passed with only HTTP 200 and "no script error" on record).
        return evidence, "its own checks left no record of what they saw (only that the page loaded)"
    text = " | ".join(_norm(p) for p in pool if p)
    for term in _QUOTED.findall(title or ""):
        m = re.match(r"^(.*?)\s*\((/[^)]*)\)$", term)  # 'Page title (/route)': the route is checked below
        for part in (m.group(1) if m else term).split(" → "):
            part = _norm(part)
            if len(part) >= 2 and not part.startswith("/") and part not in text and part[:24] not in text:
                return evidence, f"its title names '{part[:50]}', but no step observed it"
    here = " ".join(urls)
    for route in _ROUTE.findall(title or ""):
        path = route.split("?")[0].rstrip(".,;:)").lower()
        if len(path) > 1 and path not in here and path.rstrip("/") not in here:
            return evidence, f"its title names the page {path}, but the test never reached it"
    return evidence, ""


# -------------------------------------------------------------------------------------------- independent confirmation
def failure_kind(raw: dict) -> tuple[str, dict]:
    """What kind of failure this is, for choosing the second way to check it: (kind, data)."""
    msg = raw.get("error_message") or ""
    steps = raw.get("steps") or []
    idx = (raw.get("failed_step_index") or 1) - 1
    details = (steps[idx].get("details") or {}) if 0 <= idx < len(steps) else {}
    t = details.get("type")
    if t == "links":  # broken, malformed or pointing at a missing section: each has its own second method
        return "links", {"broken": details.get("broken") or []}
    if t == "images" and (details.get("broken") or []):
        return "images", {"broken": details["broken"]}
    if t in _AUDIT_TYPES:
        return "audit", {"step_index": idx}
    m = _SCRIPT_ERR.search(msg)
    if m:
        return "script", {"text": m.group(1).strip()[:120]}
    m = _REQ_ERR.search(msg)
    if m:
        return "resource", {"url": m.group(1)}
    m = _DOC_ERR.search(msg)
    if m:
        return "document", {"status": int(m.group(1) or m.group(2))}
    m = _STATUS_ERR.search(msg)
    if m:
        return "status", {"expected": int(m.group(1)), "url": m.group(2).rstrip(","), "got": int(m.group(3))}
    return "functional", {}


async def fetch_in_scope(request, url: str, scope, *, timeout: int = 15000, hops: int = 5):
    """GET that follows redirects only within the scope: (response, final url, off-site address or '').

    The request API follows redirects to any host and is not covered by the browser's scope routing. A link that
    redirects to another site (a share button to Facebook, a course to Udemy) is judged by the site's own answer, the
    redirect; the other site is never contacted, and what it would answer a robot is not the site's defect (release bar
    round 2, site 1: Facebook answered 400 and five working share links were reported broken)."""
    r = None
    for _ in range(hops + 1):
        r = await request.get(url, timeout=timeout, max_redirects=0)
        loc = (r.headers or {}).get("location")
        if not (300 <= r.status < 400 and loc):
            return r, url, ""
        nxt = urljoin(url, loc)
        if scope is not None and not scope.is_url_allowed(nxt):
            return r, url, nxt
        url = nxt
    return r, url, ""


async def _fetch(context, url: str, scope=None) -> tuple[int | None, str, str, bytes]:
    """(status, content type, final url, body) via the session's own request API, or (None, ...). A redirect off the
    site counts as a normal answer (status 200, no body)."""
    try:
        r, final, off_site = await fetch_in_scope(context.request, url, scope, timeout=20000)
        if off_site:
            return 200, "redirect", off_site, b""
        body = await r.body()
        return r.status, (r.headers or {}).get("content-type", ""), final, body[:200000]
    except Exception:
        return None, "", "", b""


def _title(body: bytes) -> str:
    m = re.search(rb"<title[^>]*>(.*?)</title>", body[:20000], re.I | re.S)
    return re.sub(r"\s+", " ", m.group(1).decode("utf-8", "replace")).strip().lower() if m else ""


async def check_resources(context, kind: str, data: dict, page_url: str, scope=None) -> tuple[str, str]:
    """Links and images: fetch each failing address directly. Agreed when at least one still fails the same way."""
    items = data.get("broken") or []
    soft_title = None
    for item in items[:10]:
        url = urljoin(page_url, item.get("href") or item.get("src") or item.get("name") or "")
        if not url.startswith(("http://", "https://")):
            continue
        status, ctype, _, body = await _fetch(context, url, scope)
        if status is None or ctype == "redirect":
            continue
        if kind == "images":
            if status >= 400 or not body or ("image" not in ctype and "svg" not in ctype and "octet" not in ctype):
                return AGREED, f"fetched {url} directly: HTTP {status} {ctype or 'no content type'}"
            continue
        if status >= 400 and status not in (401, 403, 405, 407):
            return AGREED, f"fetched {url} directly: HTTP {status}"
        if "not-found page" in str(item.get("status", "")):
            if soft_title is None:  # the site's own not-found page, fetched independently
                p = urlparse(page_url)
                _, _, _, nf = await _fetch(context, scope=scope, url=f"{p.scheme}://{p.netloc}/qa-check-{uuid.uuid4().hex[:8]}")
                soft_title = _title(nf)
            if soft_title and _title(body) == soft_title:
                return AGREED, f"fetched {url} directly: it shows the site's not-found page"
    return DISAGREED, "fetched each failing address directly and it loaded normally"


async def check_document(context, data: dict, url: str, scope=None) -> tuple[str, str]:
    status, _, _, _ = await _fetch(context, url, scope)
    if status is None:
        return NOT_POSSIBLE, "the page could not be fetched again"
    if status >= 400 and status != 429:
        return AGREED, f"fetched {url} directly: HTTP {status}"
    return DISAGREED, f"fetched {url} directly: HTTP {status}"


async def check_resource(context, data: dict, scope=None) -> tuple[str, str]:
    status, _, _, _ = await _fetch(context, data["url"], scope)
    if status is not None and status >= 400:
        return AGREED, f"fetched {data['url']} directly: HTTP {status}"
    return (DISAGREED, f"fetched {data['url']} directly: HTTP {status}") if status else \
        (NOT_POSSIBLE, "the file could not be fetched again")


async def check_status(context, data: dict, scope=None) -> tuple[str, str]:
    """A page that answered with the wrong status in the browser, asked for again by a plain request."""
    status, _, _, _ = await _fetch(context, data["url"], scope)
    if status is None:
        return NOT_POSSIBLE, "the address could not be fetched again"
    return (DISAGREED if status == data["expected"] else AGREED), f"requested {data['url']} directly, without a browser page: HTTP {status}"


def describe(result: str, method: str) -> dict[str, Any]:
    return {"independent": result, "method": method[:300]}
