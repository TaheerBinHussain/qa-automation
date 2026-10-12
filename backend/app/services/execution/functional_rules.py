"""Rule-based functional checks: behaviour that must hold on any site, judged without AI (client delivery, part 3).

Each check is one self-contained step: it performs its own action (choose a sort order, narrow the price range, add an
item, type into each field, search) and judges what the page then shows. A check that cannot judge (too few items, the
data it needed to send was stopped by safe mode, an unrecognised sort option) reports nothing checked; it never guesses.

Returns the audits' (ok, message, details) shape, with details["type"] "rule" (repeatable on its own, so the independent
confirmation repeats it on a plain load) or "rule_flow" (depends on the steps before it; confirmed by repeating the test).
"""
from __future__ import annotations

import re
import time
from typing import Any
from urllib.parse import urljoin, urlparse

from app.services.execution.browser import wait_for_stable

Result = tuple[bool, str, dict[str, Any]]

# Product cards: the largest element around each price that contains no other price; its name is its first heading,
# name-like element or link. In page order. Works for grids, lists and cart rows.
ITEMS_JS = r"""
(rootSel) => {
  const root = (rootSel && document.querySelector(rootSel)) || document.body;
  const money = /(?:[$€£¥₹]|Rs\.?\s?|USD\s?|EUR\s?|GBP\s?)\d[\d.,\s]*\d|\d[\d.,\s]*\d\s?(?:[$€£¥₹]|USD|EUR|GBP|zł|kr|Kč)|(?:[$€£¥₹])\d/;
  const shown = (e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== 'hidden'; };
  // The price the customer pays: a crossed-out "regular"/compare-at price and a "Save $5" amount are not it (Zahrun,
  // a Shopify shop: sorted by sale price, every card also shows a higher crossed-out price, and the sale price is
  // bare text beside it).
  const crossed = (x) => /^(S|DEL|STRIKE)$/.test(x.tagName) || /line-through/.test(getComputedStyle(x).textDecorationLine || '');
  const struck = (e) => { for (let n = e; n && n !== root.parentElement; n = n.parentElement) if (crossed(n)) return true; return false; };
  const saving = (x) => /^\s*(you\s+)?sav(e|ed|ing|ings)\b|\boff\s*$/i.test((x.textContent || '').trim());
  // An element's text without what is crossed out or a saving inside it.
  const payText = (e) => { let out = ''; const w = document.createTreeWalker(e, NodeFilter.SHOW_TEXT);
    for (let n = w.nextNode(); n; n = w.nextNode()) { let skip = false;
      for (let x = n.parentElement; x && x !== e; x = x.parentElement) if (crossed(x) || saving(x)) { skip = true; break; }
      if (!skip) out += ' ' + n.textContent; }
    return out.replace(/\s+/g, ' ').trim(); };
  const pays = new Map();
  for (const e of root.querySelectorAll('*')) {
    const t = e.textContent || '';
    if (t.length > 400 || !money.test(t) || !shown(e) || struck(e) || saving(e)) continue;
    const pt = payText(e);
    if (money.test(pt) && pt.length <= 60) pays.set(e, pt);
  }
  const leaves = Array.from(pays.keys()).filter((e) => !Array.from(e.querySelectorAll('*')).some((c) => pays.has(c)));
  const priceIn = (c) => leaves.filter((l) => c.contains(l)).length;
  const cards = [];
  for (const leaf of leaves) {
    let card = null, c = leaf.parentElement;
    while (c && c !== root.parentElement && c !== document.body && priceIn(c) === 1) { card = c; c = c.parentElement; }
    if (!card || cards.some((x) => x.el === card)) continue;
    // A heading or a name-like element before a plain link (an image link has no text: proof, saucedemo).
    let name = '';
    for (const sel of ['h1,h2,h3,h4,h5,h6', '[class*="name" i],[data-test*="name" i]', '[class*="title" i]', 'a']) {
      const hit = Array.from(card.querySelectorAll(sel)).map((e) => (e.innerText || '').trim().replace(/\s+/g, ' ')).find((t) => t && !money.test(t));
      if (hit) { name = hit; break; }
    }
    if (!name || money.test(name) || name.length > 120) continue;
    const img = card.querySelector('img');
    const qty = card.querySelector('input[type=number], input[name*="qty" i], input[name*="quantity" i], [class*="quantity" i]');
    cards.push({el: card, name, price: pays.get(leaf), img: img ? (img.currentSrc || img.src || '') : '',
                qty: qty ? (qty.value || qty.textContent || '').trim() : ''});
  }
  return cards.map(({name, price, img, qty}) => ({name, price, img, qty}));
}
"""

