"""Application Discovery Engine (spec §5).

Crawls from the supplied URL within the configured scope, builds a structured,
normalized Application Map JSON artifact: pages/routes, titles, visible text,
interactive elements with stable locators, forms with observable validation,
links/navigation graph, console errors, network/API calls and candidate journeys.

Safety: never clicks destructive controls, never follows logout links, never
leaves the allowlist (enforced by request interception), respects robots.txt
when configured, and only probes validation in-page without submitting unless
form probing is authorized for non-destructive forms.
"""
from __future__ import annotations

import asyncio
import json
import hashlib
import logging
import random
import re
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable
from urllib import robotparser
from urllib.parse import urldefrag, urljoin, urlparse

import httpx
from playwright.async_api import Page, async_playwright

from app.core.redaction import redact_text
from app.schemas.domain import APP_MAP_SCHEMA_VERSION
from app.services.discovery.extract import EXTRACT_JS, PROBE_VALIDATION_JS
from app.services.discovery.sitekind import site_profile
from app.services.discovery.crawlcontrol import NOT_FOUND_TEXT, TrapGuard, is_error_page, canonical_url, parse_sitemap, sitemap_urls_from_robots
from app.services.execution.access import detect_wall
from app.services.execution.baseline import console_signature, learn as learn_baseline, request_signature, \
    signatures as baseline_signatures
from app.services.execution.browser import (
    scroll_to_load,
    wait_for_stable,
    AuthConfig,
    PageTelemetry,
    launch_browser,
    new_isolated_context,
    perform_form_login,
)
from app.services.execution.origin import OriginClassifier, OriginRules
from app.services.execution.overlays import OverlayPolicy, handle_overlays
from app.services.scope import Scope, summarize_blocked

logger = logging.getLogger(__name__)

LOGOUT_RE = re.compile(r"(log[-_ ]?out|sign[-_ ]?out|logoff)", re.I)
SKIP_EXT_RE = re.compile(r"\.(pdf|zip|gz|tar|rar|7z|exe|dmg|msi|jpg|jpeg|png|gif|svg|webp|ico|mp4|mp3|wav|avi|mov|woff2?|ttf|eot|css|js|map|xml|json|csv|xlsx?|docx?|pptx?)$", re.I)
DESTRUCTIVE_PATH_RE = re.compile(r"/(delete|remove|destroy|drop|unsubscribe|deactivate|cancel|purge|loeschen|löschen|supprimer|"
                                 r"eliminar|borrar|excluir|verwijderen)(/|$|\?)|[?&](action|op|do|cmd)=(delete|remove|"
                                 r"destroy|unsubscribe|logout|cancel)\b", re.I)


@dataclass
class DiscoveryConfig:
    start_url: str
    allowed_domains: list[str]
    excluded_paths: list[str] = field(default_factory=list)
    max_pages: int = 25
    max_depth: int = 3
    respect_robots: bool = True
    allow_form_probing: bool = True
    allow_destructive: bool = False
    browser: str = "chromium"
    viewport: tuple[int, int] = (1366, 768)
    auth: AuthConfig | None = None
    page_timeout_ms: int = 30000
    capture_screenshots: bool = True
    allow_private: bool = True
    explore_interactions: bool = True
    max_interactions: int = 24  # safe clicks per page to reveal dynamic UI (menus, modals, carts, tabs)
    origin_rules: dict = field(default_factory=dict)  # project.settings["origin_rules"], see execution/origin.py
    allow_static_assets: bool = True  # fonts, styles, scripts, images from other hosts (see Scope.allow_static_assets)
    allow_site_family: bool = True  # the page's requests to its own sister hosts (see Scope.allow_site_family)
    # Pause before every page load and exploration reload (production targets: see execution/safety.py).
    page_delay_ms: int = 0
    # Crawl control (crawlcontrol.py): visit a few pages per template, stop after the time budget, seed from sitemaps.
    samples_per_template: int = 3
    max_query_variants: int = 3
    max_seconds: int = 900
    use_sitemap: bool = True
    max_sitemap_urls: int = 2000
    overlays: dict = field(default_factory=dict)  # project settings["overlays"] (execution/overlays.py)


ProgressCb = Callable[[int, str], Awaitable[None] | None]
CancelCb = Callable[[], bool]
ScreenshotSink = Callable[[str, bytes], str]  # (page_key, png) -> object key


def normalize_url(url: str) -> str:
    url, frag = urldefrag(url)
    route = frag if frag.startswith(("/", "!/")) and frag.strip("/!") else ""  # "#/settings": a client-side route
    p = urlparse(url)
    path = p.path or "/"
    # The trailing slash is kept: many servers route /a/ and /a differently (one of them can be a 404).
    # Drop volatile tracking parameters for dedup; keep other query params (they can change content).
    query = "&".join(sorted(q for q in p.query.split("&") if q and not q.lower().startswith(("utm_", "fbclid", "gclid"))))
    return f"{p.scheme}://{(p.netloc or '').lower()}{path}" + (f"?{query}" if query else "") + (f"#{route}" if route else "")


def route_of(url: str) -> str:
    p = urlparse(url)
    route = p.fragment if p.fragment.startswith(("/", "!/")) and p.fragment.strip("/!") else ""
    return (p.path or "/") + (f"?{p.query}" if p.query else "") + (f"#{route}" if route else "")


def classify_page(extracted: dict, url: str) -> list[str]:
    """Classify a page from its own content (title, headings, path, forms, inputs) — not shared navigation."""
    kinds: set[str] = set()
    title = re.split(r"\s[|\-–—]\s", extracted.get("title", ""))[0]
    path = urlparse(url).path.lower()
    text = (title + " " + " ".join(h["text"] for h in extracted.get("headings", [])) + " " + path).lower()
    forms = extracted.get("forms", [])
    elements = extracted.get("elements", [])
    fields = [e for e in elements if e.get("tag") in ("input", "textarea", "select")]
    field_names = " ".join((e.get("field_name", "") + " " + e.get("label", "")).lower() for e in fields)
    if any(f.get("password_fields", 0) >= 2 for f in forms) or (re.search(r"sign ?up|register|create (an )?account", text) and forms):
        kinds.add("registration")
    elif any(f.get("has_password") for f in forms):
        kinds.add("login")
    if any(e.get("input_type") == "search" for e in fields) or re.search(r"\b(q|query|search)\b", field_names):
        kinds.add("search")
    if re.search(r"checkout|payment|billing|shipping", text) or re.search(r"\bcard\b|cvv|expiry", field_names):
        kinds.add("checkout")
    if re.search(r"\bcart\b|basket", text):
        kinds.add("cart")
    if re.search(r"profile|account settings|my account|settings", text):
        kinds.add("profile")
    if re.search(r"contact|support|feedback", text) and forms:
        kinds.add("contact")
    if any(e.get("is_logout") for e in elements):
        kinds.add("authenticated_area")
    btn_text = " ".join(e.get("accessible_name", "").lower() for e in elements if e.get("element_type") == "button")
    if re.search(r"\b(add|new|create)\b", btn_text) and re.search(r"\b(edit|update|delete|remove)\b", btn_text):
        kinds.add("crud")
    if re.search(r"dashboard|overview", text):
        kinds.add("dashboard")
    if re.search(r"products?|catalog|items?\b", text) or re.search(r"add to (cart|basket|bag)", btn_text):
        kinds.add("catalog")
    if path in ("", "/"):
        kinds.add("home")
    if forms and not kinds - {"authenticated_area", "home"}:
        kinds.add("form")
    return sorted(kinds) or ["content"]


FORM_PURPOSES = ("login", "registration", "search", "newsletter", "contact", "add_to_cart", "filter", "other")


def form_purpose(form: dict, fields: list[dict]) -> str:
    """What a form is for, from its own fields, action and submit control (never from the page it sits on:
    a footer newsletter on /cart is still a newsletter form, not a 'cart form')."""
    action = (form.get("action") or "").lower()
    text = " ".join([action, form.get("id_attr", ""), form.get("name", ""), form.get("submit_text", ""),
                     form.get("submit_name", ""), form.get("text_excerpt", "")[:200]]).lower()
    types = [(f.get("input_type") or f.get("tag") or "").lower() for f in fields]
    names = " ".join(f"{f.get('field_name', '')} {f.get('label', '')} {f.get('accessible_name', '')}" for f in fields).lower()
    pw = form.get("password_fields", 0)
    if pw >= 2:
        return "registration"
    # A sign-in form is small: a name, a password, perhaps a code or "remember me". A long form that happens to have a
    # password field among drinks, colours and a message is not one (final round 1: practice-automation's form-fields
    # page got "Login form requires both fields").
    others = [t for t in types if t not in ("password", "hidden", "checkbox", "submit", "button", "image", "reset")]
    if pw == 1 and len(others) <= 2 and not any(t in ("textarea", "radio", "file", "range") for t in others):
        # A login form often links to "Create account" (Shopify does): one password field means login.
        return "login" if not re.search(r"\b(confirm|repeat|retype) password\b", text) else "registration"
    if re.search(r"\b(sign ?up|register|create (an )?account)\b", text) and len(fields) >= 2:
        return "registration"
    if "search" in types or re.search(r"/search\b|\bsearch\b", action) or re.search(r"\b(q|query|search)\b", names):
        return "search"
    if re.search(r"/cart/add|add[ _-]?to[ _-]?(cart|bag|basket)", text):
        return "add_to_cart"
    visible_inputs = [t for t in types if t not in ("checkbox", "radio", "hidden")]
    if re.search(r"newsletter|subscribe|mailing list", text) and len(visible_inputs) <= 2:
        return "newsletter"
    if re.search(r"contact|enquiry|inquiry|support|feedback|message", text) and len(fields) >= 2:
        return "contact"
    if fields and all(t in ("checkbox", "radio", "range", "number", "select") for t in types) and not form.get("submit_text"):
        return "filter"
    return "other"


