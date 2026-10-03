"""Origin classification for requests and console messages seen during discovery and execution.

Only the site under test can make a test fail. Every failed request and console message is labelled:

* first_party         the site's own document, scripts, styles, API calls (target domain and configured hosts)
* platform            code the hosting platform injects (e.g. Shopify web pixels, wallets, checkout runtime)
* platform_telemetry  analytics / metrics beacons served from the site or its platform (e.g. Shopify monorail)
* third_party         any other host (ad pixels, review widgets, captcha, error trackers)
* browser             the browser itself (chrome-error:// pages, about:blank)
* unknown             no source URL (eval'd or injected code); never attributed to the site

Failures of anything but first_party are recorded as observations and never fail a test.
Platform profiles hold the known endpoints of a hosting platform; projects can extend them via settings.
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from app.services.scope import _host_matches, normalize_host

FIRST_PARTY = "first_party"
PLATFORM = "platform"
PLATFORM_TELEMETRY = "platform_telemetry"
THIRD_PARTY = "third_party"
BROWSER = "browser"
UNKNOWN = "unknown"
IGNORED = "ignored"  # matched a project-configured ignore pattern

# Analytics / metrics endpoints common to many sites. Served from the site's own host they are telemetry, not features.
GENERIC_TELEMETRY = re.compile(
    r"/(g|j)/collect\b|/collect\?|/v1/(traces|metrics|logs)\b|/otlp\b|/_vercel/(insights|speed-insights)|/cdn-cgi/rum|"
    r"/beacon\b|/api/ingest\b|/rum\?", re.I)
# Console messages emitted by browser features of third-party sign-in widgets (Google One Tap / FedCM).
GENERIC_CONSOLE_NOISE = re.compile(r"Provider's accounts list is empty|\bFedCM\b|\[GSI_LOGGER\]", re.I)
# Only a sandboxed iframe (ad/pixel sandboxes) can raise this; the page under test is never sandboxed by the runner.
SANDBOXED_FRAME = re.compile(r"context is sandboxed and lacks the 'allow-same-origin' flag", re.I)
_STACK_URL = re.compile(r"(https?://[^\s()]+?):\d+:\d+")
_NON_NETWORK_SCHEMES = ("data", "blob", "about", "chrome-error", "chrome-extension", "chrome", "devtools")


@dataclass(frozen=True)
class PlatformProfile:
    name: str
    telemetry: re.Pattern  # URL regex: analytics / metrics beacons
    runtime: re.Pattern  # URL regex: platform-owned scripts and endpoints, on any host
    hosts: tuple[str, ...]  # platform-owned hosts (scope-style patterns)
    merchant_assets: re.Pattern  # URL regex: the site's own files served from platform hosts (count as first party)
    console: re.Pattern  # console texts known to come from platform code
    detect_url: re.Pattern  # a request URL matching this reveals the platform
    detect_headers: tuple[tuple[str, re.Pattern], ...]  # (header, value regex) on the main document response


SHOPIFY = PlatformProfile(
    name="shopify",
    telemetry=re.compile(
        r"/\.well-known/shopify/monorail/|monorail-edge\.shopifysvc\.com|://[^/]+/api/collect(?:[/?]|$)|"
        r"error-analytics-[a-z-]+\.shopifysvc\.com|/cdn/s/trekkie\.", re.I),
    runtime=re.compile(r"/cdn/wpm/|/web-pixels[@/]|/wpm@|/cdn/shopifycloud/|/checkouts/internal/|/cdn/s/|/\.well-known/shopify/",
                       re.I),
    hosts=("cdn.shopify.com", "*.shopify.com", "shop.app", "*.shop.app", "*.shopifycloud.com", "*.shopifysvc.com",
           "*.shopifycdn.com"),
    merchant_assets=re.compile(r"cdn\.shopify\.com/s/files/|/cdn/shop/", re.I),
    console=re.compile(r"Suppressed error while exporting metrics|shop_events_listener|portable-wallets|"
                       r"web-pixels-manager|\[shopify", re.I),
    detect_url=re.compile(r"/cdn/shop/|//cdn\.shopify\.com/|/\.well-known/shopify/|/cdn/wpm/|/web-pixels[@/]", re.I),
    detect_headers=(("x-shopid", re.compile(r".")), ("powered-by", re.compile(r"shopify", re.I)),
                    ("x-shopify-stage", re.compile(r"."))),
)

PLATFORM_PROFILES: dict[str, PlatformProfile] = {"shopify": SHOPIFY}


_TLD = None


def _tld():
    """Public-suffix list (bundled snapshot, never fetched at run time), private suffixes included so customers of
    shared hosts (name.github.io, shop.myshopify.com) are separate sites."""
    global _TLD
    if _TLD is None:
        try:
            import tldextract

            _TLD = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None, include_psl_private_domains=True)
        except Exception:  # library missing: fall back to the built-in guess below
            _TLD = False
    return _TLD


def registrable_domain(host: str) -> str:
    """eTLD+1 from the public-suffix list: example.com, example.co.uk, example.com.au, name.github.io."""
    host = normalize_host(host)
    try:
        ipaddress.ip_address(host)
        return host  # an IP address has no parent domain
    except ValueError:
        pass
    ex = _tld()
    if ex:
        r = ex(host)
        dom = getattr(r, "top_domain_under_public_suffix", None) or r.registered_domain
        if dom:
            return dom
        if "." not in host:
            return host
    labels = host.split(".")
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in ("co", "com", "org", "net", "ac", "gov", "edu", "ne", "or"):
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def _compile_any(patterns: list[str]) -> re.Pattern | None:
    good = []
    for p in patterns or []:
        try:
            re.compile(p)
            good.append(f"(?:{p})")
        except re.error:
            continue
    return re.compile("|".join(good), re.I) if good else None


@dataclass
class OriginRules:
    """Per-project origin settings (project.settings["origin_rules"])."""

    platform: str = "auto"  # "auto" (detect), a profile name, or "none"
    first_party_hosts: list[str] = field(default_factory=list)
    third_party_hosts: list[str] = field(default_factory=list)
    telemetry_patterns: list[str] = field(default_factory=list)
    ignore_console_patterns: list[str] = field(default_factory=list)

    @classmethod
    def from_settings(cls, raw: dict[str, Any] | None) -> "OriginRules":
        raw = raw or {}
        return cls(platform=str(raw.get("platform") or "auto").lower(),
                   first_party_hosts=list(raw.get("first_party_hosts") or []),
                   third_party_hosts=list(raw.get("third_party_hosts") or []),
                   telemetry_patterns=list(raw.get("telemetry_patterns") or []),
                   ignore_console_patterns=list(raw.get("ignore_console_patterns") or []))


# Hosting/CDN/storage providers a site may serve its own files from. Such a host is the site's own only when it carries
# the site's brand (zahrun.b-cdn.net, res.cloudinary.com/zahrun/, storage.googleapis.com/zahrun-media/).
CDN_PROVIDERS = ("cloudfront.net", "b-cdn.net", "azureedge.net", "akamaized.net", "akamaihd.net", "fastly.net",
                 "imgix.net", "cloudinary.com", "googleapis.com", "amazonaws.com", "digitaloceanspaces.com",
                 "wp.com", "netlify.app", "vercel.app", "pages.dev", "r2.dev", "bunnycdn.com", "kxcdn.com",
                 "jsdelivr.net", "sanity.io", "ctfassets.net", "prismic.io", "storyblok.com", "squarespace-cdn.com",
                 "wixstatic.com", "website-files.com")


def brand_of(host: str) -> str:
    dom = registrable_domain(host)
    return dom.split(".")[0] if dom and not _is_ip(dom) else ""


def _is_ip(h: str) -> bool:
    try:
        ipaddress.ip_address(h)
        return True
    except ValueError:
        return False


class OriginClassifier:
    """Classifies URLs and console messages for one target. Shared by all tests of a run, so detection carries over."""

    def __init__(self, base_url: str, rules: OriginRules | None = None) -> None:
        self.rules = rules or OriginRules()
        host = normalize_host(urlparse(base_url).hostname or "")
        root = registrable_domain(host) if host else ""
        self.first_party_hosts = [h for h in ([host, root, f"*.{root}"] if root else []) + self.rules.first_party_hosts if h]
        self._telemetry = _compile_any(self.rules.telemetry_patterns)
        self._ignore_console = _compile_any(self.rules.ignore_console_patterns)
        self.profile: PlatformProfile | None = PLATFORM_PROFILES.get(self.rules.platform)
        self._detect = self.rules.platform == "auto"
        self.root = root
        self.brand = brand_of(host) if host else ""
        self.learned_hosts: set[str] = set()  # CDN hosts recognised as serving the site's own files

    @property
    def platform(self) -> str:
        return self.profile.name if self.profile else ""

    # ---- platform detection ----
    def observe_url(self, url: str) -> None:
        if self._detect and self.profile is None:
            for p in PLATFORM_PROFILES.values():
                if p.detect_url.search(url or ""):
                    self.profile = p
                    return

    def observe_headers(self, headers: dict[str, str]) -> None:
        if self._detect and self.profile is None:
            lower = {k.lower(): v or "" for k, v in (headers or {}).items()}
            for p in PLATFORM_PROFILES.values():
                if any(h in lower and rx.search(lower[h]) for h, rx in p.detect_headers):
                    self.profile = p
                    return

    # ---- classification ----
    def is_first_party_host(self, host: str, url: str = "") -> bool:
        host = normalize_host(host)
        if not host:
            return False
        if any(_host_matches(host, p) for p in self.first_party_hosts):
            return True
        return self._own_cdn(host, url)

    def _own_cdn(self, host: str, url: str) -> bool:
        """A CDN, storage or headless-CMS host that carries the site's brand serves the site's own files."""
        b = self.brand
        if len(b) < 4:
            return False
        dom = registrable_domain(host)
        sub = host[: -len(dom)].rstrip(".") if dom and host.endswith(dom) else ""
        first_seg = (urlparse(url).path or "/").strip("/").split("/")[0].lower() if url else ""
        provider = any(dom == p or dom.endswith("." + p) for p in CDN_PROVIDERS) or \
            any(host.endswith("." + p) or host == p for p in CDN_PROVIDERS)
        own = False
        if provider:
            label = dom.split(".")[0] if dom else ""
            own = b in sub.lower() or b in label.lower() or (first_seg and b in first_seg)
        elif dom and dom != self.root:
            # A separate asset domain named after the brand (zahrun-cdn.com, zahrunstatic.net).
            label = dom.split(".")[0].lower()
            own = len(b) >= 5 and label != b and label.startswith(b) and re.fullmatch(
                rf"{re.escape(b)}[-_]?(cdn|static|assets?|media|img|images|files|content|uploads?)\d*", label) is not None
        if own:
            self.learned_hosts.add(host)
        return own

    def classify_url(self, url: str, resource_type: str = "") -> str:
        parsed = urlparse(url or "")
        if parsed.scheme in _NON_NETWORK_SCHEMES:
            return BROWSER
        host = normalize_host(parsed.hostname or "")
        if not host:
            return UNKNOWN
        if any(_host_matches(host, p) for p in self.rules.third_party_hosts):
            return THIRD_PARTY
        first = self.is_first_party_host(host, url)
        if self._telemetry and self._telemetry.search(url):
            return PLATFORM_TELEMETRY if first else THIRD_PARTY
        p = self.profile
        if p is not None:
            if p.telemetry.search(url):
                return PLATFORM_TELEMETRY
            if p.merchant_assets.search(url):
                return FIRST_PARTY
            if p.runtime.search(url) or any(_host_matches(host, h) for h in p.hosts):
                return PLATFORM
        if GENERIC_TELEMETRY.search(url) or resource_type in ("beacon", "ping"):
            return PLATFORM_TELEMETRY if first else THIRD_PARTY
        return FIRST_PARTY if first else THIRD_PARTY

    def classify_console(self, entry: dict) -> str:
        """Origin of a console message or uncaught exception ({"type", "text", "url", "stack"})."""
        text = entry.get("text") or ""
        if self._ignore_console and self._ignore_console.search(text):
            return IGNORED
        if self.profile is not None and self.profile.console.search(text + " " + (entry.get("stack") or "")):
            return PLATFORM
        if GENERIC_CONSOLE_NOISE.search(text):
            return THIRD_PARTY
        urls = stack_urls(entry.get("stack") or "")
        if urls:
            origins = [self.classify_url(u) for u in urls]
            # An exception that propagated through the site's own code is the site's, wherever it was thrown.
            return FIRST_PARTY if FIRST_PARTY in origins else origins[0]
        if SANDBOXED_FRAME.search(text):
            return PLATFORM if self.profile is not None else THIRD_PARTY
        if entry.get("url"):
            return self.classify_url(entry["url"])
        return UNKNOWN


def stack_urls(stack: str) -> list[str]:
    return [m.group(1) for m in _STACK_URL.finditer(stack or "")]
