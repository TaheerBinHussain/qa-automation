"""Crawl control for sites of any size (Part 2): canonical URLs, crawl traps, sitemap seeds and template sampling.

A site with 5,000 product pages has a handful of page templates. Discovery visits a few samples of each template,
counts the rest as found, and reports "N pages found, T templates, S sampled", instead of crawling every page.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlencode, urlparse

# Session identifiers in URLs create endless duplicates of the same page.
SESSION_PARAMS = {"sid", "sessionid", "session_id", "phpsessid", "jsessionid", "cfid", "cftoken", "aspsessionid", "s_id",
                  "zenid", "osCsid".lower()}
TRACKING_PREFIXES = ("utm_", "fbclid", "gclid", "mc_", "_hs", "yclid", "msclkid", "ref_", "_ga")
# Path segments after which the next segment is an item slug (products, posts, categories...).
_COLLECTION_SEGMENTS = {"products", "product", "collections", "collection", "blogs", "blog", "articles", "article", "posts",
                        "post", "items", "item", "p", "categories", "category", "tag", "tags", "author", "news", "docs",
                        "shop", "store", "catalog", "c", "events", "event", "page", "recipes", "jobs", "listing", "listings"}
_DATE_SEG = re.compile(r"^(19|20)\d{2}$|^\d{1,2}$")
_ID_SEG = re.compile(r"^\d+$|^[0-9a-f]{8}-[0-9a-f-]{27,}$|^[0-9a-f]{24,}$", re.I)


def canonical_url(url: str) -> str:
    """Scheme/host lower-cased, fragment dropped (unless it is a client-side route, '#/...'), tracking and session
    parameters dropped, remaining parameters sorted, no trailing slash."""
    p = urlparse(url)
    path = p.path or "/"
    # The trailing slash is kept: many servers route /a/ and /a differently (one of them can be a 404).
    params = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
              if k.lower() not in SESSION_PARAMS and not k.lower().startswith(TRACKING_PREFIXES)]
    query = urlencode(sorted(params))
    frag = p.fragment if p.fragment.startswith(("/", "!/")) else ""
    path = re.sub(r";jsessionid=[^/?#]*", "", path, flags=re.I)
    return f"{p.scheme}://{(p.netloc or '').lower()}{path}" + (f"?{query}" if query else "") + (f"#{frag}" if frag else "")


def url_template(url: str) -> str:
    """Pages built from one template share this key. Item slugs after collection words, ids, dates and query values
    are folded: /collections/x/products/y?page=2 -> /collections/*/products/*?page=*"""
    p = urlparse(url)
    route = p.fragment if p.fragment.startswith(("/", "!/")) else ""
    segs = [s for s in ((route.lstrip("!") if route else p.path) or "/").split("/") if s]
    out = []
    for i, s in enumerate(segs):
        prev = segs[i - 1].lower() if i else ""
        if _ID_SEG.match(s) or _DATE_SEG.match(s) or prev in _COLLECTION_SEGMENTS:
            out.append("*")
        else:
            out.append(s.lower())
    keys = sorted({k for k, _ in parse_qsl(p.query) if k.lower() not in SESSION_PARAMS
                   and not k.lower().startswith(TRACKING_PREFIXES)})
    return ("#" if route else "") + "/" + "/".join(out) + (("?" + "&".join(f"{k}=*" for k in keys)) if keys else "")


@dataclass
class TrapGuard:
    """Decides which URLs to visit. Everything seen is counted per template, visited or not."""

    samples_per_template: int = 3
    max_query_variants: int = 3  # faceted filters / sort orders of one path
    max_segments: int = 12
    found: dict[str, set[str]] = field(default_factory=dict)  # template -> canonical urls seen
    sampled: dict[str, list[str]] = field(default_factory=dict)  # template -> canonical urls visited
    variants: dict[str, set[str]] = field(default_factory=dict)  # path template -> filtered/sorted urls visited
    rejected: dict[str, int] = field(default_factory=dict)

    def see(self, url: str) -> None:
        c = canonical_url(url)
        self.found.setdefault(url_template(c), set()).add(c)

    def admit(self, url: str) -> tuple[bool, str]:
        c = canonical_url(url)
        tpl = url_template(c)
        self.found.setdefault(tpl, set()).add(c)
        p = urlparse(c)
        segs = [s for s in p.path.split("/") if s]
        if len(segs) > self.max_segments or _repeats(segs):
            return self._no("path_trap")
        if p.query and not _identity_query(p.query):
            # Filter/sort/view combinations of one page template (all calendar days share one budget).
            v = self.variants.setdefault(url_template(p._replace(query="").geturl()), set())
            if c not in v and len(v) >= self.max_query_variants:
                return self._no("query_variants")
        taken = self.sampled.setdefault(tpl, [])
        if c not in taken and len(taken) >= self.samples_per_template:
            return self._no("template_sampled")
        return True, ""

    def visited(self, url: str) -> None:
        c = canonical_url(url)
        tpl = url_template(c)
        if c not in self.sampled.setdefault(tpl, []):
            self.sampled[tpl].append(c)
        p = urlparse(c)
        if p.query and not _identity_query(p.query):
            self.variants.setdefault(url_template(p._replace(query="").geturl()), set()).add(c)

    def _no(self, reason: str) -> tuple[bool, str]:
        self.rejected[reason] = self.rejected.get(reason, 0) + 1
        return False, reason

    def summary(self) -> dict:
        templates = [{"template": t, "found": len(urls), "sampled": len(self.sampled.get(t, [])),
                      "examples": sorted(self.sampled.get(t, []))[:3] or sorted(urls)[:3]}
                     for t, urls in sorted(self.found.items(), key=lambda kv: -len(kv[1]))]
        return {"pages_found": sum(len(u) for u in self.found.values()), "templates_found": len(self.found),
                "templates_sampled": sum(1 for t in templates if t["sampled"]),
                "pages_sampled": sum(t["sampled"] for t in templates), "templates": templates[:200],
                "skipped": dict(self.rejected)}


_IDENTITY_PARAMS = {"p", "page_id", "id", "post", "post_id", "article", "product", "product_id", "item", "cat", "category",
                    "slug", "page"}


def _identity_query(query: str) -> bool:
    """A query that names which page to show (WordPress ?p=12, ?page_id=5, ?id=7) rather than how to filter it."""
    params = parse_qsl(query)
    return len(params) == 1 and params[0][0].lower() in _IDENTITY_PARAMS


def _repeats(segs: list[str]) -> bool:
    """/a/b/a/b/a/b: a link that keeps appending the same path (calendar and relative-link traps)."""
    for n in (1, 2, 3):
        if len(segs) >= n * 3:
            tail = segs[-n * 3:]
            if tail[:n] == tail[n:2 * n] == tail[2 * n:]:
                return True
    return False


def parse_sitemap(xml_text: str) -> tuple[list[str], list[str]]:
    """(page urls, child sitemap urls) from a sitemap or sitemap index. Invalid XML gives nothing."""
    try:
        root = ET.fromstring(xml_text.strip().encode())
    except ET.ParseError:
        return [], []
    tag = root.tag.split("}")[-1]
    locs = [el.text.strip() for el in root.iter() if el.tag.split("}")[-1] == "loc" and el.text]
    return ([], locs) if tag == "sitemapindex" else (locs, [])


def sitemap_urls_from_robots(robots_text: str) -> list[str]:
    return [m.group(1).strip() for m in re.finditer(r"(?im)^\s*sitemap:\s*(\S+)", robots_text or "")]


NOT_FOUND_TEXT = re.compile(r"\b(404|not found|page not found|does not exist|no longer available|error)\b", re.I)


def is_error_page(p: dict) -> bool:
    """A page that answered an error status and shows an error (not an app page served with the wrong status)."""
    return (p.get("status_code") or 200) >= 400 and not p.get("app_rendered")
