"""Deterministic coverage gaps: what discovery observed that no executed test covered.

A form repeated on every page (a footer newsletter signup, a header search) is one global form: tested once, it is
covered everywhere. Pages that share a route template (product pages) are covered when one of them is tested. A test
that safe mode did not run does not cover anything, and the gap says so.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

GAP_CATEGORIES = ("functional", "validation", "negative", "boundary", "navigation", "authentication", "session",
                  "error_handling", "responsive")


def _path(u: str) -> str:
    return (urlparse(u or "").path or u or "/").rstrip("/") or "/"


_COLLECTION_SEGMENTS = {"products", "product", "collections", "collection", "blogs", "blog", "articles", "article",
                        "items", "item", "p", "categories", "category"}


def page_template(route: str) -> str:
    """Pages built from one template share this key: /collections/4mm and /collections/all -> /collections/*,
    /collections/x/products/y -> /collections/*/products/*. Numeric and uuid ids are folded too."""
    from app.services.generation.heuristic import route_template

    parts = route_template(_path(route)).split("/")
    return "/".join("*" if i > 0 and parts[i - 1] in _COLLECTION_SEGMENTS and p else p for i, p in enumerate(parts))


def _refs(steps: list[dict]) -> set[str]:
    out = set()
    for s in steps or []:
        for loc in [s.get("locator") or {}] + list(s.get("fallback_locators") or []):
            if loc.get("element_ref"):
                out.add(loc["element_ref"])
    return out


def coverage_gaps(app_map: dict, tests: list[Any], skipped_ids: set[str] | None = None, limit: int = 30) -> list[str]:
    """tests: executed test cases (objects or dicts with id, steps, source, target_url, category)."""
    route_template = page_template

    def g(t, k, default=None):
        return t.get(k, default) if isinstance(t, dict) else getattr(t, k, default)

    skipped_ids = skipped_ids or set()
    ran = [t for t in tests if g(t, "id") not in skipped_ids]
    only_skipped = [t for t in tests if g(t, "id") in skipped_ids]

    def touched(ts):
        pages = {r for t in ts for r in (g(t, "source") or {}).get("page_refs", [])}
        paths = {_path(g(t, "target_url") or "") for t in ts}
        paths |= {_path(str(s.get("value") or "")) for t in ts for s in (g(t, "steps") or []) if s.get("action") == "goto"}
        elements = {r for t in ts for r in (g(t, "source") or {}).get("element_refs", [])} | \
            {r for t in ts for r in _refs(g(t, "steps") or [])}
        return pages, paths, elements

    pages_ran, paths_ran, el_ran = touched(ran)
    _, _, el_skipped = touched(only_skipped)
    all_pages = app_map.get("pages", [])
    tested_templates = {route_template(p["route"]) for p in all_pages
                        if p["page_key"] in pages_ran or _path(p["route"]) in paths_ran}

    gaps: list[str] = []
    untested: dict[str, list[dict]] = {}
    for p in all_pages:
        if p["page_key"] in pages_ran or _path(p["route"]) in paths_ran or route_template(p["route"]) in tested_templates:
            continue
        untested.setdefault(route_template(p["route"]), []).append(p)
    for tpl, ps in untested.items():
        if len(ps) == 1:
            gaps.append(f"Page {ps[0]['route']} ({', '.join(ps[0].get('page_kinds', []))}) has no executed test")
        else:  # pages built from one template (e.g. product pages) are one gap
            gaps.append(f"{len(ps)} {', '.join(ps[0].get('page_kinds', [])) or 'similar'} pages like {ps[0]['route']} "
                        "(same page template) have no executed test")

    # Forms: global forms once (by global_key), page forms individually.
    globals_: dict[str, dict] = {}
    page_forms: dict[tuple[str, str, str], list[tuple[dict, dict]]] = {}
    for p in all_pages:
        for f in p.get("forms", []):
            if not f.get("fields"):
                continue
            fields = set(f["fields"])
            if f.get("global_key"):
                gf = globals_.setdefault(f["global_key"], {"purpose": f.get("purpose", "form"), "pages": 0,
                                                           "covered": False, "skipped": False})
                gf["pages"] += 1
                gf["covered"] |= bool(fields & el_ran)
                gf["skipped"] |= bool(fields & el_skipped)
                continue
            if fields & el_ran or route_template(p["route"]) in tested_templates and _template_form_covered(
                    f, p, all_pages, el_ran, route_template):
                continue
            why = " (its tests were not run by safe mode)" if fields & el_skipped else ""
            page_forms.setdefault((route_template(p["route"]), f.get("purpose", "form"), why), []).append((f, p))
    for (tpl, purpose, why), items in page_forms.items():
        routes = list(dict.fromkeys(p["route"] for _, p in items))
        if len(items) == 1:
            gaps.append(f"Form {items[0][0]['form_key']} ({purpose}) on {routes[0]} has no executed test{why}")
        else:  # the same form on pages built from one template is one gap
            gaps.append(f"{len(items)} {purpose} forms on {len(routes)} page(s) like {routes[0]} have no executed test "
                        f"of their fields{why}")
    for gkey, gf in globals_.items():
        if not gf["covered"]:
            why = " (its tests were not run by safe mode)" if gf["skipped"] else ""
            gaps.append(f"The {gf['purpose']} form shown on {gf['pages']} page(s) has no executed test{why}")
    cats = {g(t, "category") for t in ran}
    cats_skipped = {g(t, "category") for t in only_skipped}
    for c in GAP_CATEGORIES:
        if c not in cats:
            gaps.append(f"No executed tests in category '{c}'" +
                        (" (its tests were not run by safe mode)" if c in cats_skipped else ""))
    return gaps[:limit]


def _template_form_covered(form: dict, page: dict, pages: list[dict], el_ran: set[str], route_template) -> bool:
    """A form on a templated page (e.g. a product's add-to-cart form) is covered if the same form position on a
    tested page of the same template was exercised."""
    tpl = route_template(page["route"])
    idx = next((i for i, f in enumerate(page.get("forms", [])) if f["form_key"] == form["form_key"]), -1)
    for other in pages:
        if other is page or route_template(other["route"]) != tpl:
            continue
        forms = other.get("forms", [])
        if 0 <= idx < len(forms) and set(forms[idx].get("fields") or []) & el_ran:
            return True
    return False
