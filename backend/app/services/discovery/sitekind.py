"""What kind of site this is, from what discovery observed (Part 4), so tests fit the site.

Signals are structural and language-independent: schema.org types (JSON-LD / microdata), og:type, <article> and
<time> elements, code blocks, price markup and quantity inputs, password fields, pages behind a login, page kinds.
The result names one primary kind and the features present; test generation only proposes cart, checkout or
product tests where a store was observed.
"""
from __future__ import annotations

import re

from collections import Counter

KINDS = ("store", "content", "docs", "webapp", "marketing")
_STORE_TYPES = {"product", "offer", "aggregateoffer", "productgroup", "store", "onlinestore"}
_CONTENT_TYPES = {"article", "blogposting", "newsarticle", "blog", "report", "recipe", "podcastepisode"}
_DOCS_TYPES = {"techarticle", "apireference", "howto", "softwaresourcecode"}


# An amount of money in the page text ("Rs. 500", "$13.41", "12,99 €"), whatever its markup.
_MONEY = re.compile(r"(\$|€|£|¥|₹|\b(rs|usd|eur|gbp|inr|pkr|aed|sar)\.?)\s?\d|\d[\d.,]*\s?(€|£|\b(eur|usd|kr|zł|lei)\b)", re.I)
# A visible "add to cart" control next to a price: a shop, whatever its markup (Pilot 3: Toolshop had no product schema).
_BUY = re.compile(r"add(ed)? to (cart|basket|bag|trolley)|in den warenkorb|ajouter au panier|añadir al carrito|"
                  r"aggiungi al carrello|in winkelwagen|do koszyka|sepete ekle|أضف إلى السلة|加入购物车|カートに入れる", re.I)

def site_profile(pages: list[dict]) -> dict:
    n = max(1, len(pages))
    score = Counter()
    features: set[str] = set()
    langs: Counter = Counter()
    dirs: Counter = Counter()
    for p in pages:
        sig = p.get("signals") or {}
        types = {t.lower() for t in sig.get("jsonld_types", [])}
        og = (sig.get("og_type") or "").lower()
        kinds = set(p.get("page_kinds", []))
        buys = any(_BUY.search(f"{e.get('accessible_name') or ''} {e.get('text') or ''}") for e in p.get("elements", [])
                   if e.get("element_type") in ("button", "link") and e.get("visible", True))
        priced = sig.get("prices") or _MONEY.search(p.get("visible_text") or "")
        if types & _STORE_TYPES or og.startswith("product") or (priced and (sig.get("qty_inputs") or buys)):
            score["store"] += 3
            features.add("products")
        if {"catalog", "cart", "checkout"} & kinds:
            score["store"] += 1
        if "cart" in kinds or "checkout" in kinds:
            features.add("cart")
        if types & _CONTENT_TYPES or og == "article" or sig.get("times", 0) >= 1 and sig.get("articles", 0) >= 1:
            score["content"] += 2
            features.add("articles")
        if sig.get("rss"):
            score["content"] += 1
            features.add("feed")
        if types & _DOCS_TYPES or sig.get("code_blocks", 0) >= 2:
            score["docs"] += 2
            features.add("code samples")
        if p.get("requires_auth") or "dashboard" in kinds:
            score["webapp"] += 2
            features.add("signed-in area")
        if sig.get("password_fields") or "login" in kinds:
            features.add("login")
        if any(f.get("purpose") == "contact" for f in p.get("forms", [])):
            features.add("contact form")
        if sig.get("lang"):
            langs[sig["lang"].split("-")[0].lower()] += 1
        if sig.get("dir"):
            dirs[sig["dir"]] += 1
    # Per-page averages so a big site is judged by its mix, not its size.
    norm = {k: score[k] / n for k in KINDS}
    kind = max(norm, key=norm.get) if any(norm.values()) else "marketing"
    if norm.get(kind, 0) < 0.15:
        kind = "marketing"  # a few pages, no products, articles, docs or app: a brochure / marketing site
    return {"kind": kind, "scores": {k: round(v, 2) for k, v in norm.items()}, "features": sorted(features),
            "has_store": "products" in features or "cart" in features or kind == "store",
            "language": langs.most_common(1)[0][0] if langs else "", "direction": dirs.most_common(1)[0][0] if dirs else "ltr"}


def assumes_store(spec: dict) -> bool:
    """A test written around a shop (AI-generated titles and step descriptions are English)."""
    text = (spec.get("title", "") + " " + " ".join(str(s.get("description") or "") for s in spec.get("steps", []))).lower()
    return any(w in text for w in ("cart", "basket", "checkout", "add to bag", "add to cart", "shopping"))