CART_COUNT_JS = r"""
() => {
  const re = /cart|basket|bag|trolley|warenkorb|panier|carrito|carrello|winkelwagen|koszyk/i;
  const shown = (e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  for (const e of document.querySelectorAll('a, button, [class*="cart" i], [id*="cart" i], [data-test*="cart" i], [aria-label*="cart" i]')) {
    if (!shown(e)) continue;
    const hint = [e.className && String(e.className), e.id, e.getAttribute('aria-label'), e.getAttribute('href'), e.getAttribute('data-test'), e.innerText].join(' ');
    if (!re.test(hint)) continue;
    const m = (e.innerText || '').match(/\d+/);
    if (m) return +m[0];
  }
  return null;
}
"""

_ERROR_TEXT = re.compile(r"\b(error|failed|failure|could not|couldn't|not added|went wrong|try again|fehler|erreur|"
                         r"no se pudo)\b", re.I)
_NO_RESULTS = re.compile(r"no (results|products|items|matches|records)|nothing (was )?found|0 (results|products|items)|"
                         r"not found|keine (ergebnisse|treffer|produkte)|aucun r[ée]sultat|sin resultados|nessun risultato",
                         re.I)
_HOME_NAMES = re.compile(r"^(home|home ?page|start|start ?page|startseite|accueil|inicio|início|главная|首页)$", re.I)


def parse_price(text: str) -> float | None:
    m = re.search(r"\d[\d.,\s]*", text or "")
    if not m:
        return None
    s = m.group(0).strip().replace(" ", "")
    if "," in s and "." in s:
        s = s.replace(",", "") if s.rfind(".") > s.rfind(",") else s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".") if re.search(r",\d{2}$", s) else s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return None


def sort_intent(label: str) -> tuple[str, bool] | None:
    """(key, descending) a sort option promises, from its label, or None when it is not recognisable."""
    t = (label or "").lower()
    if re.search(r"\bz\s*(to|-|–|→)\s*a\b|name.*(desc|descending)|alphabetical.*reverse", t):
        return "name", True
    if re.search(r"\ba\s*(to|-|–|→)\s*z\b|name.*(asc|ascending)|alphabetical", t):
        return "name", False
    if re.search(r"high(est)?\s*(to|-|–|→|first)\s*low|price.*(desc|descending)|most expensive|price: high", t):
        return "price", True
    if re.search(r"low(est)?\s*(to|-|–|→|first)\s*high|price.*(asc|ascending)|cheapest|lowest price|price: low", t):
        return "price", False
    return None


def _details(items: list[dict], message: str = "", kind: str = "rule", **extra) -> dict:
    failed = sum(1 for i in items if i["status"] == "failed")
    return {"type": kind, "checks": {"total": len(items), "passed": len(items) - failed, "failed": failed, "items": items},
            **extra}


def _not_judged(reason: str, kind: str = "rule") -> Result:
    return True, f"Not judged: {reason}", _details([], kind=kind, not_judged=reason)


async def _settle(page, timeout_ms: int = 5000) -> None:
    try:
        await page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)
    except Exception:
        pass
    await wait_for_stable(page, 400, timeout_ms)


