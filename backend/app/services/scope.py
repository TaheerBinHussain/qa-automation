"""Domain allowlist / testing-scope enforcement and SSRF protection.

Every navigation and every browser sub-request during discovery and execution
is checked here. Requests to hosts outside the target's allowlist are aborted
and recorded, so no run can escape the configured target domains.
"""
from __future__ import annotations

import ipaddress
import re
import socket
import time
from dataclasses import dataclass, field
from fnmatch import fnmatch
from urllib.parse import urlparse

from app.core.config import settings

# Cloud metadata and other never-allowed destinations.
_ALWAYS_BLOCKED_NETS = [
    ipaddress.ip_network("169.254.0.0/16"),  # link-local incl. cloud metadata 169.254.169.254
    ipaddress.ip_network("fd00:ec2::254/128"),
    ipaddress.ip_network("0.0.0.0/8"),
]
_ALLOWED_SCHEMES = {"http", "https"}


class ScopeViolation(Exception):
    pass


def normalize_host(host: str) -> str:
    return (host or "").strip().lower().rstrip(".")


def host_of(url: str) -> str:
    return normalize_host(urlparse(url).hostname or "")


def default_allowlist_for(url: str) -> list[str]:
    host = host_of(url)
    return [host] if host else []


def _wildcard_in_domain(pattern: str) -> bool:
    """True when a wildcard touches the last two labels, e.g. 'example.*' or '*example.com'."""
    return any(ch in "".join(pattern.split(".")[-2:]) for ch in "*?[")


def _host_matches(host: str, pattern: str) -> bool:
    pattern = normalize_host(pattern)
    if not pattern:
        return False
    if pattern.startswith("*.") and not any(ch in pattern[2:] for ch in "*?["):
        # *.example.com matches sub.example.com and example.com
        return host == pattern[2:] or host.endswith(pattern[1:])
    if host == pattern:
        return True
    # Other wildcards only ever match subdomains of the pattern's own registrable domain,
    # so 'example.*' can never match 'example.evil.com'.
    if _wildcard_in_domain(pattern):
        return False
    return fnmatch(host, pattern) and host.split(".")[-2:] == pattern.split(".")[-2:]


def _ip_is_blocked(ip: ipaddress._BaseAddress, allow_private: bool) -> bool:
    if any(ip in net for net in _ALWAYS_BLOCKED_NETS if ip.version == net.version):
        return True
    if ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        return True
    if not allow_private and (ip.is_private or ip.is_loopback):
        return True
    return False


def resolve_and_check(host: str, allow_private: bool) -> None:
    for attempt in range(3):  # a transient DNS failure (a flaky network) is not "outside the allowlist"
        try:
            infos = socket.getaddrinfo(host, None)
            break
        except socket.gaierror as exc:
            if attempt == 2:
                raise ScopeViolation(f"Host '{host}' could not be resolved (DNS lookup failed; check the network)") from exc
            time.sleep(1.5)
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if _ip_is_blocked(ip, allow_private):
            raise ScopeViolation(f"Host '{host}' resolves to a blocked address range")


TRACKING_HOST = re.compile(r"(googletagmanager|google-analytics|googleadservices|doubleclick|facebook|fbcdn\.net/signals|"
                           r"tiktok|hotjar|contentsquare|clarity\.ms|segment\.(io|com)|mixpanel|hubspot|intercom|"
                           r"monorail|otlp|sentry|newrelic|nr-data|datadog|bing\.com|linkedin|twitter|snapchat|pinterest|"
                           # Advertising: never part of what is being tested (Pilot 3: ads loaded as "static files")
                           r"googlesyndication|adservice\.google|googleads|amazon-adsystem|adnxs|taboola|outbrain|criteo|"
                           r"pubmatic|rubiconproject|openx|adsrvr|moatads|scorecardresearch)", re.I)
ASSET_TYPES = {"script", "stylesheet", "font", "image", "media"}


def summarize_blocked(blocked: list[dict]) -> list[dict]:
    """Group blocked requests by host and recommend: allow CDNs the site needs, keep tracking/analytics blocked."""
    hosts: dict[str, dict] = {}
    for b in blocked:
        host = urlparse(b.get("url", "")).hostname or ""
        if not host:
            continue
        h = hosts.setdefault(host, {"host": host, "count": 0, "resource_types": set()})
        h["count"] += 1
        h["resource_types"].add(b.get("resource_type") or "other")
    out = []
    for h in hosts.values():
        types = sorted(h["resource_types"])
        tracking = bool(TRACKING_HOST.search(h["host"]))
        needed = not tracking and bool(set(types) & ASSET_TYPES)
        out.append({"host": h["host"], "count": h["count"], "resource_types": types,
                    "recommendation": "allow" if needed else "keep_blocked",
                    "reason": "Tracking / analytics — safe to keep blocked" if tracking else
                              ("The site loads its own scripts, styles or media from here; blocking it can break the site during tests"
                               if needed else "Not needed to render the site")})
    return sorted(out, key=lambda x: (x["recommendation"] != "allow", -x["count"]))


