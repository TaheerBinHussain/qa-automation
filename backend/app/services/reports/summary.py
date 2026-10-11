"""The single source of truth for every number the report prints (audit items 19, 20, 22, 24).

Each final result gets exactly one outcome bucket. Severity is derived from priority and outcome by fixed rules, so
identical tests always get identical severity, and only confirmed application defects carry one. The cover, the
executive summary, the verdict, the areas and the inventory all read their counts from `headline_counts`, and
`consistency_errors` checks that they agree.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any

PASSED = "passed"
DEFECT = "application_defect"
TEST_ISSUE = "test_issue"
ENVIRONMENT = "environment"
BLOCKED = "blocked"
NEEDS_REVIEW = "needs_review"
SKIPPED = "skipped"
# The platform could not prove the result either way: a pass that observed nothing, or a failure an independent
# re-check did not reproduce (or could not repeat). Never counted as a pass or as a defect.
NOT_CHECKED = "not_checked"
# A failure that the independent verifier (a different method, a fresh browser) did not reproduce, could not re-check, or
# has no second method for. Listed separately; never in the score, the verdict or the defect counts.
POSSIBLE = "possible_issue"
BUCKETS = (PASSED, DEFECT, POSSIBLE, NEEDS_REVIEW, NOT_CHECKED, TEST_ISSUE, BLOCKED, ENVIRONMENT, SKIPPED)
BUCKET_LABELS = {PASSED: "Passed", DEFECT: "Confirmed application defects", POSSIBLE: "Possible issues (not verified)",
                 NEEDS_REVIEW: "Needs review",
                 NOT_CHECKED: "Not checked (could not be proven)", TEST_ISSUE: "Test issues (fix the test)",
                 BLOCKED: "Blocked (could not run)", ENVIRONMENT: "Environment / noise", SKIPPED: "Skipped"}

_BASE_SEVERITY = {"P0": "Critical", "P1": "High", "P2": "Medium", "P3": "Low"}
_ORDER = ["Low", "Medium", "High", "Critical"]
# Checks that only prove the page loaded without errors.
SMOKE_ONLY_CHECKS = {"assert_http_ok", "assert_no_console_errors"}

# Fallback when a failure has no analysis yet: never "application defect" by default.
_BUCKET_BY_ERROR_TYPE = {"Locator": TEST_ISSUE, "Scope": TEST_ISSUE, "Unverified": NEEDS_REVIEW, "Intermittent": NEEDS_REVIEW,
                         "Environment": ENVIRONMENT,
                         "Quality": DEFECT}


# A person's decision on a "needs review" result (ResultReview): the site is wrong, or the test is.
REVIEW_BUCKETS = {"defect": "application_defect", "test_issue": "test_issue"}


def outcome_bucket(row: dict) -> str:
    """The bucket, after the self-checks: an unproven pass or an unconfirmed defect is "not checked"."""
    bucket = _platform_bucket(row)
    v = row.get("verification") or {}
    if bucket == PASSED and v.get("pass_checked") is False:
        return NOT_CHECKED
    if bucket == DEFECT and v.get("independent") != "agreed" and \
            (row.get("review") or {}).get("decision") != "defect":  # a person's decision stands
        # Confirmed only when a verifier reproduced it by a different method. Anything else (not reproduced, could not
        # be re-checked, no second method, or never verified) is a possible issue.
        return POSSIBLE
    return bucket


def not_checked_reason(row: dict) -> str:
    v = row.get("verification") or {}
    if v.get("pass_checked") is False:
        return f"Not checked: {v.get('reason')}."
    return ""


_WHY = {"disagreed": "a second check by a different method did not reproduce it",
        "not_possible": "it could not be checked a second way",
        "no_verifier": "there is no second method for this kind of finding",
        "": "it was not verified"}


def unverified_reason(result: str, method: str = "") -> str:
    return f"Not verified: {_WHY.get(result or '', _WHY[''])}" + (f" ({method})" if method else "") + "."


def _finding_results(row: dict) -> tuple[dict[str, dict], dict | None]:
    v = row.get("verification") or {}
    by_id = {f.get("id", ""): f for f in v.get("findings") or []}
    return by_id, by_id.get("*")


def _finding_for(row: dict, key: str) -> dict | None:
    """The verifier's result for one cause of this row (matched by the finding's own id, or the row-wide '*')."""
    by_id, star = _finding_results(row)
    kind, _, rest = key.partition("|")
    ident = rest.split("|")[0] if kind == "a11y" else rest
    return by_id.get(ident) or star


def possible_issues(rows: list[dict]) -> list[dict]:
    """Everything reported but not verified: whole results in the possible-issue bucket, and the unverified findings
    of results that have at least one verified finding. Never part of the score or the verdict."""
    out = []
    for r in rows:
        v = r.get("verification") or {}
        if r.get("bucket") == POSSIBLE:
            fs = v.get("findings") or [{}]
            for key, label in _raw_causes({**r, "bucket": DEFECT}):
                f = _finding_for(r, key) or (fs[0] if len(fs) == 1 else {"result": v.get("independent", ""), "method": v.get("method", "")})
                out.append({"test_id": r["test_id"], "title": r.get("title", ""), "what": label, "url": r.get("url", ""),
                            "reason": unverified_reason(f.get("result", ""), f.get("method", ""))})
        elif r.get("bucket") == DEFECT and (r.get("review") or {}).get("decision") != "defect":
            for key, label in _raw_causes(r):
                f = _finding_for(r, key)
                if f is not None and f.get("result") != "agreed":
                    out.append({"test_id": r["test_id"], "title": r.get("title", ""), "what": label, "url": r.get("url", ""),
                                "reason": unverified_reason(f.get("result", ""), f.get("method", ""))})
    return out


def _platform_bucket(row: dict) -> str:
    status = row.get("status")
    if status == "PASSED":
        return PASSED
    if status == "SKIPPED":
        return SKIPPED
    if status == "ENVIRONMENT":
        return ENVIRONMENT
    review = row.get("review") or {}
    if review.get("decision") in REVIEW_BUCKETS:  # a person decided what the platform could not
        return REVIEW_BUCKETS[review["decision"]]
    bucket = ((row.get("ai") or {}).get("bucket") or "")
    if bucket:
        return bucket
    if status == "BLOCKED":
        return BLOCKED
    return _BUCKET_BY_ERROR_TYPE.get(row.get("error_type", ""), NEEDS_REVIEW)


def derived_severity(priority: str, bucket: str, *, security_finding: bool = False) -> str:
    """Deterministic: priority sets the base, a confirmed security finding raises it one step. Only confirmed
    application defects have a severity; test issues, noise and open questions are not product severities."""
    if bucket != DEFECT:
        return ""
    idx = _ORDER.index(_BASE_SEVERITY.get(priority, "Medium"))
    if security_finding:
        idx = min(len(_ORDER) - 1, idx + 1)
    return _ORDER[idx]


def is_smoke_only(row: dict) -> bool:
    """A pass that only proves the page loaded without errors (no behaviour was checked)."""
    checks = [s["action"] for s in row.get("step_log", []) if s.get("is_check")]
    return bool(checks) and set(checks) <= SMOKE_ONLY_CHECKS


def annotate(rows: list[dict]) -> list[dict]:
    """Attach bucket, derived severity and smoke-only flag to every row (in place).

    One cause, one severity: a cause seen on several pages takes the highest severity among them, and every page that
    shows it carries at least that severity (the header issue is not High on the home page and Medium elsewhere)."""
    for r in rows:
        r["bucket"] = outcome_bucket(r)
        r["severity"] = r["base_severity"] = derived_severity(
            r.get("priority", "P2"), r["bucket"], security_finding=bool((r.get("ai") or {}).get("security_finding")))
        r["smoke_only"] = r["bucket"] == PASSED and is_smoke_only(r)
    causes = distinct_causes(rows)
    for r in rows:
        for key, _ in defect_causes(r):
            if _ORDER.index(causes[key]["severity"]) > _ORDER.index(r["severity"]):
                r["severity"] = causes[key]["severity"]
    return rows


_METRIC = {"ttfb_ms": "Time to first byte", "dcl_ms": "DOM ready", "load_ms": "Full load", "lcp_ms": "Largest contentful paint",
           "weight_kb": "Page weight", "requests": "Own requests"}
_UNIT = {"ttfb_ms": " ms", "dcl_ms": " ms", "load_ms": " ms", "lcp_ms": " ms", "weight_kb": " KB"}


def defect_causes(row: dict) -> list[tuple[str, str]]:
    """The CONFIRMED causes behind a defect, as (key, label): of everything the failing check reported, only the
    findings its verifier reproduced. The others are possible issues (see `possible_issues`)."""
    causes = _raw_causes(row)
    if (row.get("review") or {}).get("decision") == "defect" or not (row.get("verification") or {}).get("findings"):
        return causes  # a person's decision, or a result verified as a whole
    return [(k, lbl) for k, lbl in causes if (_finding_for(row, k) or {}).get("result") == "agreed"]


def _raw_causes(row: dict) -> list[tuple[str, str]]:
    """The distinct causes a failing check reported, as (key, label). An audit finding splits into its individual
    problems (one accessibility rule on one element, one exceeded budget metric, one missing tag); the same problem on
    eight pages is one cause. Other defects are one cause per analysis cluster."""
    if row.get("bucket") != DEFECT:
        return []
    msg = row.get("error_message") or ""
    m = _SCRIPT_ERR.search(msg)
    if m:
        text = re.sub(r"\d+", "#", m.group(1).strip())[:160]
        return [(f"script|{text}", f"Uncaught script error: {m.group(1).strip()[:160]}")]
    m = _RENDERED_ERR.search(msg)
    if m:  # one hosting behaviour, however many pages show it
        return [(f"http|rendered {m.group(1)}", f"Pages answer HTTP {m.group(1)} when opened directly, although the app shows them")]
    m = _DOC_ERR.search(msg)
    if m:
        from urllib.parse import urlparse

        pu = urlparse(row.get("url") or row.get("target_url") or "")
        path = (pu.path or "/") + ("#" + pu.fragment if pu.fragment.startswith("/") else "")
        return [(f"http|document {path} {m.group(1)}", f"Page {path} answers HTTP {m.group(1)}")]
    m = _HTTP_ERR.search(msg)
    if m:
        return [(f"http|{m.group(1)} {m.group(2)} {m.group(3)}", f"Request fails: {m.group(1)} {m.group(2)} -> {m.group(3)}")]
    a = row.get("audit") or {}
    t = a.get("type")
    if t == "accessibility" and a.get("violations"):
        return [(f"a11y|{v.get('id')}|{((v.get('samples') or [{}])[0] or {}).get('target', '')}", v.get("help") or v.get("id", ""))
                for v in a["violations"]]
    if t == "performance" and a.get("over_budget"):
        return [(f"perf|{o['metric']}", f"{_METRIC.get(o['metric'], o['metric'])}: {o.get('value')}"
                 f"{_UNIT.get(o['metric'], '')} (budget {o.get('budget')}{_UNIT.get(o['metric'], '')})") for o in a["over_budget"]]
    if t in ("seo", "security") and a.get("required_issues"):
        return [(f"{t}|{i}", i) for i in a["required_issues"]]
    if t == "links" and (a.get("broken") or a.get("malformed") or a.get("missing_anchors")):
        return [(f"links|{x.get('href')}", f"Broken link: {x.get('href')} ({x.get('status') or x.get('problem') or 'missing section'})")
                for x in (a.get("broken") or []) + (a.get("malformed") or []) + (a.get("missing_anchors") or [])]
    if t == "images" and a.get("broken"):
        return [(f"images|{x.get('src')}", f"Image fails to load: {x.get('src')}") for x in a["broken"]]
    # The same first-party script error or failing request seen by several tests (a page-load test and a navigation
    # test that lands on the same page) is one cause, keyed by the error itself.
    key = (row.get("ai") or {}).get("cluster_key") or row.get("signature") or row["test_id"]
    return [(f"cluster|{key}", row.get("title", ""))]


_DOC_ERR = re.compile(r"main document returned HTTP (\d{3})")
_RENDERED_ERR = re.compile(r"answers HTTP (\d{3}) when opened directly")
_SCRIPT_ERR = re.compile(r"uncaught first-party script error\(s\): (.+)$", re.S)
_HTTP_ERR = re.compile(r"HTTP error observed: (GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)?\s*(?:https?://[^/\s]+)?(\S+?)\s*->\s*(\S+)")


class _Causes(dict):
    """Causes by key. A cause merged into another (a broken link into the page it points at) is still found by its
    own key, but is neither counted nor listed twice."""

    def __init__(self) -> None:
        super().__init__()
        self.same_as: dict[str, str] = {}

    def __missing__(self, key: str) -> dict:
        return self[self.same_as[key]]

    def get(self, key, default=None):  # noqa: ANN001
        return super().get(self.same_as.get(key, key), default)


def distinct_causes(rows: list[dict]) -> dict[str, dict]:
    """cause key -> {label, tests, priority weight (highest), severity (highest)} over all confirmed defects."""
    weights = {"P0": 4, "P1": 3, "P2": 2, "P3": 1}
    out: dict[str, dict] = _Causes()
    for r in rows:
        for key, label in defect_causes(r):
            c = out.setdefault(key, {"key": key, "label": label, "tests": [], "weight": 0, "severity": ""})
            c["tests"].append(r["test_id"])
            c["weight"] = max(c["weight"], weights.get(r.get("priority", "P2"), 2))
            # From each affected test's own priority, not from severities other causes lifted it to.
            sev = r.get("base_severity", r["severity"])
            if _ORDER.index(sev) > (_ORDER.index(c["severity"]) if c["severity"] else -1):
                c["severity"] = sev
    # A page that answers an error is one cause, whether a test opened it or the link audit followed a link to it
    # (final round 1: three missing footer pages were counted as six causes).
    from urllib.parse import urlparse

    def _path(u: str) -> str:
        pu = urlparse(u or "")
        return (pu.path or "/") + ("#" + pu.fragment if pu.fragment.startswith("/") else "")

    pages = {key.split(" ")[1]: key for key in out if key.startswith("http|document ") and len(key.split(" ")) == 3}
    for key in [k for k in out if k.startswith("links|http")]:
        doc = pages.get(_path(key[len("links|"):]))
        if doc and re.search(rf"\(({re.escape(doc.split(' ')[2])})\)", out[key]["label"]):
            link, page = out.pop(key), out[doc]
            out.same_as[key] = doc  # a row asking by the link's own key gets the page's cause
            page["tests"] += [t for t in link["tests"] if t not in page["tests"]]
            page["weight"] = max(page["weight"], link["weight"])
            if _ORDER.index(link["severity"] or "Low") > _ORDER.index(page["severity"] or "Low"):
                page["severity"] = link["severity"]
    for key, c in out.items():
        if key.startswith("http|rendered"):
            c["severity"] = "Low"  # visitors see the page; monitoring, bookmarks and link checkers see an error
        elif key.startswith("links|#"):
            c["severity"] = "Low"  # an in-page link to a section that does not exist: it goes nowhere, nothing breaks
    return out


def headline_counts(rows: list[dict]) -> dict[str, Any]:
    """Every count the report shows, computed once from the annotated rows."""
    by_bucket = Counter(r["bucket"] for r in rows)
    defects = [r for r in rows if r["bucket"] == DEFECT]
    sev = Counter(r["severity"] for r in defects)
    evaluated = by_bucket[PASSED] + by_bucket[DEFECT]
    causes = distinct_causes(rows)
    return {
        "total": len(rows),
        "by_bucket": {b: by_bucket.get(b, 0) for b in BUCKETS},
        "by_status": dict(Counter(r["status"] for r in rows)),
        "defects_by_severity": {s: sev.get(s, 0) for s in ("Critical", "High", "Medium", "Low")},
        "critical_defects": sev.get("Critical", 0),
        "p0_defects": sum(1 for r in defects if r.get("priority") == "P0"),
        "security_findings": sum(1 for r in defects if (r.get("ai") or {}).get("security_finding")),
        "smoke_only_passes": sum(1 for r in rows if r.get("smoke_only")),
        "behaviour_passes": by_bucket[PASSED] - sum(1 for r in rows if r.get("smoke_only")),
        # Tests whose outcome says something about the product (a pass or a confirmed defect).
        "evaluated": evaluated,
        "distinct_defect_causes": len(causes),
        # The verdict counts causes, not tests or pages (the same header issue on 8 pages is one issue).
        "causes_by_severity": {sv: sum(1 for c in causes.values() if c["severity"] == sv)
                               for sv in ("Critical", "High", "Medium", "Low")},
        "critical_causes": sum(1 for c in causes.values() if c["severity"] == "Critical"),
        "p0_causes": sum(1 for c in causes.values() if c["weight"] == 4),
    }


def consistency_errors(data: dict) -> list[str]:
    """Headline numbers must equal the inventory; key findings must be confirmed defects (audit item 20)."""
    errors: list[str] = []
    inv = data.get("test_inventory", [])
    hc = data.get("headline", {})
    inv_buckets = Counter(t["bucket"] for t in inv)
    if hc.get("total") != len(inv):
        errors.append(f"headline total {hc.get('total')} != inventory {len(inv)}")
    for b, n in (hc.get("by_bucket") or {}).items():
        if inv_buckets.get(b, 0) != n:
            errors.append(f"headline {b} {n} != inventory {inv_buckets.get(b, 0)}")
    inv_sev = Counter(t["severity"] for t in inv if t["bucket"] == DEFECT)
    for s, n in (hc.get("defects_by_severity") or {}).items():
        if inv_sev.get(s, 0) != n:
            errors.append(f"headline {s} defects {n} != inventory {inv_sev.get(s, 0)}")
    if any(t["severity"] for t in inv if t["bucket"] != DEFECT):
        errors.append("a result that is not a confirmed defect carries a severity")
    defect_ids = {t["test_id"] for t in inv if t["bucket"] == DEFECT}
    for f in (data.get("overview") or {}).get("key_findings", []):
        stray = set(f.get("tests", [])) - defect_ids
        if stray:
            errors.append(f"key finding '{f.get('headline')}' lists tests that are not confirmed defects: {sorted(stray)}")
    v = (data.get("overview") or {}).get("verdict") or {}
    for n, what in ((hc.get("critical_causes"), "critical"), (hc.get("p0_causes"), "P0")):
        m = re.search(rf"(\d+) {what}", v.get("reason", ""))
        if m and int(m.group(1)) != n:
            errors.append(f"verdict says {m.group(1)} {what} but the inventory has {n}")
    return errors


# ---------------- presentation helpers (items 27, 29) ----------------
_PLACEHOLDERS = [
    (re.compile(r"\{\{\s*unique\.email\s*\}\}"), "a unique test email address"),
    (re.compile(r"\{\{\s*unique\.username\s*\}\}"), "a unique test username"),
    (re.compile(r"\{\{\s*unique\.id\s*\}\}"), "a unique test id"),
    (re.compile(r"\{\{\s*credential\.username\s*\}\}"), "the test account's username"),
    (re.compile(r"\{\{\s*credential\.password\s*\}\}"), "the test account's password"),
    (re.compile(r"\{\{\s*run\.id\s*\}\}"), "the run id"),
    (re.compile(r"\{\{\s*base_url\s*\}\}"), "the site address"),
]
_REPEAT = re.compile(r"\{\{\s*repeat:(.?):(\d+)\s*\}\}")
_RANDOM = re.compile(r"\{\{\s*random\.string:(\d+)\s*\}\}")
_TEST_DATA = re.compile(r"\{\{\s*test_data\.([\w.]+)\s*\}\}")


def humanize(text: Any, test_data: dict | None = None) -> str:
    """Readable text for placeholders resolved at run time ({{unique.email}} -> 'a unique test email address')."""
    s = "" if text is None else str(text)
    if "{{" not in s:
        return s
    for rx, label in _PLACEHOLDERS:
        s = rx.sub(label, s)
    s = _REPEAT.sub(lambda m: f"{m.group(2)} × '{m.group(1) or 'a'}'", s)
    s = _RANDOM.sub(lambda m: f"{m.group(1)} random letters", s)
    s = _TEST_DATA.sub(lambda m: str((test_data or {}).get(m.group(1), m.group(1))), s)
    return s


def concise_actual(actual: str, error_message: str = "", limit: int = 220) -> str:
    """What was observed, short: a page-text dump becomes 'not shown' plus a short excerpt (TC-0084)."""
    a = re.sub(r"\s+", " ", actual or "").strip()
    if len(a) <= limit:
        return a
    expected = re.search(r"['\"]([^'\"]{1,80})['\"]", error_message or "")
    head = f"Not shown: {expected.group(1)!r}. " if expected and "contain" in (error_message or "") else ""
    room = max(40, limit - len(head) - 40)
    return f"{head}Page text (start): {clip(a, room)}"


def clip(text: Any, limit: int = 300) -> str:
    """Shortened at a word boundary, never mid-word."""
    s = "" if text is None else str(text)
    if len(s) <= limit:
        return s
    cut = s[:limit - 1]
    space = cut.rfind(" ")
    if space > limit * 0.6:
        cut = cut[:space]
    return cut.rstrip(" ,;:-") + "…"