def _watch_writes(page) -> tuple[list[str], list[tuple[str, int]], Any]:
    """Data-sending requests during an action: (stopped by safe mode, answered (method url, status))."""
    blocked: list[str] = []
    answered: list[tuple[str, int]] = []

    def on_failed(req):
        if req.method not in ("GET", "HEAD", "OPTIONS") and "blockedbyclient" in str(req.failure or "").lower():
            blocked.append(f"{req.method} {req.url.split('?')[0][:120]}")

    def on_response(resp):
        if resp.request.method not in ("GET", "HEAD", "OPTIONS"):
            answered.append((f"{resp.request.method} {resp.url.split('?')[0][:120]}", resp.status))

    page.on("requestfailed", on_failed)
    page.on("response", on_response)

    def stop():
        page.remove_listener("requestfailed", on_failed)
        page.remove_listener("response", on_response)
    return blocked, answered, stop


async def _items(page, root: str = "") -> list[dict]:
    try:
        return await page.evaluate(ITEMS_JS, root)
    except Exception:
        return []


async def _lines(page) -> set[str]:
    try:
        text = await page.locator("body").inner_text(timeout=3000)
    except Exception:
        return set()
    return {ln.strip() for ln in text.splitlines() if ln.strip() and len(ln.strip()) <= 200}


# --------------------------------------------------------------------------------------------------------- sorting
async def check_sort(page, el, option: str) -> Result:
    intent = sort_intent(option)
    if intent is None:
        return _not_judged(f"the sort option '{option}' does not say which order it promises")
    key, desc = intent
    before = await _items(page)
    if len(before) < 3:
        return _not_judged("fewer than 3 items with a name and a price are listed")
    try:
        if await el.evaluate("e => e.tagName") == "SELECT":
            await el.select_option(label=option)
        else:
            await el.click()
            await page.get_by_text(option, exact=True).first.click(timeout=5000)
    except Exception as exc:
        return False, f"The sort option '{option}' could not be chosen: {str(exc).splitlines()[0][:120]}", _details(
            [{"name": f"Choose '{option}'", "status": "failed", "detail": "could not be chosen"}])
    after: list[dict] = before
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:  # wait for the list to be re-ordered (some sites animate or fetch)
        await _settle(page, 2000)
        after = await _items(page)
        if [i["name"] for i in after] != [i["name"] for i in before] or len(after) != len(before):
            break
    vals = [(i["name"], parse_price(i["price"]) if key == "price" else i["name"].casefold()) for i in after]
    vals = [(n, v) for n, v in vals if v is not None]
    bad = next(((a, b) for a, b in zip(vals, vals[1:]) if (a[1] < b[1] if desc else a[1] > b[1])), None)
    order = "highest price first" if key == "price" and desc else "lowest price first" if key == "price" else \
        "Z to A" if desc else "A to Z"
    if bad is None:
        return True, f"After choosing '{option}' the {len(vals)} items are in order ({order})", _details(
            [{"name": f"'{option}' sorts the list {order}", "status": "passed", "detail": f"{len(vals)} items"}])
    unchanged = [i["name"] for i in after] == [i["name"] for i in before]
    show = (lambda x: f"'{x[0]}'" + (f" ({x[1]:.2f})" if key == "price" else ""))
    msg = (f"Choosing '{option}' did not change the order of the list" if unchanged else
           f"After choosing '{option}' the list is not in order ({order}): {show(bad[0])} comes before {show(bad[1])}")
    return False, msg, _details([{"name": f"'{option}' sorts the list {order}", "status": "failed", "detail": msg}],
                                order=[n for n, _ in vals][:12])


