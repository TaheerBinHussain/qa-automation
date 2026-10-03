"""Baseline learning: errors a page shows before any test does anything.

During discovery every page is loaded twice with no interaction. Each failed request and console error gets a
signature (what failed, not when or with which cache-buster). Then:

* seen on both loads   -> "stable": the page always has it. Tests that act on the page do not fail on it; the
                          page-load (smoke) and regression-guard tests still report it, once per cause, with every
                          page it appears on. Third-party and platform entries are noise as before.
* seen on one load     -> "flaky": never fails any test (recorded as an observation).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

_VOLATILE = re.compile(r"[0-9a-f]{8,}|\d+")


def _path(url: str) -> str:
    """Page identity: path plus a single-page app's client-side route (/#/contact)."""
    p = urlparse(url or "")
    route = p.fragment.lstrip("!").rstrip("/") if p.fragment.startswith(("/", "!/")) else ""
    return ((p.path or "/").rstrip("/") or "/") + (f"#{route}" if route else "")


def request_signature(e: dict) -> str:
    status = e.get("status")
    outcome = str(status) if status else re.sub(r"\s.*", "", str(e.get("error") or "failed"))[:40]
    return f"req|{(e.get('method') or 'GET').upper()}|{urlparse(e.get('url') or '').hostname or ''}" \
           f"{_VOLATILE.sub('#', _path(e.get('url', '')))}|{outcome}"


def console_signature(c: dict) -> str:
    text = re.sub(r"https?://\S+", "<url>", c.get("text") or "")
    return f"con|{c.get('type', '')}|{_VOLATILE.sub('#', text)[:200]}"


def signatures(telemetry) -> set[str]:
    return {request_signature(e) for e in telemetry.requests_failed} | \
        {console_signature(c) for c in telemetry.console if c.get("type") in ("pageerror", "error")}


def learn(first: set[str], second: set[str]) -> dict:
    return {"stable": sorted(first & second), "flaky": sorted(first ^ second)}


@dataclass
class Baseline:
    """Per-page baseline from discovery: {path: {"stable": [...], "flaky": [...]}}."""

    pages: dict[str, dict] = field(default_factory=dict)

    @classmethod
    def from_app_map(cls, app_map: dict | None) -> "Baseline":
        pages = {}
        for p in (app_map or {}).get("pages", []):
            b = p.get("baseline")
            if b:
                pages[_path(p.get("url") or p.get("route", ""))] = b
        return cls(pages)

    @classmethod
    def from_dict(cls, d: dict | None) -> "Baseline":
        return cls(dict(d or {}))

    def as_dict(self) -> dict:
        return self.pages

    def __bool__(self) -> bool:
        return bool(self.pages)

    def site_wide(self) -> set[str]:
        """Stable on at least half of the baselined pages (and on two or more): the site always has it, on pages
        discovery never loaded plainly too (e.g. the page shown after submitting a form)."""
        if not hasattr(self, "_site_wide"):
            counts: dict[str, int] = {}
            for b in self.pages.values():
                for sig in b.get("stable", []):
                    counts[sig] = counts.get(sig, 0) + 1
            n = len(self.pages)
            self._site_wide = {sig for sig, k in counts.items() if k >= 2 and k * 2 >= n}
        return self._site_wide

    def status(self, signature: str, page_url: str) -> str:
        """'stable', 'flaky' or '' for an entry seen while on `page_url`. Flaky anywhere is flaky everywhere."""
        b = self.pages.get(_path(page_url)) or {}
        if signature in b.get("stable", []) or signature in self.site_wide():
            return "stable"
        if signature in b.get("flaky", []) or any(signature in x.get("flaky", []) for x in self.pages.values()):
            return "flaky"
        return ""