def form_signature(form: dict) -> str:
    """Identity of a form across pages: action (path + #fragment), control names/types and submit label."""
    action = re.sub(r"^https?://[^/]+", "", (form.get("action") or "").strip().lower())
    basis = f"{action}|{form.get('control_signature', '')}|{(form.get('submit_name') or form.get('submit_text') or '').lower()}"
    return hashlib.sha256(basis.encode()).hexdigest()[:16]


def mark_global_forms(pages: list[dict]) -> list[dict]:
    """Forms repeated on many pages (footer newsletter, header search) are one feature, tested once.

    Marks each such form with `global_key` and returns the list of global forms."""
    by_sig: dict[str, list[tuple[dict, dict]]] = {}
    for p in pages:
        for f in p.get("forms", []):
            by_sig.setdefault(f.get("signature") or "", []).append((p, f))
    threshold = max(2, -(-len(pages) // 2))  # on at least half of the pages (and at least two)
    out: list[dict] = []
    for sig, hits in by_sig.items():
        page_keys = list(dict.fromkeys(p["page_key"] for p, _ in hits))
        if not sig or len(page_keys) < threshold:
            continue
        gkey = f"G-{len(out) + 1:03d}"
        for _, f in hits:
            f["global_key"] = gkey
        # Test it where a visitor can use it: the first page on which its fields are visible (a header search sits in
        # a closed drawer on most pages, but is open on /search).
        first_page, first_form = next(((p, f) for p, f in hits if f.get("fields")), hits[0])
        out.append({"global_key": gkey, "signature": sig, "purpose": first_form.get("purpose", "other"),
                    "region": first_form.get("region", ""), "pages": len(page_keys), "first_page": first_page["page_key"],
                    "first_route": first_page["route"], "form_keys": [f["form_key"] for _, f in hits]})
    return out


# Parts of a name that change without the control changing: prices, discounts, stock and item counts.
VOLATILE_NAME = re.compile(r"\s*(?:\b(?:regular|sale|unit|original) price\b|\bfrom\s+[$€£]|[$€£]\s?\d|\b\d+[.,]\d{2}\s?(?:usd|eur|gbp)\b|"
                           r"\bsave\s+\d+%|\(\d+\)|\bsold out\b|\bin stock\b)", re.I)


def stable_name(name: str) -> str:
    """The part of an accessible name that survives price and stock changes ('' when nothing stable is left).
    Role locators match names by substring, so the stable prefix still finds the control (TC-0014)."""
    m = VOLATILE_NAME.search(name or "")
    if not m:
        return name
    head = name[:m.start()].rstrip(" |–—-:,")
    return head if len(head) >= 3 else ""


def build_locators(el: dict) -> list[dict]:
    """Stable locators ordered by robustness: test id, link target, role+name, label, placeholder, text, css, xpath."""
    locs: list[dict] = []
    if el.get("test_id"):
        locs.append({"strategy": "testid", "value": el["test_id"], "attr": el.get("test_id_attr", "data-testid")})
    name = el.get("accessible_name") or ""
    stable = stable_name(name)
    path = urlparse(el.get("href") or "").path
    if el.get("element_type") == "link" and stable != name and path and path != "/":
        # A product card's link name carries its price; where it points does not.
        locs.append({"strategy": "css", "value": f'a[href$="{path}"]'})
    if el.get("role") and stable:
        locs.append({"strategy": "role", "role": el["role"], "value": stable[:120]})
    if el.get("label"):
        locs.append({"strategy": "label", "value": el["label"][:120]})
    if el.get("placeholder"):
        locs.append({"strategy": "placeholder", "value": el["placeholder"][:120]})
    if el.get("element_type") in ("link", "button") and el.get("text") and len(el["text"]) <= 60 \
            and stable_name(el["text"]) == el["text"]:
        locs.append({"strategy": "text", "value": el["text"]})
    if el.get("css"):
        locs.append({"strategy": "css", "value": el["css"]})
    if el.get("xpath"):
        locs.append({"strategy": "xpath", "value": el["xpath"]})
    return locs


def _mark_ambiguous(elements: list[dict]) -> None:
    """Flag elements whose role+name is shared with another element; tests then prefer a unique locator."""
    seen: dict[tuple, int] = {}
    for e in elements:
        k = (e.get("role"), (e.get("accessible_name") or "").strip().lower())
        seen[k] = seen.get(k, 0) + 1
    for e in elements:
        k = (e.get("role"), (e.get("accessible_name") or "").strip().lower())
        e["ambiguous_name"] = seen[k] > 1 and bool(k[1])
        if e["ambiguous_name"] and e.get("href") and e["element_type"] == "link":
            href_css = {"strategy": "css", "value": f'a[href="{e["href"]}"]'}
            if href_css not in e["locators"]:
                e["locators"].insert(0, href_css)


def derive_journeys(pages: list[dict]) -> list[dict]:
    """Deterministic candidate journeys from page classifications and the navigation graph."""
    journeys: list[dict] = []
    by_kind: dict[str, list[dict]] = {}
    for p in pages:
        for k in p["page_kinds"]:
            by_kind.setdefault(k, []).append(p)
    templates = [
        ("registration", "User registration", ["registration"]),
        ("login", "User login", ["login"]),
        ("search", "Search", ["search"]),
        ("crud", "Create / read / update / delete records", ["crud"]),
        ("checkout", "Browse, add to cart and checkout", ["catalog", "cart", "checkout"]),
        ("profile_update", "Update profile / account settings", ["profile"]),
        ("contact", "Submit contact / support form", ["contact"]),
    ]
    for jtype, name, kinds in templates:
        involved = [p for k in kinds for p in by_kind.get(k, [])]
        if not involved:
            continue
        seen, ordered = set(), []
        for p in involved:
            if p["page_key"] not in seen:
                seen.add(p["page_key"])
                ordered.append(p["page_key"])
        coverage = sum(1 for k in kinds if by_kind.get(k)) / len(kinds)
        journeys.append({
            "journey_key": f"J-{len(journeys) + 1:03d}", "name": name, "type": jtype, "page_refs": ordered[:8],
            "steps": [f"Visit {next(p['route'] for p in pages if p['page_key'] == k)}" for k in ordered[:8]],
            "confidence": round(0.5 + 0.4 * coverage, 2), "inferred": coverage < 1.0, "source": "heuristic",
        })
    if any(p.get("has_logout") for p in pages):
        logout_pages = [p["page_key"] for p in pages if p.get("has_logout")][:3]
        journeys.append({"journey_key": f"J-{len(journeys) + 1:03d}", "name": "Logout", "type": "logout",
                         "page_refs": logout_pages, "steps": ["Click the logout control", "Verify session ended"],
                         "confidence": 0.8, "inferred": False, "source": "heuristic"})
    return journeys


_LOGOUT_WORDS = re.compile(r"\b(log\s?out|sign\s?out|logoff|abmelden|d[ée]connexion|cerrar sesi[oó]n)\b", re.I)


class Crawler:
    def __init__(self, config: DiscoveryConfig, *, progress: ProgressCb | None = None, cancelled: CancelCb | None = None,
                 screenshot_sink: ScreenshotSink | None = None) -> None:
        self.cfg = config
        self.scope = Scope(allowed_domains=config.allowed_domains, excluded_paths=config.excluded_paths,
                           allow_private=config.allow_private, allow_static_assets=config.allow_static_assets,
                           allow_site_family=config.allow_site_family)
        self.progress = progress
        self.cancelled = cancelled or (lambda: False)
        self.screenshot_sink = screenshot_sink
        self.robots: robotparser.RobotFileParser | None = None
        self._robots_sitemaps: list[str] = []
        self.errors: list[dict] = []
        self.non_html: list[dict] = []
        self.left_site: list[dict] = []  # links that redirect to another site
        self.traps = TrapGuard(samples_per_template=config.samples_per_template,
                               max_query_variants=config.max_query_variants)
        self.sitemap_seeds: list[str] = []
        self._sitemap_pending: list[str] = []
        self.overlay_policy = OverlayPolicy.from_settings(config.overlays)
        self.frame_srcs: set[str] = set()
        self.walls: list[dict] = []
        self.protected: list[dict] = []
        self.unreachable: list[dict] = []  # pages that could not be loaded during discovery (timeouts, errors)  # pages behind HTTP authentication (401/407, or 403 with a challenge)
        self.overlays_seen: dict[str, dict] = {}
        self._guard_on = False
        self._guard_trigger = ""
        self._mutations_seen = 0
        self.blocked_mutations: list[dict] = []
        self._start_retried = False
        self._timeout_scale = 1
        self.deadline = 0.0
        self._phase_share = False
        self._signin_url, self._signin_recorded = "", {}
        self._keep_page_memory = False  # a sign-in kept only in the open page: never reload between in-page routes
        self.time_budget_reached = False  # linked non-HTML resources (feeds, PDFs, JSON)
        self.element_counter = 0
        self.form_counter = 0
        self.secrets = config.auth.secret_values() if config.auth else []
        self.origins = OriginClassifier(config.start_url, OriginRules.from_settings(config.origin_rules))

    async def _report(self, pct: int, msg: str) -> None:
        if self.progress:
            r = self.progress(pct, msg)
            if asyncio.iscoroutine(r):
                await r

    def _load_robots(self) -> None:
        if not self.cfg.respect_robots:
            return
        p = urlparse(self.cfg.start_url)
        robots_url = f"{p.scheme}://{p.netloc}/robots.txt"
        if not self.scope.is_url_allowed(robots_url):
            return
        try:
            r = httpx.get(robots_url, timeout=10, follow_redirects=False)
            self._robots_sitemaps = sitemap_urls_from_robots(r.text) if r.status_code == 200 else []
            rp = robotparser.RobotFileParser()
            rp.parse(r.text.splitlines() if r.status_code == 200 else [])
            self.robots = rp
        except Exception as exc:
            self.errors.append({"stage": "robots", "error": str(exc)[:300]})

    def _robots_allows(self, url: str) -> bool:
        if not self.robots:
            return True
        return self.robots.can_fetch("QAPlatformBot", url) and self.robots.can_fetch("*", url)

    def _should_visit(self, url: str) -> tuple[bool, str]:
        if not self.scope.is_url_allowed(url):
            return False, "out_of_scope"
        if self.scope.is_path_excluded(url):
            return False, "excluded_path"
        if SKIP_EXT_RE.search(urlparse(url).path):
            return False, "non_html_resource"
        if LOGOUT_RE.search(url):
            return False, "logout_link"
        if not self.cfg.allow_destructive and DESTRUCTIVE_PATH_RE.search(urlparse(url).path + "?" + urlparse(url).query):
            return False, "destructive_link"
        if not self._robots_allows(url):
            return False, "robots_disallowed"
        return True, ""

    def _probe_missing_page(self) -> dict:
        """Request one made-up address. A site that answers 200 for it hides broken links behind normal pages."""
        p = urlparse(self.cfg.start_url)
        url = f"{p.scheme}://{p.netloc}/qa-missing-page-{hashlib.sha1(self.cfg.start_url.encode()).hexdigest()[:8]}"
        if not self.scope.is_url_allowed(url):
            return {}
        try:
            r = httpx.get(url, timeout=15, follow_redirects=True)
        except Exception as exc:
            return {"error": str(exc)[:200]}
        m = re.search(r"<title[^>]*>(.*?)</title>", r.text[:20000], re.I | re.S)
        title = re.sub(r"\s+", " ", m.group(1)).strip() if m else ""
        soft = r.status_code < 400 and "html" in r.headers.get("content-type", "")
        out = {"status": r.status_code, "soft": soft, "title": title[:200],
               "redirected_to": route_of(str(r.url)) if str(r.url) != url else ""}
        if soft and title:
            # A site that sends one <title> for every address and sets the real one by script (proof run 3:
            # rahulshettyacademy.com) has no telltale not-found title: its home page would "be" the not-found page.
            home = f"{p.scheme}://{p.netloc}/"
            for page_url in dict.fromkeys([self.cfg.start_url, home]):
                if not self.scope.is_url_allowed(page_url):
                    continue
                try:
                    hm = re.search(r"<title[^>]*>(.*?)</title>", httpx.get(page_url, timeout=15, follow_redirects=True)
                                   .text[:20000], re.I | re.S)
                except Exception:
                    continue
                if hm and re.sub(r"\s+", " ", hm.group(1)).strip() == title:
                    out.update(soft=False, unusable="real pages are sent with the same title as the not-found page")
                    break
        return out

    async def _mutation_guard(self, route, request) -> None:
        """While discovery clicks controls, any request that would change data (POST/PUT/PATCH/DELETE, except a
        read-only GraphQL query) is blocked and the control is marked as data-changing. This protects any site,
        whatever language its buttons are labelled in."""
        if self._guard_on and request.method not in ("GET", "HEAD", "OPTIONS") and not _read_only_query(request):
            self.blocked_mutations.append({"method": request.method, "url": redact_text(request.url)[:300],
                                           "trigger": self._guard_trigger})
            self._mutations_seen += 1
            await route.abort("blockedbyclient")
            return
        await route.fallback()

    def _load_sitemaps(self) -> None:
        """Seed URLs from sitemap.xml (and sitemaps named in robots.txt), bounded; every URL counts as found."""
        if not self.cfg.use_sitemap:
            return
        p = urlparse(self.cfg.start_url)
        root = f"{p.scheme}://{p.netloc}"
        todo = list(dict.fromkeys(self._robots_sitemaps + [f"{root}/sitemap.xml"]))
        fetched = 0
        while todo and fetched < 6 and len(self.sitemap_seeds) < self.cfg.max_sitemap_urls:
            url = todo.pop(0)
            if not self.scope.is_url_allowed(url):
                continue
            fetched += 1
            try:
                r = httpx.get(url, timeout=10, follow_redirects=True)
                if r.status_code != 200:
                    continue
                pages, children = parse_sitemap(r.text)
            except Exception as exc:
                self.errors.append({"stage": "sitemap", "url": url, "error": str(exc)[:200]})
                continue
            todo += children
            for u in pages:
                if self.scope.is_url_allowed(u) and len(self.sitemap_seeds) < self.cfg.max_sitemap_urls:
                    self.sitemap_seeds.append(u)
                    self.traps.see(u)

    async def run(self) -> dict[str, Any]:
        started = time.monotonic()
        self.deadline = started + max(30, self.cfg.max_seconds)
        await asyncio.to_thread(self._load_robots)
        await asyncio.to_thread(self._load_sitemaps)
        start = normalize_url(self.cfg.start_url)
        pages: list[dict] = []
        navigation: list[dict] = []
        skipped: dict[str, int] = {}
        recorded: dict[str, str] = {}  # normalized url -> page_key
        auth_status = "not_required"
        auth_reason = ""
        auth = self.cfg.auth if self.cfg.auth and self.cfg.auth.auth_type != "none" else None

        # Two phases when auth is configured: public (anonymous) pages first, then the authenticated area.
        # Pages first seen in the authenticated phase are marked requires_auth.
        phases: list[tuple[str, AuthConfig | None, int]] = []
        if auth:
            anon_budget = max(5, self.cfg.max_pages // 2)
            phases = [("anonymous", None, anon_budget), ("authenticated", auth, self.cfg.max_pages)]
        else:
            phases = [("anonymous", None, self.cfg.max_pages)]

        async with async_playwright() as pw:
            browser = await launch_browser(pw, self.cfg.browser)
            try:
                full_deadline = self.deadline
                for phase, phase_auth, budget in phases:
                    if self.cancelled():
                        break
                    # With a test login, the public pages get at most half the time: release bar round 2
                    # (practice.expandtesting.com) spent all of it on 190 public pages and never signed in.
                    self.deadline = (min(full_deadline, time.monotonic() + (full_deadline - time.monotonic()) / 2)
                                     if phase == "anonymous" and auth else full_deadline)
                    self._phase_share = self.deadline < full_deadline
                    seeds: list[tuple[str, int, str | None]] = [(start, 0, None)]
                    # Sitemap URLs fill in after the link crawl: pages the site links to are sampled first.
                    self._sitemap_pending = [normalize_url(u) for u in self.sitemap_seeds]
                    context = await new_isolated_context(browser, self.scope, auth=phase_auth, viewport=self.cfg.viewport)
                    try:
                        page = await context.new_page()
                        await page.route("**/*", self._mutation_guard)
                        page.set_default_timeout(self.cfg.page_timeout_ms)
                        if phase == "anonymous" and auth and auth.login_url:
                            seeds.append((normalize_url(auth.login_url), 1, None))
                        if phase_auth and phase_auth.auth_type == "form_login":
                            await self._report(3, "Authenticating")
                            ok, msg = await perform_form_login(page, phase_auth, self.cfg.page_timeout_ms)
                            auth_status = "authenticated" if ok else "failed"
                            auth_reason = "" if ok else msg
                            if not ok:
                                self.errors.append({"stage": "authentication", "error": msg})
                                break
                            seeds.insert(0, (normalize_url(page.url), 0, None))
                        elif phase_auth and phase_auth.auth_type == "recorded":
                            if not phase_auth.storage_state:
                                auth_status, auth_reason = "failed", (phase_auth.recorded or {}).get("problem", "")
                                self.errors.append({"stage": "authentication", "error": auth_reason})
                                break
                            if (phase_auth.recorded or {}).get("memory_only"):
                                # The site keeps the sign-in only in the open page (proof run 4): sign in here, by
                                # the recorded steps (the login's own request allowed), and move between its
                                # in-page addresses without reloading.
                                from app.services.discovery.crawler_signin import sign_in_here

                                ok, why = await sign_in_here(page, phase_auth.recorded, self._mutation_guard)
                                if not ok:
                                    auth_status, auth_reason = "failed", why
                                    self.errors.append({"stage": "authentication", "error": why})
                                    break
                                self._keep_page_memory = True
                                self._signin_url, self._signin_recorded = page.url, phase_auth.recorded
                                await page.evaluate("() => { window.__qaSignedInHere = true; }")
                                seeds.insert(0, (normalize_url(page.url), 0, None))
                            auth_status = "authenticated"  # health-checked just before discovery started
                            check = ((phase_auth.recorded or {}).get("check") or {}).get("url")
                            if check:
                                seeds.insert(0, (normalize_url(check), 0, None))
                        elif phase_auth:
                            auth_status = "configured"
                        await self._crawl_phase(page, seeds, phase, budget, pages, recorded, navigation, skipped)
                    finally:
                        await context.close()
                if auth and any(p.get("discovered_in") == "authenticated" for p in pages):
                    await self._verify_protection(browser, pages)
            finally:
                await browser.close()

        soft_404 = await asyncio.to_thread(self._probe_missing_page) if pages else {}
        if soft_404.get("soft"):
            for p in pages:  # pages that are really the not-found page (reached through broken links)
                if p.get("title", "").strip().lower() == soft_404.get("title", "").strip().lower() and p["route"] != "/":
                    p["soft_404"] = True
        navigation = [dict(t) for t in {tuple(sorted(e.items())) for e in navigation if e.get("from") and e.get("to")}]

        journeys = derive_journeys(pages)
        api_endpoints: dict[str, dict] = {}
        for p in pages:
            for call in p["api_calls"]:
                key = f"{call['method']} {urlparse(call['url']).path}"
                api_endpoints.setdefault(key, {"method": call["method"], "path": urlparse(call["url"]).path,
                                               "statuses": [], "observed_on": []})
                ep = api_endpoints[key]
                if call["status"] not in ep["statuses"]:
                    ep["statuses"].append(call["status"])
                if p["page_key"] not in ep["observed_on"]:
                    ep["observed_on"].append(p["page_key"])

        return {
            "schema_version": APP_MAP_SCHEMA_VERSION,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "target": {"start_url": self.cfg.start_url, "allowed_domains": self.cfg.allowed_domains,
                       "excluded_paths": self.cfg.excluded_paths, "max_pages": self.cfg.max_pages,
                       "max_depth": self.cfg.max_depth, "respect_robots": self.cfg.respect_robots},
            "authentication": {"status": auth_status, "type": self.cfg.auth.auth_type if self.cfg.auth else "none",
                               "reason": auth_reason},
            "pages": pages,
            "navigation": navigation,
            "journeys": journeys,
            "api_endpoints": list(api_endpoints.values()),
            "blocked_requests": self.scope.blocked[:200],
            "blocked_hosts": summarize_blocked(self.scope.blocked),
            "asset_hosts_auto_allowed": [{"host": h, "count": n} for h, n in sorted(self.scope.auto_allowed.items(),
                                                                                   key=lambda x: -x[1])],
            "skipped_links": skipped,
            "errors": self.errors,
            "platform": self.origins.platform,
            "global_forms": mark_global_forms(pages),
            # Hosts treated as the site's own besides its domain (brand-named CDN/storage hosts), so it is visible.
            "first_party_hosts_learned": sorted(self.origins.learned_hosts) if self.origins else [],
            "non_html_resources": self.non_html[:100],
            "redirects_off_site": self.left_site[:100],
            "protected_pages": self.protected[:50],
            "unreachable_pages": self.unreachable[:50],
            # State-changing requests discovery's clicks would have sent; all were blocked.
            "blocked_state_changes": self.blocked_mutations[:100],
            # Bot protection or CAPTCHA walls in front of pages: the site (or those pages) could not be evaluated.
            "access": {"blocked": bool(self.walls) and not pages, "pages_blocked": len(self.walls),
                       "reason": self.walls[0]["reason"] if self.walls else "", "examples": self.walls[:5]},
            # Cookie banners, popups, age gates, country selectors, chat widgets: where, and how they were handled.
            "overlays": list(self.overlays_seen.values()),
            "site": site_profile(pages),
            # What the site answers for a page that does not exist: a real 404, or a normal 200 page ("soft 404").
            "soft_404": soft_404,
            "crawl": {**self.traps.summary(), "sitemap_urls": len(self.sitemap_seeds),
                      "time_budget_s": self.cfg.max_seconds, "time_budget_reached": self.time_budget_reached},
            "stats": {
                "pages": len(pages),
                "elements": sum(len(p["elements"]) for p in pages),
                "forms": sum(len(p["forms"]) for p in pages),
                "journeys": len(journeys),
                "console_errors": sum(len(p["console_errors"]) for p in pages),
                "network_errors": sum(len(p["network_errors"]) for p in pages),
                "blocked_requests": len(self.scope.blocked),
                "duration_ms": int((time.monotonic() - started) * 1000),
            },
        }

    async def _verify_protection(self, browser, pages: list[dict]) -> None:
        """Determine requires_auth from observed behaviour: request each page anonymously (no redirects followed)."""
        await self._report(92, "Verifying which pages require authentication")
        context = await new_isolated_context(browser, self.scope, auth=None, viewport=self.cfg.viewport)
        try:
            for p in pages:
                if p.get("discovered_in") != "authenticated":
                    continue
                try:
                    r = await context.request.get(p["url"], max_redirects=0, timeout=15000)
                    location = r.headers.get("location", "")
                    protected = r.status in (401, 403) or (r.status in (301, 302, 303, 307, 308) and bool(
                        re.search(r"log[-_]?in|sign[-_]?in|auth|sso", location, re.I)))
                    if protected:
                        p["requires_auth"] = True
                    # Not protected over HTTP proves nothing for apps that check the session in the browser: the page
                    # keeps "needs login" (the safe default) until a signed-out browser shows it.
                    p["auth_check"] = {"method": "anonymous_http", "status": r.status,
                                       "redirect": route_of(urljoin(p["url"], location)) if location else ""}
                except Exception as exc:
                    p["auth_check"] = {"method": "anonymous_http", "error": str(exc)[:200]}
            # Apps that check the session in the browser answer the same HTML to everyone and then send a signed-out
            # visitor to the login screen (or show it in place). Open each remaining page as a signed-out visitor.
            unsure = [p for p in pages if p.get("discovered_in") == "authenticated"
                      and (p.get("auth_check") or {}).get("status") not in (401, 403)
                      and not (p.get("auth_check") or {}).get("redirect")][:40]
            if unsure:
                page = await context.new_page()
                try:
                    for p in unsure:  # bounded by count, not by the crawl's time budget: a skipped check would
                        try:            # leave a signed-in page marked public and its tests running signed out
                            resp = await page.goto(p["url"], wait_until="domcontentloaded", timeout=15000)
                            await wait_for_stable(page, 300, 4000)
                            moved = route_of(page.url) != route_of(p["url"])
                            # Fails signed out (ParaBank answers 500) but works signed in: it needs the login.
                            fails_signed_out = bool(resp and resp.status >= 400 and not is_error_page(p))
                            login_shown = await page.evaluate(
                                "() => Array.from(document.querySelectorAll('input[type=password]')).some(e => e.offsetParent)")
                            had_login = bool((p.get("signals") or {}).get("password_fields"))
                            # None of the headings it has signed in are there signed out: a visitor sees something
                            # else (a login without a password field, such as choosing a name; proof run 5).
                            heads = {t.strip().lower() for t in ((h.get("text") if isinstance(h, dict) else h) or ""
                                                                 for h in (p.get("headings") or [])[:6]) if t.strip()}
                            shown = {h.strip().lower() for h in await page.evaluate(
                                "() => Array.from(document.querySelectorAll('h1,h2,h3')).filter(e => e.offsetParent)"
                                ".map(e => e.innerText)")}
                            other_page = bool(heads) and not (heads & shown)
                            # Signed in it offers to sign out, signed out it does not; or most of what it shows signed
                            # in is missing signed out (proof run 5: XYZ Bank's account page renders empty, no redirect).
                            text_out = (await page.locator("body").inner_text(timeout=3000)).lower()
                            text_in = (p.get("visible_text") or "").lower()
                            logout_gone = bool(_LOGOUT_WORDS.search(text_in)) and not _LOGOUT_WORDS.search(text_out)
                            words_in = set(re.findall(r"\w{3,}", text_in))
                            kept = len(words_in & set(re.findall(r"\w{3,}", text_out))) / max(1, len(words_in))
                            mostly_missing = len(words_in) >= 8 and kept < 0.5
                            p["requires_auth"] = bool(moved or (login_shown and not had_login) or fails_signed_out
                                                      or other_page or logout_gone or mostly_missing)
                            p["auth_check"] = {**p.get("auth_check", {}), "method": "anonymous_browser",
                                               "redirect": route_of(page.url) if moved else "", "login_shown": login_shown}
                        except Exception as exc:  # stays "needs login" (the safe default); the reason is kept
                            p["auth_check"] = {**p.get("auth_check", {}), "error": str(exc).splitlines()[0][:160]}
                            continue
                finally:
                    await page.close()
        finally:
            await context.close()

    async def _crawl_phase(self, page: Page, seeds: list, phase: str, budget: int, pages: list[dict],
                           recorded: dict[str, str], navigation: list[dict], skipped: dict[str, int]) -> None:
        queue: deque[tuple[str, int, str | None]] = deque(seeds)
        visited: set[str] = set()
        visits = 0
        walled_streak = 0
        max_visits = self.cfg.max_pages * 3
        while (queue or self._sitemap_pending) and len(pages) < min(budget, self.cfg.max_pages) and visits < max_visits:
            if not queue:
                queue.append((self._sitemap_pending.pop(0), 1, None))
            if self.cancelled():
                self.errors.append({"stage": "crawl", "error": "cancelled by user"})
                return
            if time.monotonic() > self.deadline:
                if self._phase_share:
                    return  # the public pages' share is used up; the signed-in phase gets the rest
                self.time_budget_reached = True
                self.errors.append({"stage": "crawl", "error": f"time budget of {self.cfg.max_seconds}s reached"})
                return
            url, depth, parent = queue.popleft()
            url = canonical_url(url)  # session ids and tracking parameters dropped: one page, one visit
            if url in visited:
                continue
            ok, reason = self._should_visit(url)
            if ok:
                ok, reason = self.traps.admit(url)
            if not ok:
                skipped[reason] = skipped.get(reason, 0) + 1
                continue
            visited.add(url)
            visits += 1
            await self._report(5 + int(85 * len(pages) / max(self.cfg.max_pages, 1)),
                               f"Mapping ({phase}) page {len(pages) + 1}/{self.cfg.max_pages}: {route_of(url)}")
            walls_before = len(self.walls)
            info = await self._visit(page, url, depth, len(pages) + 1)
            if info is None and not pages and not self._start_retried and len(self.walls) == walls_before:
                # The first page did not load: a slow or waking host (a sleeping free-tier app). One more, longer try.
                self._start_retried = True
                await asyncio.sleep(min(15.0, self.cfg.page_timeout_ms / 2000))
                self._timeout_scale = 2
                try:
                    info = await self._visit(page, url, depth, len(pages) + 1)
                finally:
                    self._timeout_scale = 1
            if info is None:
                if len(self.walls) > walls_before:
                    walled_streak += 1
                    # The front door is blocked, or three pages in a row are: the site blocks automated browsers.
                    if not pages or walled_streak >= 3:
                        self.errors.append({"stage": "crawl", "error": "stopped: the site blocks automated browsers ("
                                                                       f"{self.walls[-1]['reason']})"})
                        return
                continue
            walled_streak = 0
            self.traps.visited(url)
            if url in self.frame_srcs:
                info["embedded"] = True  # reached as another page's iframe, not as a page of its own
                info["page_kinds"] = sorted(set(info.get("page_kinds", [])) | {"embedded"})
            final = normalize_url(info["url"])
            canon = info.get("canonical") or ""
            if canon and canon != final and self.scope.is_url_allowed(canon) and normalize_url(canon) in recorded:
                # The page declares itself a copy of a page already mapped (rel=canonical): same page, not a new one.
                visited.add(final)
                skipped["canonical_duplicate"] = skipped.get("canonical_duplicate", 0) + 1
                continue
            visited.add(final)
            old = next((pp for pp in pages if pp["page_key"] == recorded.get(final)), None) if final in recorded else None
            asked = lambda pg: bool((pg.get("signals") or {}).get("password_fields"))  # noqa: E731
            if old is not None and phase == "authenticated" and (is_error_page(old) or (
                    "login" in (old.get("page_kinds") or []) and "login" not in (info.get("page_kinds") or []))
                    or (asked(old) and not asked(info))) and not is_error_page(info):
                # Seen signed out as an error or a login screen, it is a real page once signed in (release bar: ParaBank's
                # account pages answered 500 signed out and were never mapped). Keep its key, take the signed-in page.
                info.update(page_key=old["page_key"], discovered_in=phase, requires_auth=True)
                pages[pages.index(old)] = info
            if final in recorded:
                # Already mapped (redirect or seen in the public phase): keep the edge, still follow its links.
                if parent and parent != recorded[final]:
                    navigation.append({"from": parent, "to": recorded[final], "via": "redirect" if final != url else "link"})
            else:
                info["discovered_in"] = phase
                info["requires_auth"] = phase == "authenticated"
                if final != url:
                    info["redirected_from"] = route_of(url)
                recorded[final] = info["page_key"]
                pages.append(info)
                if parent:
                    navigation.append({"from": parent, "to": info["page_key"], "via": "link"})
            if depth < self.cfg.max_depth:
                # Client-side routes reached by clicking (single-page apps) are pages too.
                spa_routes = [{"href": urljoin(final, st["navigates_to"]), "internal": True, "via_action": True}
                              for st in info.get("states", []) if st.get("effect") == "navigation" and st.get("navigates_to")]
                frames = [{"href": f["src"], "internal": True} for f in info.get("frames", []) if f.get("same_site")]
                self.frame_srcs.update(normalize_url(f["href"]) for f in frames)
                for link in info["links"] + spa_routes + frames:
                    if link["internal"]:
                        nxt = normalize_url(link["href"])
                        self.traps.see(nxt)
                        if nxt not in visited:
                            # A page reached by completing a step (cart -> checkout -> overview -> done) is the next
                            # screen of one flow, not a level deeper in the site's link structure.
                            queue.append((nxt, depth + (0 if link.get("via_action") else 1), recorded.get(final)))

    async def _pace(self) -> None:
        if self.cfg.page_delay_ms > 0:
            await asyncio.sleep(self.cfg.page_delay_ms / 1000 * random.uniform(0.8, 1.2))

    async def _memory_goto(self, page: Page, url: str) -> bool:
        """For a site that keeps the sign-in only in the open page: reach `url` without loading its document again,
        signing in again by the recorded steps when the page has been loaded since (every load signs it out).
        True when the page is now at `url`, signed in; False when this does not apply (the caller loads the page)."""
        from app.services.execution.actions import same_document

        if not (self._keep_page_memory and same_document(self._signin_url, url)):
            return False
        try:
            alive = same_document(page.url, url) and await page.evaluate("() => window.__qaSignedInHere === true")
            if not alive:
                from app.services.discovery.crawler_signin import sign_in_here

                ok, _ = await sign_in_here(page, self._signin_recorded, self._mutation_guard)
                if not ok:
                    return False
                await page.evaluate("() => { window.__qaSignedInHere = true; }")
            if urlparse(page.url).fragment != urlparse(url).fragment:
                await page.evaluate("(h) => { location.hash = h; }", urlparse(url).fragment)
                await page.wait_for_timeout(300)
            check = (self._signin_recorded or {}).get("check") or {}
            if normalize_url(url) in {normalize_url(u) for u in (check.get("login_url"), (self._signin_recorded or {}).get("start_url")) if u}:
                # Opening the login screen may end the sign-in inside the app: sign in again before the next page.
                await page.evaluate("() => { window.__qaSignedInHere = false; }")
            return True
        except Exception:
            return False

    async def _visit(self, page: Page, url: str, depth: int, index: int) -> dict | None:
        telemetry = PageTelemetry(secrets=self.secrets, classifier=self.origins)
        telemetry.attach(page)
        status = None
        await self._pace()
        try:
            if urlparse(page.url).path == urlparse(url).path and page.url != "about:blank" and not self._keep_page_memory:
                await page.goto("about:blank")  # another #/route of the same single-page app: load it fresh
            kept = await self._memory_goto(page, url)
            resp = None if kept else await page.goto(url, wait_until="domcontentloaded",
                                                     timeout=self.cfg.page_timeout_ms * self._timeout_scale)
            status = resp.status if resp else None
            headers = {k.lower(): v for k, v in ((resp.headers if resp else {}) or {}).items()}
            if not self.scope.is_url_allowed(page.url):
                # A link that redirects to another site (browsers follow redirects without asking the scope) or a
                # navigation the scope stopped: not a page of this site. Release bar round 2, site 1: Udemy, Luma and
                # Facebook pages were mapped under the site's host and their paths then "answered 404".
                self.left_site.append({"url": redact_text(url, extra_secrets=self.secrets),
                                       "to": redact_text(page.url.split("?")[0], extra_secrets=self.secrets)[:200]})
                return None
            if status in (401, 407) or (status == 403 and "www-authenticate" in headers):
                # A protected area (HTTP authentication): it needs a login, it is not a page to audit or a broken link.
                self.protected.append({"url": redact_text(url, extra_secrets=self.secrets), "status": status,
                                       "scheme": (headers.get("www-authenticate") or "").split(" ")[0][:20]})
                return None
            ctype = headers.get("content-type", "text/html").lower()
            if not any(t in ctype for t in ("text/html", "application/xhtml")):
                # Feeds, PDFs, JSON, images: linked resources, not pages a visitor reads; HTML audits do not apply.
                self.non_html.append({"url": redact_text(url, extra_secrets=self.secrets), "content_type": ctype[:60],
                                      "status": status})
                return None
            if status == 405:
                # "Method not allowed": an endpoint for another method (an API), not a page a visitor reads.
                self.non_html.append({"url": redact_text(url, extra_secrets=self.secrets), "content_type": "endpoint (405)",
                                      "status": status})
                return None
            try:
                is_json = await page.evaluate(r"""() => { const t = (document.body ? document.body.innerText : '').trim();
                  if (!/^[\[{]/.test(t) || document.querySelectorAll('a[href], button, input, select').length) return false;
                  try { JSON.parse(t); return true; } catch (e) { return false; } }""")
            except Exception:
                is_json = False
            if is_json:
                # JSON labelled as text/html (an API): data, not a page (Pilot 3: automationexercise /api/...).
                self.non_html.append({"url": redact_text(url, extra_secrets=self.secrets), "content_type": "json (as html)",
                                      "status": status})
                return None
            try:
                await page.wait_for_load_state("networkidle", timeout=3000)
            except Exception:
                pass
            await wait_for_stable(page)  # content rendered after load (single-page apps)
            wall = await detect_wall(page, status, (resp.headers if resp else {}))
            if wall:
                # Bot protection / CAPTCHA wall: recorded, never worked around (Part 3).
                self.walls.append({"url": redact_text(url, extra_secrets=self.secrets), "reason": wall})
                return None
            overlays = await handle_overlays(page, self.overlay_policy)
            for o in overlays:
                rec = self.overlays_seen.setdefault(o["type"], {"type": o["type"], "action": o["action"], "pages": []})
                if route_of(page.url) not in rec["pages"]:
                    rec["pages"].append(route_of(page.url))
            if overlays:
                await wait_for_stable(page, 300, 3000)
            lazy = await scroll_to_load(page)
            extracted = await page.evaluate(EXTRACT_JS)
        except Exception as exc:
            msg = str(exc)
            if "ERR_ABORTED" in msg or "Download is starting" in msg:
                # A link that starts a file download: a resource, not a page that failed.
                self.non_html.append({"url": redact_text(url), "content_type": "download", "status": None})
                return None
            self.unreachable.append({"url": redact_text(url), "reason": "timed out" if "Timeout" in msg else
                                     redact_text(msg.splitlines()[0])[:120]})
            self.errors.append({"stage": "visit", "url": redact_text(url), "error": redact_text(msg)[:400]})
            return None
        finally:
            for ev, fn in (("console", telemetry._on_console), ("pageerror", telemetry._on_pageerror),
                           ("response", telemetry._on_response), ("requestfailed", telemetry._on_requestfailed),
                           ("request", telemetry._on_request), ("requestfinished", telemetry._on_request_done)):
                page.remove_listener(ev, fn)

        page_key = f"P-{index:03d}"
        final_url = extracted.get("url") or page.url
        # Elements
        elements: list[dict] = []
        form_keys: dict[int, str] = {}
        forms_out: list[dict] = []
        for f in extracted.get("forms", []):
            self.form_counter += 1
            fk = f"F-{self.form_counter:03d}"
            form_keys[f["form_index"]] = fk
            forms_out.append({**f, "form_key": fk, "fields": [], "submit_element_key": None, "validation_observed": []})
        for el in extracted.get("elements", []):
            fk = form_keys.get(el.get("form_index", -1), "")
            item = self._make_element(el, fk)
            ek = item["element_key"]
            elements.append(item)
            if fk:
                form = next(x for x in forms_out if x["form_key"] == fk)
                if el["element_type"] == "button" and (el["input_type"] == "submit" or el["tag"] == "button"):
                    # The control the page itself reports as the form's submit wins over an earlier plain button
                    # ("Cancel" before "Continue"); otherwise the first button.
                    named = (el.get("accessible_name") or el.get("text") or "").strip()
                    if form.get("submit_name") and named == form["submit_name"].strip():
                        form["submit_element_key"] = ek
                    else:
                        form["submit_element_key"] = form["submit_element_key"] or ek
                else:
                    form["fields"].append(ek)

        by_key_local = {e["element_key"]: e for e in elements}
        for f in forms_out:
            f["purpose"] = form_purpose(f, [by_key_local[k] for k in f["fields"] if k in by_key_local])
            f["signature"] = form_signature(f)
        # Observable validation (in-page, no submission).
        for f in forms_out:
            if self.cfg.allow_form_probing and (self.cfg.allow_destructive or not f["is_destructive"]):
                try:
                    f["validation_observed"] = await page.evaluate(PROBE_VALIDATION_JS, f["form_index"])
                except Exception as exc:
                    f["validation_observed"] = []
                    self.errors.append({"stage": "validation_probe", "url": url, "error": str(exc)[:200]})

        links = []
        for l in extracted.get("links", []):
            href = urljoin(final_url, l["href"])
            if not href.startswith(("http://", "https://")):
                continue
            links.append({"href": redact_text(href, extra_secrets=self.secrets), "text": l["text"],
                          "internal": self.scope.is_url_allowed(href)})

        screenshot_key = ""
        if self.cfg.capture_screenshots and self.screenshot_sink:
            try:
                png = await page.screenshot(full_page=False, type="png")
                screenshot_key = self.screenshot_sink(page_key, png)
            except Exception as exc:
                self.errors.append({"stage": "screenshot", "url": url, "error": str(exc)[:200]})

        info = {
            "page_key": page_key,
            "url": redact_text(final_url, extra_secrets=self.secrets),
            "canonical": normalize_url(urljoin(final_url, extracted["canonical"])) if extracted.get("canonical") else "",
            "lazy_loading": lazy,
            "signals": extracted.get("signals") or {},
            # Embedded frames: same-site ones are crawled as pages of their own; others are third-party content.
            "frames": [{**f, "same_site": self.scope.is_url_allowed(f["src"]) and self.origins.is_first_party_host(
                urlparse(f["src"]).hostname or "", f["src"])} for f in extracted.get("frames", [])],
            "overlays": overlays,
            "route": route_of(final_url),
            "title": extracted.get("title", "")[:300],
            "depth": depth,
            "status_code": status,
            # The server answers an error status but the app shows a real page (single-page apps served from a static
            # host): a page to test, not an error page. The status itself is reported once (generation/heuristic).
            "app_rendered": bool(status and status >= 400 and not NOT_FOUND_TEXT.search(
                " ".join([extracted.get("title", "")] + [h.get("text", "") for h in extracted.get("headings", [])[:3]]))
                and sum(1 for e in elements if e.get("visible")) >= 5),
            "headings": extracted.get("headings", []),
            "hidden_texts": extracted.get("hidden_texts", []),
            # Public page content is kept exact (tests assert it); secrets are still removed.
            "visible_text": redact_text(extracted.get("visible_text", ""), extra_secrets=self.secrets),
            "meta_description": extracted.get("meta_description", ""),
            "observed_error_texts": extracted.get("error_texts", []),
            "forms": forms_out,
            "elements": elements,
            "links": links[:300],
            # First-party problems only: generation must not build tests around third-party or telemetry noise.
            "console_errors": telemetry.console_errors()[:50],
            "network_errors": telemetry.network_failures[:50],
            "noise": telemetry.noise_summary(),
            "api_calls": telemetry.api_calls[:100],
            "screenshot_key": screenshot_key,
            "has_logout": any(e["is_logout"] for e in elements),
        }
        # Baseline (Part 1): a second plain load, no interaction. What fails on both loads is how the page always is;
        # what fails on one load only is flaky. Discovery's own error lists keep only what happened on both.
        first = baseline_signatures(telemetry)
        second = await self._plain_load(page, final_url)
        if second is not None:
            info["baseline"] = learn_baseline(first, second)
            stable = set(info["baseline"]["stable"])
            info["console_errors"] = [c for c in info["console_errors"] if console_signature(c) in stable]
            info["network_errors"] = [e for e in info["network_errors"] if request_signature(e) in stable]
        _mark_ambiguous(elements)
        info["fragment_targets"] = extracted.get("fragment_targets", [])
        info["page_kinds"] = classify_page(extracted, final_url)
        info["states"] = []
        if self.cfg.explore_interactions:
            try:
                info["states"] = await self._explore_states(page, final_url, info)
            except Exception as exc:
                self.errors.append({"stage": "interaction_exploration", "url": url, "error": redact_text(str(exc))[:300]})
            try:
                info["states"] += await self._explore_forms(page, final_url, info)
            except Exception as exc:
                self.errors.append({"stage": "form_exploration", "url": url, "error": redact_text(str(exc))[:300]})
        return info

    # Sample values for filling a form during discovery; nothing is sent (see _explore_forms).
    _SAMPLE = [(re.compile(r"e-?mail", re.I), "qa.discovery@example.com"), (re.compile(r"zip|postal|postcode|plz", re.I), "10001"),
               (re.compile(r"phone|tel", re.I), "5550100"), (re.compile(r"first", re.I), "Quinn"),
               (re.compile(r"last|surname|family", re.I), "Tester"), (re.compile(r"city|town", re.I), "Springfield"),
               (re.compile(r"address|street", re.I), "1 Test Street"), (re.compile(r"name", re.I), "Quinn Tester")]

    async def _explore_forms(self, page: Page, url: str, info: dict) -> list[dict]:
        """Pages reached only by completing a step (checkout step 1 -> step 2): fill a form with sample values and submit it
        while the mutation guard is on. Any request that would change data is aborted (the form is then marked as data-
        changing); only client-side or GET navigation can happen. Login, password, payment, search and destructive forms
        are never submitted."""
        from app.services.execution.safety import _PAYMENT_FIELD

        by_key = {e["element_key"]: e for e in info["elements"]}
        states: list[dict] = []
        for f in info.get("forms", [])[:6]:
            fields = [by_key[k] for k in f.get("fields", []) if k in by_key]
            submit = by_key.get(f.get("submit_element_key") or "")
            if not submit or not f.get("visible", True) or f.get("has_password") or f.get("is_destructive") or \
                    f.get("purpose") in ("login", "registration", "search", "filter", "add_to_cart", "newsletter", "contact") or \
                    any(_PAYMENT_FIELD.search(" ".join(str(e.get(x) or "") for x in ("field_name", "label", "placeholder",
                                                                                     "accessible_name"))) for e in fields):
                continue
            if len(states) >= 2:
                break
            # First empty: what does the page say when nothing is filled in? Script validation ("Error: First Name is
            # required") is invisible to the browser's own constraint check; tests can then expect that message.
            if not f.get("empty_submit"):
                await self._pace()
                await page.goto("about:blank")
                if not await self._memory_goto(page, url):
                    await page.goto(url, wait_until="domcontentloaded", timeout=self.cfg.page_timeout_ms)
                await wait_for_stable(page)
                await handle_overlays(page, self.overlay_policy)
                self._guard_on, self._guard_trigger = True, (f.get("submit_name") or "form")[:80]
                mutations_before = self._mutations_seen
                try:
                    await page.locator(submit["css"]).first.click(timeout=3000)
                    await page.wait_for_timeout(800)
                    error = await page.evaluate(_SHOWN_ERROR_JS)
                    f["empty_submit"] = {"error": (error or "")[:200], "navigated": normalize_url(page.url) != normalize_url(url),
                                         "blocked_request": self._mutations_seen > mutations_before}
                except Exception:
                    pass
                finally:
                    self._guard_on = False
            await self._pace()
            await page.goto("about:blank")
            if not await self._memory_goto(page, url):
                await page.goto(url, wait_until="domcontentloaded", timeout=self.cfg.page_timeout_ms)
            await wait_for_stable(page)
            await handle_overlays(page, self.overlay_policy)
            self._guard_on, self._guard_trigger = True, (f.get("submit_name") or "form")[:80]
            mutations_before = self._mutations_seen
            try:
                for e in fields:
                    if e["element_type"] not in ("input", "textarea") or e.get("input_type") in ("checkbox", "radio", "file"):
                        continue
                    hint = " ".join(str(e.get(x) or "") for x in ("field_name", "label", "placeholder", "accessible_name",
                                                                  "input_type"))
                    value = next((v for rx, v in self._SAMPLE if rx.search(hint)), "Test")
                    if e.get("input_type") == "number":
                        value = "1"
                    await page.locator(e["css"]).first.fill(value, timeout=3000)
                await page.locator(submit["css"]).first.click(timeout=3000)
                await page.wait_for_timeout(1200)
            except Exception:
                continue
            finally:
                self._guard_on = False
            if self._mutations_seen > mutations_before:
                f["changes_data"] = True
                submit["changes_data"] = True
                continue
            if normalize_url(page.url) == normalize_url(url):
                # Every field filled in, and the page still answers with a message ("Last Name is required"): record it.
                try:
                    f["filled_submit"] = {"error": ((await page.evaluate(_SHOWN_ERROR_JS)) or "")[:200]}
                except Exception:
                    pass
            if normalize_url(page.url) != normalize_url(url):
                states.append({"state_key": f"S-F{len(states) + 1}", "trigger_path": [submit["element_key"]],
                               "effect": "navigation", "via_form": f.get("form_key"), "trigger_name": submit["accessible_name"][:80],
                               "navigates_to": route_of(page.url)})
        return states

    async def _plain_load(self, page: Page, url: str) -> set[str] | None:
        """Load the page again without interacting and return the signatures of what failed (None if it failed)."""
        telemetry = PageTelemetry(secrets=self.secrets, classifier=self.origins)
        await self._pace()
        try:
            # Via a blank page: going to the same URL (or another #/route of a single-page app) would not reload it.
            await page.goto("about:blank")
            telemetry.attach(page)
            if not await self._memory_goto(page, url):
                await page.goto(url, wait_until="domcontentloaded", timeout=self.cfg.page_timeout_ms)
            try:
                await page.wait_for_load_state("networkidle", timeout=3000)
            except Exception:
                pass
            await wait_for_stable(page)
            return baseline_signatures(telemetry)
        except Exception as exc:
            self.errors.append({"stage": "baseline_load", "url": redact_text(url), "error": redact_text(str(exc))[:300]})
            return None
        finally:
            for ev, fn in (("console", telemetry._on_console), ("pageerror", telemetry._on_pageerror),
                           ("response", telemetry._on_response), ("requestfailed", telemetry._on_requestfailed),
                           ("request", telemetry._on_request), ("requestfinished", telemetry._on_request_done)):
                page.remove_listener(ev, fn)

    def _make_element(self, el: dict, form_key: str = "", revealed_by: str | None = None) -> dict:
        self.element_counter += 1
        item = {
            "element_key": f"E-{self.element_counter:04d}", "element_type": el["element_type"], "tag": el["tag"],
            "role": el["role"], "accessible_name": redact_text(el["accessible_name"], extra_secrets=self.secrets),
            "label": el["label"], "test_id": el["test_id"], "placeholder": el["placeholder"], "input_type": el["input_type"],
            "field_name": el["field_name"], "css": el["css"], "xpath": el["xpath"], "text": el["text"],
            "validation": el["validation"], "options": el["options"], "form_key": form_key, "href": el["href"],
            "is_destructive": el["is_destructive"], "is_logout": el["is_logout"], "visible": el["visible"],
            "disabled": el["disabled"], "covered_by": el.get("covered_by", ""), "locators": build_locators(el),
        }
        if revealed_by:
            item["revealed_by"] = revealed_by
        return item

    @staticmethod
    def _is_trigger(e: dict) -> bool:
        if e.get("disabled") or not e.get("visible", True) or e.get("is_destructive") or e.get("is_logout"):
            return False
        if e["element_type"] == "button" and not e.get("form_key"):
            return True
        href = e.get("href") or ""
        # No href, "#" or javascript: = the page's script decides where it goes (cart icons, "View details" cards).
        return e["element_type"] == "link" and (not href or href.endswith("#") or href.startswith("javascript:"))

    async def _explore_states(self, page: Page, url: str, info: dict) -> list[dict]:
        """Click safe, non-submitting controls (fresh page each time) and record what they reveal or change.

        Discovers dynamic UI that is invisible on first load: menus, modals, product lists, carts, tabs, accordions.
        Destructive controls, form submits and logout are never clicked. Explores up to three levels deep.
        """
        self._guard_on = True
        try:
            return await self._explore(page, url, info)
        finally:
            self._guard_on = False

    async def _explore(self, page: Page, url: str, info: dict) -> list[dict]:
        states: list[dict] = []
        budget = self.cfg.max_interactions
        page_elements = info["elements"]
        initially_visible = {e["css"] for e in page_elements if e.get("visible", True)}
        by_key = {e["element_key"]: e for e in page_elements}
        name_uses: dict[str, int] = {}

        def enqueue(path: list[str]) -> None:
            # Repeated controls (one "View details" per product card) are sampled, not explored one by one.
            name = (by_key[path[-1]]["accessible_name"] or by_key[path[-1]]["css"]).strip().lower()
            if name_uses.get(name, 0) >= 1:
                return
            name_uses[name] = name_uses.get(name, 0) + 1
            queue.append(path)

        queue: list[list[str]] = []
        for e in page_elements:
            if self._is_trigger(e):
                enqueue([e["element_key"]])
        seen_paths: set[tuple] = set()
        consecutive_failures = 0

        async def fresh() -> None:
            await self._pace()
            await page.goto("about:blank")  # a real reload, also for single-page-app routes
            if not await self._memory_goto(page, url):
                await page.goto(url, wait_until="domcontentloaded", timeout=self.cfg.page_timeout_ms)
            try:
                await page.wait_for_load_state("networkidle", timeout=3000)
            except Exception:
                pass
            await wait_for_stable(page)
            if await handle_overlays(page, self.overlay_policy):
                await wait_for_stable(page, 300, 3000)

        async def snapshot() -> dict:
            return await page.evaluate(EXTRACT_JS)

        # What the page's own storage held on arrival. Each path starts from it again: an "Add to cart" explored first
        # must not leave the cart full for the next path ("Reset App State" seen emptying a cart a visitor never filled).
        try:
            stored = await page.evaluate(_STORAGE_JS)
        except Exception:
            stored = None
        origin = urlparse(url).netloc

        async def restore() -> None:
            if stored is not None and urlparse(page.url).netloc == origin:
                try:
                    await page.evaluate(_RESTORE_JS, stored)
                except Exception:
                    pass

        while queue and budget > 0:
            if self.cancelled():
                break
            path = queue.pop(0)
            if tuple(path) in seen_paths:
                continue
            seen_paths.add(tuple(path))
            budget -= 1
            try:
                await restore()
                await fresh()
            except Exception as exc:  # slow/unavailable reload: skip this path, keep everything found so far
                self.errors.append({"stage": "interaction_exploration", "url": url, "error": redact_text(str(exc)).splitlines()[0][:200]})
                consecutive_failures += 1
                if consecutive_failures >= 3:
                    break
                continue
            consecutive_failures = 0
            ok = True
            for key in path[:-1]:  # replay the prefix to reach the parent state
                try:
                    await page.locator(by_key[key]["css"]).first.click(timeout=3000)
                    await page.wait_for_timeout(600)
                except Exception:
                    ok = False
                    break
            if not ok:
                continue
            try:
                before = await snapshot()
            except Exception:
                continue
            before_css = {e["css"] for e in before["elements"] if e["visible"]}
            before_names = {e["css"]: e["accessible_name"] for e in before["elements"]}
            before_scroll = await page.evaluate("() => window.scrollY")
            trig = by_key[path[-1]]
            self._guard_trigger = (trig.get("accessible_name") or trig["css"])[:80]
            mutations_before = self._mutations_seen
            try:
                await page.locator(trig["css"]).first.click(timeout=3000)
            except Exception:
                continue
            await page.wait_for_timeout(900)
            if self._mutations_seen > mutations_before:
                # The control tried to change data: it was blocked, and tests must treat it as data-changing.
                trig["changes_data"] = True
                states.append({"state_key": f"S-{len(states) + 1:03d}", "trigger_path": path, "effect": "changes_data",
                               "trigger_name": trig["accessible_name"][:80],
                               "blocked_requests": [m["method"] + " " + urlparse(m["url"]).path
                                                    for m in self.blocked_mutations[mutations_before - self._mutations_seen:]]})
                continue
            if normalize_url(page.url) != normalize_url(url):  # incl. client-side routes (#/...) and pushState
                states.append({"state_key": f"S-{len(states) + 1:03d}", "trigger_path": path, "effect": "navigation",
                               "trigger_name": trig["accessible_name"][:80], "navigates_to": route_of(page.url)})
                continue
            try:
                after = await snapshot()
            except Exception:
                continue
            revealed_raw = [e for e in after["elements"] if e["visible"] and e["css"] not in before_css]
            after_css = {e["css"] for e in after["elements"] if e["visible"]}
            # Repeated items (cards, rows) whose visible count changed => filtering / pagination behaviour.
            def counts(snap: dict) -> dict[str, int]:
                c: dict[str, int] = {}
                for e in snap["elements"]:
                    if e["visible"] and e["accessible_name"]:
                        c[e["accessible_name"]] = c.get(e["accessible_name"], 0) + 1
                return c
            bc, ac = counts(before), counts(after)
            # A filter leaves a list on screen with a different length; a count falling to 0 (a dialog's controls
            # vanishing as it closes) or the clicked control's own name is not a filter (Pilot: demoblaze "Close").
            clicked = (trig.get("accessible_name") or "").strip()
            count_changes = {n: {"before": bc.get(n, 0), "after": ac.get(n, 0)} for n in set(bc) | set(ac)
                             if max(bc.get(n, 0), ac.get(n, 0)) >= 2 and bc.get(n, 0) != ac.get(n, 0)
                             and ac.get(n, 0) > 0 and bc.get(n, 0) > 0 and n.strip() != clicked}
            if count_changes and not revealed_raw:
                # Counts that keep changing by themselves (a rotating carousel) are not a filter the click applied.
                await page.wait_for_timeout(1500)
                try:
                    again = counts(await snapshot())
                except Exception:
                    again = ac
                if any(again.get(n, 0) != v["after"] for n, v in count_changes.items()):
                    count_changes = {}
            hidden_count = len(before_css - after_css)
            changes = [{"css": e["css"], "before": before_names[e["css"]][:80], "after": e["accessible_name"][:80]}
                       for e in after["elements"] if e["css"] in before_names and e["visible"]
                       and before_names[e["css"]] != e["accessible_name"] and e["accessible_name"]][:5]
            scrolled_to = ""
            toggles = await page.evaluate("""(css) => { const e = document.querySelector(css); return !!e && ['data-toggle',
                'data-bs-toggle', 'aria-controls', 'aria-expanded'].some(a => e.hasAttribute(a)); }""", trig["css"])
            # A disclosure toggle (accordion, collapsible panel) opens content; any scroll is a side effect, not a link.
            if not revealed_raw and not toggles and abs(await page.evaluate("() => window.scrollY") - before_scroll) > 150:
                scrolled_to = await page.evaluate("""() => { const c = Array.from(document.querySelectorAll('[id]'))
                    .filter(e => { const b = e.getBoundingClientRect(); const pos = getComputedStyle(e).position;
                      return pos !== 'fixed' && pos !== 'sticky' && b.top >= -80 && b.top < innerHeight / 2 && b.height > 40; });
                    return c.length ? c[0].id : ''; }""")
            if not (revealed_raw or changes or scrolled_to or count_changes):
                continue
            revealed = []
            known_css = {e["css"]: e for e in page_elements}
            for el in revealed_raw[:40]:
                if el["css"] in known_css:  # already known (e.g. re-shown when returning home)
                    if el["css"] not in initially_visible:
                        known_css[el["css"]].setdefault("revealed_by", path[-1])
                    revealed.append(known_css[el["css"]])
                    continue
                item = self._make_element(el, "", revealed_by=path[-1])
                page_elements.append(item)
                by_key[item["element_key"]] = item
                known_css[item["css"]] = item
                revealed.append(item)
            for c in changes:
                c["element_key"] = known_css[c["css"]]["element_key"] if c["css"] in known_css else None
            state = {"state_key": f"S-{len(states) + 1:03d}", "trigger_path": path, "trigger_name": trig["accessible_name"][:80],
                     "effect": "reveal" if revealed else ("update" if changes else ("filter" if count_changes else "scroll")),
                     "count_changes": dict(list(count_changes.items())[:5]), "hidden_count": hidden_count,
                     "revealed": [e["element_key"] for e in revealed], "revealed_names": [e["accessible_name"][:50] for e in revealed if e["accessible_name"]][:15],
                     "changes": changes, "scrolled_to": scrolled_to}
            states.append(state)
            if len(path) < 3:  # deeper levels: explore controls that just appeared (e.g. "Add to cart" in a product list)
                for e in revealed:
                    if self._is_trigger(e) and e["element_key"] not in path:
                        enqueue(path + [e["element_key"]])
        await restore()
        _mark_ambiguous(page_elements)
        info["exploration"] = {"clicks": self.cfg.max_interactions - budget, "budget": self.cfg.max_interactions,
                               "unexplored": len(queue)}
        if states:
            try:
                await fresh()
            except Exception:
                pass
        return states


# A visible validation or error message after a submit (page-level), or the browser's own message on a field.
_SHOWN_ERROR_JS = """() => {
  const inv = Array.from(document.querySelectorAll('input,textarea,select')).find(e => e.validationMessage);
  if (inv) return inv.validationMessage;
  const sel = '[role=alert], .error, .errors, .invalid-feedback, .field-error, [aria-live=assertive], .alert-danger, [data-test=error]';
  return Array.from(document.querySelectorAll(sel)).filter(e => e.offsetParent !== null)
    .map(e => (e.innerText || '').trim()).filter(Boolean).join(' | ').slice(0, 200);
}"""
_STORAGE_JS = "() => ({local: Object.assign({}, localStorage), session: Object.assign({}, sessionStorage)})"
_RESTORE_JS = """(s) => { localStorage.clear(); sessionStorage.clear();
  for (const [k, v] of Object.entries(s.local || {})) localStorage.setItem(k, v);
  for (const [k, v] of Object.entries(s.session || {})) sessionStorage.setItem(k, v); }"""


def _read_only_query(request) -> bool:
    """A GraphQL query (not a mutation) sent with POST only reads data; single-page apps need these to render."""
    try:
        body = request.post_data or ""
    except Exception:
        return False
    if '"query"' not in body:
        return False
    try:
        data = json.loads(body)
    except ValueError:
        return False
    items = data if isinstance(data, list) else [data]
    return all(isinstance(i, dict) and isinstance(i.get("query"), str) and
               not re.match(r"\s*mutation\b", i["query"]) for i in items)


async def discover(config: DiscoveryConfig, **kwargs) -> dict[str, Any]:
    return await Crawler(config, **kwargs).run()