# ---------------------------------------------------------------------------------------------------- price filter
async def check_price_filter(page, el) -> Result:
    before = await _items(page)
    prices = [p for p in (parse_price(i["price"]) for i in before) if p is not None]
    if len(prices) < 3 or max(prices) == min(prices):
        return _not_judged("fewer than 3 items with different prices are listed")
    role = (await el.get_attribute("role")) or ""
    typ = (await el.get_attribute("type")) or ""
    try:
        if role == "slider" or typ == "range":
            await el.focus()
            limit = sorted(prices)[len(prices) // 2]
            for _ in range(200):
                now = float((await el.get_attribute("aria-valuenow")) or await el.input_value() or 0)
                if now < limit:
                    break
                await el.press("ArrowLeft")
            chosen = float((await el.get_attribute("aria-valuenow")) or await el.input_value() or 0)
        else:
            chosen = float(int(sorted(prices)[len(prices) // 2]))
            await el.fill(str(int(chosen)))
            await el.press("Enter")
    except Exception as exc:
        return _not_judged(f"the price range could not be set ({str(exc).splitlines()[0][:80]})")
    after: list[dict] = before
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        await _settle(page, 2000)
        after = await _items(page)
        if [i["name"] for i in after] != [i["name"] for i in before]:
            break
    over = [(i["name"], parse_price(i["price"])) for i in after if (parse_price(i["price"]) or 0) > chosen + 0.01]
    name = f"Prices up to {chosen:g} show only items costing at most {chosen:g}"
    if not over:
        return True, f"With the price range set to at most {chosen:g}, every listed item is within it", _details(
            [{"name": name, "status": "passed", "detail": f"{len(after)} items"}])
    msg = (f"The price range was set to at most {chosen:g}, but items costing more are still listed: '{over[0][0]}' "
           f"({over[0][1]:.2f})" + (f" and {len(over) - 1} more" if len(over) > 1 else ""))
    return False, msg, _details([{"name": name, "status": "failed", "detail": msg}])


# ------------------------------------------------------------------------------------------------------ add to cart
async def check_add_to_cart(page, el) -> Result:
    label = ((await el.inner_text()) or (await el.get_attribute("value")) or "Add to cart").strip()[:40]
    count_before = await page.evaluate(CART_COUNT_JS)
    lines_before = await _lines(page)
    url_before = page.url
    blocked, answered, stop = _watch_writes(page)
    try:
        await el.click(timeout=8000)
        await _settle(page)
        await page.wait_for_timeout(500)
    finally:
        stop()
    if blocked and not answered:
        return _not_judged("adding to the cart sends data, which safe mode stopped in the browser")
    count_after = await page.evaluate(CART_COUNT_JS)
    lines_after = await _lines(page)
    try:
        label_after = ((await el.inner_text(timeout=1500)) or "").strip()[:40]
    except Exception:
        label_after = ""  # the button went away (replaced by a quantity control or "Remove"): a change
    new_lines = [ln for ln in lines_after - lines_before if len(ln) <= 160]
    accepted = any(200 <= st < 300 for _, st in answered) or (count_after or 0) > (count_before or 0)
    errors = [ln for ln in new_lines if _ERROR_TEXT.search(ln)]
    name = f"'{label}' adds the item and says so"
    if accepted and errors:
        msg = f"'{label}' added the item (the site accepted it), but the page showed an error: '{errors[0][:100]}'"
        return False, msg, _details([{"name": name, "status": "failed", "detail": msg}])
    # A new address counts too: a cart page, or the page moving to its "added" note (release fixture: apishop).
    changed = count_after != count_before or label_after != label or bool(new_lines) or bool(answered) \
        or page.url != url_before
    if not changed:
        msg = (f"'{label}' did nothing: the cart count{f' ({count_before})' if count_before is not None else ''}, the "
               "button and the page stayed the same")
        return False, msg, _details([{"name": name, "status": "failed", "detail": msg}])
    # A pass needs evidence that an item was added, not just that something happened (proof run 4: 28 "passes" were
    # a menu link that opened another page). The cart count rose, the button became its opposite, the site accepted
    # the request, or the page says so; otherwise the check does not judge.
    said = next((ln for ln in new_lines if re.search(r"cart|basket|bag|added|warenkorb|panier|carrito", ln, re.I)), "")
    if (count_after or 0) > (count_before or 0):
        what = f"cart count {count_before or 0}→{count_after}"
    elif label_after != label and label_after:
        what = f"button now '{label_after}'"
    elif any(200 <= st < 300 for _, st in answered):
        what = f"the site accepted {answered[0][0]}"
    elif said:
        what = f"the page now says '{said[:60]}'"
    else:
        return _not_judged("the click changed the page, but nothing shows that an item was added (no cart count, button "
                           "change, accepted request or cart message)")
    return True, f"'{label}' worked: {what}", _details([{"name": name, "status": "passed", "detail": what}])


CART_AREA_JS = r"""
() => { const re = /cart|basket|bag|trolley|warenkorb|panier|carrito|carrello|winkelwagen|koszyk/i;
  const shown = (e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  // The smallest such area: it is marked so the cart's lines are read from it alone.
  const hits = Array.from(document.querySelectorAll('section, div, aside, table, form, main, ul')).filter((e) => shown(e) &&
    re.test([e.id, e.className && String(e.className), e.getAttribute('aria-label'), e.getAttribute('data-test'),
             (e.querySelector('h1,h2,h3,h4') || {}).innerText].join(' ')));
  const area = hits.find((e) => !hits.some((o) => o !== e && e.contains(o)));
  if (area) area.setAttribute('data-qa-cart', '1');
  return !!area; }
"""


async def check_cart_totals(page) -> Result:
    # Only a page with an area that is the cart: a product list with prices is not a cart (proof run 4).
    if not await page.evaluate(CART_AREA_JS):
        return _not_judged("no area of the page is marked as the cart", kind="rule_flow")
    items = await _items(page, "[data-qa-cart]")
    if not items:
        return _not_judged("the cart lists no items with prices", kind="rule_flow")
    text = await page.locator("body").inner_text(timeout=3000)
    m = re.search(r"(sub-?total|item total|items total|zwischensumme|sous-total|subtotal)[^\d$€£]{0,20}([$€£]?\s?\d[\d.,]*)",
                  text, re.I)
    checks = []
    total = 0.0
    for i in items:
        p = parse_price(i["price"])
        q = parse_price(i["qty"]) if i.get("qty") else 1.0
        total += (p or 0) * (q or 1)
    if m:
        shown = parse_price(m.group(2)) or 0
        ok = abs(shown - total) < 0.011
        checks.append({"name": "Line prices add up to the subtotal", "status": "passed" if ok else "failed",
                       "detail": f"items {total:.2f}, subtotal shown {shown:.2f}"})
    badge = await page.evaluate(CART_COUNT_JS)
    if badge is not None:
        qty = sum(int(parse_price(i["qty"]) or 1) if i.get("qty") else 1 for i in items)
        checks.append({"name": "The cart count matches the items in the cart", "status": "passed" if badge == qty else "failed",
                       "detail": f"count shows {badge}, cart lists {qty}"})
    if not checks:
        return _not_judged("the cart shows neither a subtotal nor a count to compare", kind="rule_flow")
    bad = [c for c in checks if c["status"] == "failed"]
    if bad:
        return False, f"Cart totals do not add up: {bad[0]['name'].lower()} ({bad[0]['detail']})", _details(checks, kind="rule_flow")
    return True, "Cart totals add up", _details(checks, kind="rule_flow")


# --------------------------------------------------------------------------------------------------- field integrity
async def check_field_integrity(page, scope_el=None) -> Result:
    root = scope_el or page.locator("body")
    fields = root.locator("input:not([type]), input[type=text], input[type=email], input[type=tel], input[type=search], "
                          "input[type=url], input[type=number], textarea").locator("visible=true")
    n = min(await fields.count(), 8)
    usable = []
    for i in range(n):
        f = fields.nth(i)
        if await f.is_editable():
            usable.append(f)
    if not usable:
        return _not_judged("no editable text field")
    typed = []
    for k, f in enumerate(usable, start=1):
        t = (await f.get_attribute("type")) or "text"
        token = {"email": f"qa{k}@example.com", "number": str(70 + k), "tel": f"55501{k}"}.get(t, f"Qa{k}x")
        await f.fill("")
        await f.press_sequentially(token, delay=15)  # typed like a person, so keystroke handlers run
        typed.append((f, token))
    await page.wait_for_timeout(300)
    checks = []
    for f, token in typed:
        name = (await f.get_attribute("aria-label")) or (await f.get_attribute("placeholder")) or \
            (await f.get_attribute("name")) or (await f.get_attribute("id")) or "field"
        value = (await f.input_value()).strip()
        ok = value == token or re.sub(r"\D", "", value) == re.sub(r"\D", "", token) != "" and not token.startswith("Qa")
        checks.append({"name": f"'{name}' keeps what was typed", "status": "passed" if ok else "failed",
                       "detail": f"typed '{token}', field shows '{value[:40]}'"})
    bad = [c for c in checks if c["status"] == "failed"]
    if bad:
        return False, f"Typing into the form went into the wrong place: {bad[0]['name'].split(' keeps')[0]} " \
                      f"({bad[0]['detail']})" + (f"; {len(bad) - 1} more field(s)" if len(bad) > 1 else ""), _details(checks)
    return True, f"All {len(checks)} field(s) keep what was typed", _details(checks)


# ------------------------------------------------------------------------------------------------------------ search
async def check_search(page, el, term: str) -> Result:
    if not term:
        return _not_judged("no search term from the site")
    blocked, answered, stop = _watch_writes(page)
    try:
        await el.fill(term)
        await el.press("Enter")
        await _settle(page, 8000)
        await page.wait_for_timeout(500)
    finally:
        stop()
    if blocked and not answered:
        return _not_judged("the search sends data, which safe mode stopped in the browser")
    # The page's own content only: a menu, header or footer that happens to contain the word is not a search result.
    texts = await page.evaluate("""() => ({body: document.body.innerText || '',
        chrome: Array.from(document.querySelectorAll('header, nav, footer, aside, form, [role=navigation], [role=banner], [role=contentinfo], [role=search]'))
          .map((e) => e.innerText || '').join('\\n')})""")
    chrome = {ln.strip() for ln in texts["chrome"].splitlines() if ln.strip()}
    lines = [ln.strip() for ln in texts["body"].splitlines() if ln.strip() and ln.strip() not in chrome]
    hits = [ln for ln in lines if term.lower() in ln.lower()
            and not re.search(r"search|result|you searched|suche|recherche", ln, re.I)]
    name = f"Searching for '{term}' (an item name shown on the site) finds it"
    if hits:
        return True, f"Searching for '{term}' lists matching items", _details(
            [{"name": name, "status": "passed", "detail": hits[0][:80]}])
    none = next((ln for ln in lines if _NO_RESULTS.search(ln)), "")
    msg = (f"Searching for '{term}', an item name shown on the site, found nothing ('{none[:80]}')" if none else
           f"Searching for '{term}' showed neither results containing it nor a 'no results' message")
    return False, msg, _details([{"name": name, "status": "failed", "detail": msg}])


# ---------------------------------------------------------------------------------------------- links, images, stuck
async def check_home_links(page, start_url: str) -> Result:
    links = await page.evaluate("""() => Array.from(document.querySelectorAll('a[href]')).filter((a) => a.offsetParent !== null)
        .map((a) => ({name: (a.innerText || a.getAttribute('aria-label') || a.title || '').trim(), href: a.href}))""")
    start = urlparse(start_url)
    home = (start.path.rstrip("/") or "/")
    checks = []
    for ln in links:
        if not _HOME_NAMES.match(ln["name"] or ""):
            continue
        u = urlparse(urljoin(page.url, ln["href"]))
        path = (u.path.rstrip("/") or "/") + (f"#{u.fragment}" if u.fragment.startswith("/") and u.fragment != "/" else "")
        ok = u.netloc == start.netloc and path in (home, "/", "/index.html", "/index.php", home + "/index.html")
        checks.append({"name": f"'{ln['name']}' leads to the start page", "status": "passed" if ok else "failed",
                       "detail": f"leads to {path}"})
    if not checks:
        return _not_judged("no link named Home or Start")
    bad = [c for c in checks if c["status"] == "failed"]
    if bad:
        return False, f"The {bad[0]['name'].split(' leads')[0]} link does not lead to the start page: it {bad[0]['detail']}", \
            _details(checks)
    return True, "Home links lead to the start page", _details(checks)


async def check_listing_images(page) -> Result:
    items = [i for i in await _items(page) if i.get("img")]
    names = {i["name"] for i in items}
    if len(names) < 3:
        return _not_judged("fewer than 3 different items with pictures are listed")
    srcs = {i["img"] for i in items}
    name = "Different items show their own pictures"
    if len(srcs) == 1:
        msg = f"All {len(items)} items show the same picture ({next(iter(srcs)).split('/')[-1][:60]})"
        return False, msg, _details([{"name": name, "status": "failed", "detail": msg}])
    return True, f"{len(srcs)} different pictures for {len(names)} items", _details(
        [{"name": name, "status": "passed", "detail": f"{len(srcs)} pictures"}])


async def check_not_stuck(page) -> Result:
    busy = "[aria-busy=true], .spinner, .loading, .loader, [role=progressbar], .skeleton, .spinner-border"
    deadline = time.monotonic() + 10
    still = 0
    while time.monotonic() < deadline:
        still = await page.locator(busy).locator("visible=true").count()
        if not still:
            break
        await page.wait_for_timeout(500)
    exits = await page.locator("a[href], button, [role=button], [role=link], input[type=submit], input[type=button], "
                               "input[type=image], select").locator("visible=true").count()
    checks = [{"name": "No loading indicator is still showing after 10 s", "status": "failed" if still else "passed",
               "detail": f"{still} still showing" if still else "settled"},
              {"name": "The page offers a way to go on", "status": "passed" if exits else "failed",
               "detail": f"{exits} link(s) or button(s)"}]
    bad = [c for c in checks if c["status"] == "failed"]
    if bad:
        msg = ("The page still shows a loading indicator 10 s after opening" if still else
               "The page offers no link or button to go anywhere else (a dead end)")
        return False, msg, _details(checks)
    return True, "The page settles and offers a way on", _details(checks)


async def check_form_response(page, el) -> Result:
    url_before, lines_before = page.url, await _lines(page)
    blocked, answered, stop = _watch_writes(page)
    try:
        await el.click(timeout=8000)
        await _settle(page, 8000)
        await page.wait_for_timeout(800)
    finally:
        stop()
    if blocked and not answered:
        return _not_judged("the form sends data, which safe mode stopped in the browser", kind="rule_flow")
    invalid = await page.locator(":invalid").count()
    new = (await _lines(page)) - lines_before
    name = "Sending the form gets a visible response"
    if page.url != url_before or new or invalid:
        what = "a new page" if page.url != url_before else (f"'{next(iter(new))[:60]}'" if new else "field messages")
        return True, f"The form answered: {what}", _details([{"name": name, "status": "passed", "detail": what}],
                                                            kind="rule_flow")
    msg = "Sending the form gave no visible response: no new page, message or field error"
    return False, msg, _details([{"name": name, "status": "failed", "detail": msg}], kind="rule_flow")