@dataclass
class Scope:
    allowed_domains: list[str]
    excluded_paths: list[str] = field(default_factory=list)
    allow_private: bool = settings.allow_private_network_targets
    blocked: list[dict] = field(default_factory=list)
    # Static assets (fonts, stylesheets, scripts, images, media) a page loads from other hosts are fetched the way any
    # visitor's browser fetches them: GET only, never tracking hosts, never private addresses. Navigation and data
    # requests (fetch/XHR/forms) to hosts outside the allowlist stay blocked. Project setting auto_allow_asset_hosts.
    allow_static_assets: bool = True
    # Requests the page itself makes (fetch/XHR, scripts...) to other hosts of the same registered domain as the target
    # (shop.example.com -> api.example.com): the site's own backend. Never page visits. Setting auto_allow_site_hosts.
    allow_site_family: bool = True
    auto_allowed: dict[str, int] = field(default_factory=dict)
    _resolved_ok: set[str] = field(default_factory=set)

    def is_url_allowed(self, url: str) -> bool:
        parsed = urlparse(url)
        if parsed.scheme in ("data", "blob", "about"):
            return True  # in-page resources, no network egress
        if parsed.scheme not in _ALLOWED_SCHEMES:
            return False
        host = normalize_host(parsed.hostname or "")
        if not host or not any(_host_matches(host, p) for p in self.allowed_domains):
            return False
        if host not in self._resolved_ok and host != settings.preview_internal_host:
            try:
                resolve_and_check(host, self.allow_private)
            except ScopeViolation:
                return False
            self._resolved_ok.add(host)
        return True

    def is_request_allowed(self, url: str, resource_type: str = "", method: str = "GET") -> bool:
        """A browser request: in scope, or a static asset the page needs from another host (see allow_static_assets)."""
        if self.is_url_allowed(url):
            return True
        parsed = urlparse(url)
        host = normalize_host(parsed.hostname or "")
        if self.allow_site_family and resource_type != "document" and host and self._same_site(host):
            if host not in self._resolved_ok:
                try:
                    resolve_and_check(host, self.allow_private)
                except ScopeViolation:
                    return False
                self._resolved_ok.add(host)
            self.auto_allowed[host] = self.auto_allowed.get(host, 0) + 1
            return True
        if not (self.allow_static_assets and method.upper() == "GET" and resource_type in ASSET_TYPES):
            return False
        if parsed.scheme not in ("http", "https") or not host or TRACKING_HOST.search(host):
            return False
        if host not in self._resolved_ok:
            try:
                resolve_and_check(host, self.allow_private)
            except ScopeViolation:
                return False
            self._resolved_ok.add(host)
        self.auto_allowed[host] = self.auto_allowed.get(host, 0) + 1
        return True

    def _same_site(self, host: str) -> bool:
        from app.services.execution.origin import registrable_domain

        exact = [normalize_host(d) for d in self.allowed_domains if d and not any(ch in d for ch in "*?[")]
        site = {registrable_domain(d) for d in exact}
        return registrable_domain(host) in site and host not in exact

    def explain(self, url: str) -> str:
        """Why a URL is not allowed, in words: outside the allowlist, a blocked address, or a DNS failure."""
        parsed = urlparse(url)
        host = normalize_host(parsed.hostname or "")
        if parsed.scheme not in _ALLOWED_SCHEMES or not host:
            return f"{url} is not a web address the platform can test"
        if not any(_host_matches(host, p) for p in self.allowed_domains):
            return f"{host} is outside the target's allowed domains ({', '.join(self.allowed_domains)})"
        try:
            resolve_and_check(host, self.allow_private)
        except ScopeViolation as exc:
            return str(exc)
        return ""

    def is_path_excluded(self, url: str) -> bool:
        path = urlparse(url).path or "/"
        return any(fnmatch(path, pat) for pat in self.excluded_paths if pat)

    def check_navigation(self, url: str) -> None:
        if not self.is_url_allowed(url):
            raise ScopeViolation(f"URL outside configured testing scope: {url}")
        if self.is_path_excluded(url):
            raise ScopeViolation(f"URL path excluded by testing scope: {url}")

    def record_block(self, url: str, resource_type: str = "", reason: str = "outside_allowlist") -> None:
        if len(self.blocked) < 500:
            self.blocked.append({"url": url[:500], "resource_type": resource_type, "reason": reason})


def validate_target_url(url: str, allowed_domains: list[str]) -> None:
    """Validate a target URL when it is configured (scheme, host in allowlist, SSRF-safe resolution)."""
    parsed = urlparse(url)
    if parsed.scheme not in _ALLOWED_SCHEMES:
        raise ScopeViolation("Only http and https URLs are supported")
    if not parsed.hostname:
        raise ScopeViolation("URL must include a host")
    if parsed.username or parsed.password:
        raise ScopeViolation("Do not embed credentials in the URL; configure a credential instead")
    host = normalize_host(parsed.hostname)
    if not any(_host_matches(host, p) for p in allowed_domains):
        raise ScopeViolation("Target host must be included in the allowed domains")
    for pattern in allowed_domains:
        p = normalize_host(pattern)
        if p in ("*", "*.*") or p.startswith("*.") and "." not in p[2:]:
            raise ScopeViolation(f"Allowlist entry '{pattern}' is too broad")
        if _wildcard_in_domain(p):
            raise ScopeViolation(f"Allowlist entry '{pattern}': wildcards are only allowed in subdomains (e.g. *.example.com)")
    if host != settings.preview_internal_host:  # the platform's own sandbox is always a permitted target
        resolve_and_check(host, settings.allow_private_network_targets)
