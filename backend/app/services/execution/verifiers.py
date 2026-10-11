"""Independent verification of every finding, by a DIFFERENT method from the check that reported it.

A finding is "confirmed" only when a verifier here reproduces it its own way in a fresh browser session:

  check that reported it                      how the verifier looks instead
  ------------------------------------------  -------------------------------------------------------------------
  axe-core accessibility rule                 own contrast maths; the browser's accessibility tree for names; attributes
  page metadata read by script                each tag read directly through the browser's locators
  security headers seen by the browser        a plain HTTP request for the page
  link answered by an HTTP request            the link opened in a browser and compared as rendered
  in-page link (reading the href)             the address opened with the fragment: does anything become the target?
  tel:/mailto: by pattern                     parsed as an address (RFC 6068: a mail link may have no recipient)
  image (in-page load state)                  the file fetched directly
  measured content width                      a real sideways scroll
  focus styles (computed outline/shadow)      screenshots of the control with and without focus
  dead end (counting links)                   pressing Tab: does the keyboard reach any control?
  sorting / price filter (card reader)        the pictures' alt texts and the price tokens in the page text, in order
  add to cart (visible change)                what kind of control it is, and DOM mutations, storage and requests
  cart totals (whole page)                    is this a cart at all; the cart area's own numbers
  field integrity (typing)                    each field set and read back one at a time
  Home link (reading the href)                clicking it and reading where the browser ends up
  item pictures (src compare)                 the image files' bytes
  functional assertion (Playwright expect)    the asserted thing read through the DOM directly; were the test's own
                                              inputs empty?

Each finding gets one of: AGREED (reproduced), DISAGREED (not reproduced: the original check was wrong), NOT_POSSIBLE
(could not be re-checked), NO_VERIFIER (no second method exists for this kind of finding). Only AGREED is ever reported
as a confirmed defect; everything else is a "possible issue, not verified" (client delivery, final goal part A).
"""
from __future__ import annotations

import hashlib
import re
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

from app.services.execution.browser import wait_for_stable

AGREED, DISAGREED, NOT_POSSIBLE, NO_VERIFIER = "agreed", "disagreed", "not_possible", "no_verifier"
Finding = dict[str, str]  # {"id", "result", "method"}

_MONEY = re.compile(r"(?:[$€£¥₹]|Rs\.?\s?|USD\s?|EUR\s?|GBP\s?)\s?(\d[\d.,]*\d|\d)|(\d[\d.,]*\d|\d)\s?(?:[$€£¥₹]|USD|EUR|GBP|zł|kr|Kč)")
_CART = re.compile(r"cart|basket|bag|trolley|warenkorb|panier|carrito|carrello|winkelwagen|koszyk", re.I)
_ERRORISH = re.compile(r"\b(error|failed|failure|could not|couldn't|not added|went wrong|try again|fehler|erreur)\b", re.I)


def finding(fid: str, result: str, method: str) -> Finding:
    return {"id": fid[:300], "result": result, "method": method[:300]}


def overall(findings: list[Finding]) -> dict[str, Any]:
    """The verification record stored with the result: confirmed when at least one finding was reproduced."""
    if not findings:
        return {"independent": NO_VERIFIER, "method": "no second method exists for this kind of finding", "findings": []}
    order = [AGREED, DISAGREED, NOT_POSSIBLE, NO_VERIFIER]
    best = min(findings, key=lambda f: order.index(f["result"]))
    return {"independent": best["result"], "method": best["method"], "findings": findings}


def _price(text: str) -> float | None:
    s = re.sub(r"[^\d.,]", "", text or "")
    if not s:
        return None
    if "," in s and "." in s:
        s = s.replace(",", "") if s.rfind(".") > s.rfind(",") else s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".") if re.search(r",\d{2}$", s) else s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return None


# ------------------------------------------------------------------------------------------------------ accessibility
_CONTRAST_JS = r"""
(sel) => { let el; try { el = document.querySelector(sel); } catch (e) { return null; } if (!el) return null;
  const parse = (c) => { const m = c.match(/[\d.]+/g); if (!m) return [0, 0, 0, 1]; const v = m.map(Number); return [v[0], v[1], v[2], v.length > 3 ? v[3] : 1]; };
  const lum = (c) => { const v = c.slice(0, 3).map((x) => { x /= 255; return x <= 0.03928 ? x / 12.92 : Math.pow((x + 0.055) / 1.055, 2.4); }); return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]; };
  let bg = [255, 255, 255, 1], image = false;
  for (let e = el; e; e = e.parentElement) { const s = getComputedStyle(e);
    if (s.backgroundImage && s.backgroundImage !== 'none') { image = true; break; }
    const c = parse(s.backgroundColor); if (c[3] >= 0.99) { bg = c; break; } if (c[3] > 0.01) { image = true; break; } }
  const s = getComputedStyle(el), fg = parse(s.color);
  if (image || fg[3] < 0.99 || parseFloat(s.opacity) < 0.99) return {unsure: true};
  const a = lum(fg), b = lum(bg), ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
  const px = parseFloat(s.fontSize), big = px >= 24 || (px >= 18.66 && (+s.fontWeight >= 700 || s.fontWeight === 'bold'));
  return {ratio, need: big ? 3 : 4.5}; }
"""


async def _ax_name(page, sel: str) -> str | None:
    """The element's accessible name from the browser's own accessibility tree (not axe's computation)."""
    try:
        handle = await page.query_selector(sel)
    except Exception:
        return None
    if handle is None:
        return None
    try:
        snap = await page.accessibility.snapshot(root=handle, interesting_only=False)
    except Exception:
        return None
    return ((snap or {}).get("name") or "").strip()


async def verify_accessibility(page, details: dict, threshold_idx: int = 2) -> list[Finding]:
    order = ["minor", "moderate", "serious", "critical"]
    out: list[Finding] = []
    for v in details.get("violations") or []:
        if order.index(v.get("impact") or "minor") < threshold_idx:
            continue
        rule, samples = v.get("id", ""), [s.get("target", "") for s in (v.get("samples") or []) if s.get("target")]
        fid = rule
        if rule == "color-contrast":
            res = [await page.evaluate(_CONTRAST_JS, t) for t in samples[:3]]
            res = [r for r in res if r]
            if any(not r.get("unsure") and r["ratio"] < r["need"] - 0.05 for r in res):
                r = next(r for r in res if not r.get("unsure") and r["ratio"] < r["need"] - 0.05)
                out.append(finding(fid, AGREED, f"own contrast calculation on the element: {r['ratio']:.2f}:1, {r['need']}:1 needed"))
            elif res and all(not r.get("unsure") for r in res):
                out.append(finding(fid, DISAGREED, "own contrast calculation on the sampled elements meets the requirement"))
            else:
                out.append(finding(fid, NOT_POSSIBLE, "the colours could not be measured a second way (image or "
                                                      "translucent background)"))
        elif rule in ("label", "select-name", "button-name", "link-name", "input-button-name", "aria-input-field-name",
                      "aria-command-name", "input-image-alt", "area-alt"):
            names = [await _ax_name(page, t) for t in samples[:3]]
            names = [n for n in names if n is not None]
            if not names:
                out.append(finding(fid, NOT_POSSIBLE, "the element could not be found again"))
            elif any(n == "" for n in names):
                out.append(finding(fid, AGREED, "the browser's accessibility tree gives the element no name"))
            else:
                out.append(finding(fid, DISAGREED, f"the browser's accessibility tree names the element ('{names[0][:40]}')"))
        elif rule in ("image-alt", "role-img-alt"):
            missing = await page.evaluate("""(sels) => sels.map((s) => { let e; try { e = document.querySelector(s); } catch (x) { return null; }
                if (!e) return null; return !(e.hasAttribute('alt') || e.getAttribute('aria-label') || e.getAttribute('aria-labelledby')
                  || e.getAttribute('title') || /presentation|none/.test(e.getAttribute('role') || '')); })""", samples[:3])
            missing = [m for m in missing if m is not None]
            out.append(finding(fid, AGREED if any(missing) else DISAGREED if missing else NOT_POSSIBLE,
                               "read the image's attributes directly: " + ("no alt, label or title" if any(missing) else
                                                                           "it has a text alternative" if missing else "not found")))
        elif rule in ("html-has-lang", "html-lang-valid"):
            lang = (await page.locator("html").get_attribute("lang") or "").strip()
            bad = not lang if rule == "html-has-lang" else not re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*", lang or "x1")
            out.append(finding(fid, AGREED if bad else DISAGREED, f"read <html lang> directly: '{lang}'"))
        elif rule == "meta-viewport":
            content = (await page.locator("meta[name=viewport]").first.get_attribute("content") or "") if \
                await page.locator("meta[name=viewport]").count() else ""
            m = re.search(r"maximum-scale\s*=\s*([\d.]+)", content)
            blocked = bool(re.search(r"user-scalable\s*=\s*(no|0)", content)) or (bool(m) and float(m.group(1)) < 2)
            out.append(finding(fid, AGREED if blocked else DISAGREED, f"read the viewport tag directly: '{content[:80]}'"))
        elif rule in ("list", "listitem"):
            bad = await page.evaluate("""(sels) => sels.map((s) => { let e; try { e = document.querySelector(s); } catch (x) { return null; }
                if (!e) return null; if (/^(UL|OL)$/.test(e.tagName)) return Array.from(e.children).some((c) => !/^(LI|SCRIPT|TEMPLATE)$/.test(c.tagName));
                return e.tagName === 'LI' && !(e.parentElement && /^(UL|OL|MENU)$/.test(e.parentElement.tagName)); })""", samples[:3])
            bad = [b for b in bad if b is not None]
            out.append(finding(fid, AGREED if any(bad) else DISAGREED if bad else NOT_POSSIBLE,
                               "read the list's children directly"))
        elif rule == "frame-title":
            n = await page.locator("iframe:not([title]), iframe[title='']").count()
            out.append(finding(fid, AGREED if n else DISAGREED, f"read the frames' title attributes directly: {n} without one"))
        elif rule == "scrollable-region-focusable":
            bad = await page.evaluate("""(sels) => sels.map((s) => { let e; try { e = document.querySelector(s); } catch (x) { return null; }
                if (!e) return null; const scrolls = e.scrollWidth > e.clientWidth + 1 || e.scrollHeight > e.clientHeight + 1;
                return scrolls && e.tabIndex < 0 && !e.querySelector('a[href],button,input,select,textarea,[tabindex]:not([tabindex="-1"])'); })""",
                                      samples[:3])
            bad = [b for b in bad if b is not None]
            out.append(finding(fid, AGREED if any(bad) else DISAGREED if bad else NOT_POSSIBLE,
                               "read the region directly: it scrolls and nothing in it can take keyboard focus" if any(bad)
                               else "read the region directly"))
        else:
            out.append(finding(fid, NO_VERIFIER, f"no second method for the accessibility rule '{rule}'"))
    return out


# ------------------------------------------------------------------------------------------------- metadata, headers
async def verify_seo(page, details: dict) -> list[Finding]:
    out = []
    for issue in details.get("required_issues") or []:
        low = issue.lower()
        if "meta description" in low:
            loc = page.locator("meta[name=description]")
            v = (await loc.first.get_attribute("content") or "").strip() if await loc.count() else ""
            out.append(finding(issue, DISAGREED if v else AGREED, "read the description tag directly"))
        elif "<h1>" in low:
            n = await page.locator("h1").count()
            out.append(finding(issue, DISAGREED if n else AGREED, f"counted <h1> elements directly: {n}"))
        elif "viewport" in low:
            n = await page.locator("meta[name=viewport]").count()
            out.append(finding(issue, DISAGREED if n else AGREED, "looked for the viewport tag directly"))
        elif "lang attribute" in low:
            v = (await page.locator("html").get_attribute("lang") or "").strip()
            out.append(finding(issue, DISAGREED if v else AGREED, f"read <html lang> directly: '{v}'"))
        elif "<title>" in low:
            v = (await page.title()).strip()
            out.append(finding(issue, DISAGREED if v else AGREED, "read the page title directly"))
        else:
            out.append(finding(issue, NO_VERIFIER, "no second method for this metadata check"))
    return out


async def verify_security(page, context, details: dict, url: str) -> list[Finding]:
    out = []
    try:
        r = await context.request.get(url.split("#")[0], timeout=20000, max_redirects=5)
        h = {k.lower(): v for k, v in (r.headers or {}).items()}
    except Exception:
        h = None
    for issue in details.get("required_issues") or []:
        low = issue.lower()
        if h is None:
            out.append(finding(issue, NOT_POSSIBLE, "the page could not be requested again"))
        elif "nosniff" in low:
            ok = "nosniff" in h.get("x-content-type-options", "").lower()
            out.append(finding(issue, DISAGREED if ok else AGREED, "a plain HTTP request for the page: "
                               + ("the header is sent" if ok else "no X-Content-Type-Options header")))
        elif "clickjacking" in low:
            ok = bool(h.get("x-frame-options")) or "frame-ancestors" in h.get("content-security-policy", "").lower()
            out.append(finding(issue, DISAGREED if ok else AGREED, "a plain HTTP request for the page: "
                               + ("frame protection is sent" if ok else "no X-Frame-Options or frame-ancestors")))
        elif "not served over https" in low:
            out.append(finding(issue, AGREED if not url.startswith("https://") else DISAGREED, "read the page address"))
        elif "submit over plain http" in low:
            n = await page.locator("form[action^='http://']").count()
            out.append(finding(issue, AGREED if n else DISAGREED, f"read the forms' action addresses directly: {n} use http"))
        else:
            out.append(finding(issue, NO_VERIFIER, "no second method for this security check"))
    return out


# -------------------------------------------------------------------------------------------------------------- links
async def _rendered(page, url: str) -> tuple[int | None, str]:
    """(HTTP status, rendered title + main heading) of an address opened in the browser."""
    try:
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=20000)
        await wait_for_stable(page, 400, 5000)
        sig = await page.evaluate("() => (document.title + ' | ' + ((document.querySelector('h1') || {}).innerText || '')).trim().toLowerCase()")
        return (resp.status if resp else None), sig
    except Exception:
        return None, ""


def mail_link_valid(href: str) -> bool:
    """RFC 6068: mailto:[addresses][?headers]. No recipient is valid when headers (subject, body, cc…) are given."""
    if not href.lower().startswith("mailto:"):
        return False
    rest = href[7:]
    to, _, query = rest.partition("?")
    addrs = [a for a in unquote(to).split(",") if a.strip()]
    if not addrs:
        return bool(re.search(r"(^|&)(subject|body|cc|bcc|to)=", query, re.I))
    return all(re.fullmatch(r"[^@\s<>]+@[^@\s<>]+\.[A-Za-z]{2,}", a.strip()) for a in addrs)


async def verify_links(page, context, details: dict, page_url: str, scope) -> list[Finding]:
    out: list[Finding] = []
    not_found_sig: str | None = None
    for item in (details.get("broken") or [])[:8]:
        href = urljoin(page_url, item.get("href") or "")
        if not scope.is_url_allowed(href):
            out.append(finding(item.get("href", ""), NOT_POSSIBLE, "the link leaves the tested site"))
            continue
        status, sig = await _rendered(page, href)
        if "not-found page" in str(item.get("status", "")):
            if not_found_sig is None:
                p = urlparse(page_url)
                _, not_found_sig = await _rendered(page, f"{p.scheme}://{p.netloc}/qa-verify-{hashlib.sha1(href.encode()).hexdigest()[:8]}")
            same = bool(sig) and sig == not_found_sig
            out.append(finding(item["href"], AGREED if same else DISAGREED,
                               "opened in a browser: it renders " + ("the same page as a made-up address" if same else
                                                                     "a different page from a made-up address")))
        elif status is None:
            out.append(finding(item.get("href", ""), NOT_POSSIBLE, "the link could not be opened in a browser"))
        else:
            out.append(finding(item["href"], AGREED if status >= 400 and status not in (401, 403, 405, 407) else DISAGREED,
                               f"opened in a browser: HTTP {status}"))
    for item in (details.get("malformed") or [])[:8]:
        href = item.get("href", "")
        if href.lower().startswith("mailto:"):
            ok = mail_link_valid(href)
            out.append(finding(href, DISAGREED if ok else AGREED, "parsed as a mail address link (RFC 6068): "
                               + ("valid" if ok else "not a valid address")))
        elif href.lower().startswith("tel:"):
            digits = re.sub(r"\D", "", unquote(href[4:]))
            ok = 3 <= len(digits) <= 15 and not re.search(r"[A-Za-z]", unquote(href[4:]).split(";")[0])
            out.append(finding(href, DISAGREED if ok else AGREED, f"counted the phone number's digits: {len(digits)}"))
        else:
            out.append(finding(href, NO_VERIFIER, "no second method for this link"))
    for item in (details.get("missing_anchors") or [])[:8]:
        raw = item.get("href", "")
        frag = raw.split("#", 1)[1] if "#" in raw else ""
        if not frag or re.search(r"[?=&/]", frag):
            out.append(finding(raw, DISAGREED, "the part after # is a script's command, not the name of a section"))
            continue
        try:
            await page.goto(page_url.split("#")[0] + "#" + frag, wait_until="domcontentloaded", timeout=20000)
            await wait_for_stable(page, 300, 3000)
            found = await page.evaluate("""(f) => !!(document.querySelector(':target') || document.getElementById(f) ||
                document.getElementById(decodeURIComponent(f)) || document.getElementsByName(f).length)""", frag)
            opened = False
            if not found:
                from app.services.execution.audits import link_opens_in_place

                await page.goto(page_url.split("#")[0], wait_until="domcontentloaded", timeout=20000)
                await wait_for_stable(page, 300, 3000)
                link = page.locator(f'a[href="{raw}"], a[href$="#{frag}"]').locator("visible=true").first
                opened = bool(await link.count()) and await link_opens_in_place(page, link)
        except Exception:
            out.append(finding(raw, NOT_POSSIBLE, "the page could not be opened with the fragment"))
            continue
        if opened:
            out.append(finding(raw, DISAGREED, "clicked the link on a fresh page: it opens content in place"))
            continue
        out.append(finding(raw, DISAGREED if found else AGREED, "opened the page with the fragment: "
                           + ("an element becomes its target" if found else
                              "nothing on the page is its target, and clicking the link shows nothing new")))
    return out


# ------------------------------------------------------------------------------------------------ layout and keyboard
async def verify_layout(page) -> list[Finding]:
    vp = page.viewport_size or {"width": 800, "height": 600}
    await page.mouse.move(vp["width"] / 2, vp["height"] / 2)
    read = "() => Math.max(Math.abs(window.scrollX), Math.abs((document.scrollingElement || document.documentElement).scrollLeft))"
    moved = 0
    for dx, key in ((400, "ArrowRight"), (-400, "ArrowLeft")):  # right-to-left pages scroll the other way
        await page.mouse.wheel(dx, 0)
        await page.wait_for_timeout(700)
        moved = await page.evaluate(read)
        if not moved:
            await page.keyboard.press(key)
            await page.keyboard.press(key)
            await page.wait_for_timeout(400)
            moved = await page.evaluate(read)
        if moved:
            break
    return [finding("*", AGREED if moved else DISAGREED, f"a real sideways scroll moved the page {int(moved)}px" if moved else
                    "a real sideways scroll did not move the page")]


async def verify_keyboard(page, details: dict) -> list[Finding]:
    if not details.get("without_visible_focus"):
        return [finding("*", NO_VERIFIER, "no second method for this keyboard check")]
    await page.evaluate("() => { document.activeElement && document.activeElement.blur && document.activeElement.blur(); window.scrollTo(0, 0); }")
    same = changed = 0
    for _ in range(8):
        await page.keyboard.press("Tab")
        box = await page.evaluate("""() => { const e = document.activeElement; if (!e || e === document.body) return null;
            const r = e.getBoundingClientRect(); return {x: Math.max(0, r.x - 6), y: Math.max(0, r.y - 6), width: r.width + 12, height: r.height + 12}; }""")
        if not box or box["width"] < 14 or box["height"] < 14:
            continue
        try:
            focused = await page.screenshot(clip=box, animations="disabled", caret="hide")
            await page.evaluate("() => document.activeElement.blur()")
            plain = await page.screenshot(clip=box, animations="disabled", caret="hide")
        except Exception:
            continue
        if focused == plain:
            same += 1
        else:
            changed += 1
        # put the focus back where Tab left it, so the next Tab moves on
        await page.keyboard.press("Shift+Tab")
        await page.keyboard.press("Tab")
        if same + changed >= 4:
            break
    if same + changed == 0:
        return [finding("*", NOT_POSSIBLE, "no control could be photographed with and without focus")]
    return [finding("*", AGREED if same > changed else DISAGREED,
                    f"screenshots with and without keyboard focus: {same} of {same + changed} controls look identical")]


# -------------------------------------------------------------------------------------------- rule-based functional
async def _alt_names(page) -> list[str]:
    """Item names from the pictures' alt texts, in page order (not from the item cards the check read)."""
    return await page.evaluate("""() => Array.from(document.querySelectorAll('img[alt]')).filter((i) => i.offsetParent && i.alt.trim().length > 2
        && i.getBoundingClientRect().width >= 40).map((i) => i.alt.trim())""")


async def _price_tokens(page) -> list[float]:
    """Every price the customer pays in the page's main text, in reading order: header, footer and forms are left out,
    and so are crossed-out (compare-at) prices and "Save $5" amounts, read from the text nodes themselves."""
    lines = await page.evaluate("""() => {
        const skip = (e) => !!e.closest('header, nav, footer, aside, [role=navigation], [role=banner], s, del, strike');
        const out = []; const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
        for (let n = w.nextNode(); n; n = w.nextNode()) {
          const t = (n.textContent || '').trim(); const e = n.parentElement;
          if (!t || !e || skip(e)) continue;
          const r = e.getBoundingClientRect(); const cs = getComputedStyle(e);
          if (!(r.width > 0 && r.height > 0) || cs.visibility === 'hidden') continue;
          let struck = false;
          for (let x = e; x && x !== document.body; x = x.parentElement)
            if (/line-through/.test(getComputedStyle(x).textDecorationLine || '')) { struck = true; break; }
          if (!struck) out.push(t);
        }
        return out; }""")
    out = []
    for line in lines:
        if re.match(r"\s*(you\s+)?sav(e|ed|ing|ings)\b", line, re.I) or re.search(r"\boff\s*$", line, re.I):
            continue
        for m in _MONEY.finditer(line):
            p = _price(m.group(1) or m.group(2))
            if p is not None:
                out.append(p)
    return out


async def verify_sort(page, el, option: str) -> list[Finding]:
    from app.services.execution.functional_rules import sort_intent

    intent = sort_intent(option)
    if intent is None or el is None:
        return [finding("*", NOT_POSSIBLE, "the sort option could not be applied again")]
    key, desc = intent
    try:
        await el.select_option(label=option)
    except Exception:
        return [finding("*", NOT_POSSIBLE, "the sort option could not be chosen again")]
    await wait_for_stable(page, 500, 6000)
    await page.wait_for_timeout(1500)
    vals: list[Any] = await _price_tokens(page) if key == "price" else [n.casefold() for n in await _alt_names(page)]
    if len(vals) < 3 or len(set(vals)) < 2:
        return [finding("*", NOT_POSSIBLE, "too few " + ("prices in the page text" if key == "price" else
                                                         "pictures with a name") + " to read the order a second way")]
    bad = any((a < b if desc else a > b) for a, b in zip(vals, vals[1:]))
    how = "the prices in the page text" if key == "price" else "the pictures' alt texts"
    return [finding("*", AGREED if bad else DISAGREED, f"read {how} in order: " + ("not in the chosen order" if bad
                                                                                  else "in the chosen order"))]


async def verify_price_filter(page, el) -> list[Finding]:
    if el is None:
        return [finding("*", NOT_POSSIBLE, "the price control could not be found again")]
    before = await _price_tokens(page)
    if len(before) < 3:
        return [finding("*", NOT_POSSIBLE, "too few prices in the page text")]
    try:
        await el.focus()
        limit = sorted(before)[len(before) // 2]
        for _ in range(200):
            now = float((await el.get_attribute("aria-valuenow")) or await el.input_value() or 0)
            if now < limit:
                break
            await el.press("ArrowLeft")
        chosen = float((await el.get_attribute("aria-valuenow")) or await el.input_value() or 0)
    except Exception:
        return [finding("*", NOT_POSSIBLE, "the price range could not be set again")]
    await wait_for_stable(page, 500, 6000)
    await page.wait_for_timeout(1500)
    over = [p for p in await _price_tokens(page) if p > chosen + 0.01]
    return [finding("*", AGREED if over else DISAGREED,
                    f"read the prices in the page text after setting the highest price to {chosen:g}: "
                    + (f"{len(over)} above it, e.g. {over[0]:.2f}" if over else "none above it"))]


_WATCH_JS = """() => { window.__qaMut = 0; new MutationObserver((m) => { window.__qaMut += m.length; })
    .observe(document.documentElement, {childList: true, subtree: true, attributes: true, characterData: true});
    return JSON.stringify([Object.assign({}, localStorage), Object.assign({}, sessionStorage), document.cookie]); }"""


async def verify_add_to_cart(page, el, message: str) -> list[Finding]:
    if el is None:
        return [finding("*", NOT_POSSIBLE, "the control could not be found again")]
    info = await el.evaluate("""(e) => ({tag: e.tagName, href: e.getAttribute('href') || '', role: e.getAttribute('role') || '',
        text: (e.innerText || e.value || '').trim()})""")
    href = info["href"].strip()
    if info["tag"] == "A" and href and not href.startswith(("#", "javascript:")) and info["role"] != "button":
        dest = urljoin(page.url, href).split("#")[0]
        if dest != page.url.split("#")[0]:
            return [finding("*", DISAGREED, f"the control is a link to another page ({urlparse(dest).path}), not an "
                                            "add-to-cart button")]
    requests: list[str] = []

    def on_request(req):
        if req.resource_type in ("xhr", "fetch"):
            requests.append(f"{req.method} {urlparse(req.url).path}")

    page.on("request", on_request)
    try:
        state_before = await page.evaluate(_WATCH_JS)
        url_before = page.url
        await el.click(timeout=8000)
        await wait_for_stable(page, 400, 5000)
        await page.wait_for_timeout(600)
        mutations = await page.evaluate("() => window.__qaMut || 0") if page.url == url_before else 1
        state_after = await page.evaluate("() => JSON.stringify([Object.assign({}, localStorage), Object.assign({}, sessionStorage), document.cookie])")
        alerts = await page.evaluate("""() => Array.from(document.querySelectorAll('[role=alert], [role=status], .toast, .alert, [aria-live]'))
            .filter((e) => e.offsetParent).map((e) => (e.innerText || '').trim()).filter(Boolean)""")
    except Exception:
        return [finding("*", NOT_POSSIBLE, "the control could not be used again")]
    finally:
        page.remove_listener("request", on_request)
    did = bool(mutations) or state_after != state_before or bool(requests) or page.url != url_before
    if "did nothing" in message:
        return [finding("*", DISAGREED if did else AGREED,
                        "watched the page while clicking: " + (f"{mutations} change(s) to the page, "
                                                               f"{'storage changed, ' if state_after != state_before else ''}"
                                                               f"{len(requests)} request(s)" if did else
                                                               "no change to the page, its storage or the network"))]
    errors = [a for a in alerts if _ERRORISH.search(a)]
    stored = state_after != state_before or any(r.split(" ")[0] != "GET" for r in requests)
    return [finding("*", AGREED if errors and stored else DISAGREED if not errors else NOT_POSSIBLE,
                    "read the page's message areas and what the click stored: "
                    + (f"error '{errors[0][:60]}' although the cart changed" if errors and stored else
                       "no error message" if not errors else "an error, and nothing was stored"))]


async def verify_cart_totals(page) -> list[Finding]:
    head = await page.evaluate("() => location.pathname + ' ' + document.title + ' ' + Array.from(document.querySelectorAll('h1,h2')).map((h) => h.innerText).join(' ')")
    if not _CART.search(head):
        return [finding("*", DISAGREED, "the page is not a cart: its address, title and headings do not say so")]
    return [finding("*", NO_VERIFIER, "no second method for adding up a cart")]


async def verify_field_integrity(page, scope_el) -> list[Finding]:
    root = scope_el or page.locator("body")
    fields = root.locator("input:not([type]), input[type=text], input[type=email], input[type=tel], textarea").locator("visible=true")
    n = min(await fields.count(), 6)
    if n < 1:
        return [finding("*", NOT_POSSIBLE, "the fields could not be found again")]
    wrong = []
    for i in range(n):
        f = fields.nth(i)
        if not await f.is_editable():
            continue
        token = f"Vf{i + 1}z" if (await f.get_attribute("type")) != "email" else f"vf{i + 1}@example.com"
        others_before = [await fields.nth(j).input_value() for j in range(n)]
        await f.click()
        await page.keyboard.type(token, delay=20)
        await page.wait_for_timeout(200)
        now = [await fields.nth(j).input_value() for j in range(n)]
        if token not in now[i] or any(now[j] != others_before[j] for j in range(n) if j != i):
            wrong.append(i + 1)
        await f.fill("")
    return [finding("*", AGREED if wrong else DISAGREED,
                    "typed into one field at a time with the keyboard and read all fields back: "
                    + (f"field {wrong[0]} lost its text or changed another field" if wrong else "each kept its own text"))]


async def verify_home_links(page, start_url: str) -> list[Finding]:
    link = page.get_by_role("link", name=re.compile(r"^(home|home ?page|start|startseite|accueil|inicio)$", re.I)).locator("visible=true")
    if not await link.count():
        return [finding("*", NOT_POSSIBLE, "the Home link could not be found again")]
    try:
        await link.first.click(timeout=8000)
        await wait_for_stable(page, 400, 5000)
    except Exception:
        return [finding("*", NOT_POSSIBLE, "the Home link could not be clicked")]
    here, start = urlparse(page.url), urlparse(start_url)
    path = (here.path.rstrip("/") or "/") + (f"#{here.fragment}" if here.fragment.startswith("/") and here.fragment != "/" else "")
    home = start.path.rstrip("/") or "/"
    ok = here.netloc == start.netloc and path in (home, "/", "/index.html", "/index.php", home + "/index.html")
    return [finding("*", DISAGREED if ok else AGREED, f"clicked the Home link: the browser ended at {path}")]


async def verify_listing_images(page, context) -> list[Finding]:
    srcs = await page.evaluate("""() => Array.from(document.querySelectorAll('img')).filter((i) => i.offsetParent &&
        i.getBoundingClientRect().width >= 60).map((i) => i.currentSrc || i.src).filter((s) => s.startsWith('http'))""")
    hashes = set()
    for src in srcs[:8]:
        try:
            r = await context.request.get(src, timeout=15000)
            hashes.add(hashlib.sha1(await r.body()).hexdigest())
        except Exception:
            continue
    if len(srcs) < 3 or not hashes:
        return [finding("*", NOT_POSSIBLE, "the pictures could not be fetched again")]
    return [finding("*", AGREED if len(hashes) == 1 else DISAGREED,
                    f"fetched {min(len(srcs), 8)} of the pictures: {len(hashes)} different file(s)")]


async def verify_not_stuck(page, message: str) -> list[Finding]:
    if "dead end" not in message and "no link or button" not in message:
        return [finding("*", NO_VERIFIER, "no second method for a loading indicator that stays")]
    await page.evaluate("() => { document.activeElement && document.activeElement.blur && document.activeElement.blur(); }")
    for _ in range(6):
        await page.keyboard.press("Tab")
        reached = await page.evaluate("""() => { const e = document.activeElement; if (!e || e === document.body) return '';
            return /^(A|BUTTON|INPUT|SELECT|TEXTAREA)$/.test(e.tagName) || e.getAttribute('role') ? e.tagName.toLowerCase() : ''; }""")
        if reached:
            return [finding("*", DISAGREED, f"pressing Tab reaches a control ({reached}): the page is not a dead end")]
    return [finding("*", AGREED, "pressing Tab reaches no control")]


async def verify_search(page, el, term: str) -> list[Finding]:
    if el is None or not term:
        return [finding("*", NOT_POSSIBLE, "the search could not be repeated")]
    try:
        await el.fill(term)
        button = page.locator("form:has(input) button[type=submit], form:has(input) input[type=submit], [role=search] button").locator("visible=true")
        if await button.count():
            await button.first.click(timeout=5000)  # the button, where the check pressed Enter
        else:
            await el.press("Enter")
        await wait_for_stable(page, 500, 8000)
        await page.wait_for_timeout(600)
        hits = await page.evaluate("""(t) => Array.from(document.querySelectorAll('main *, [role=main] *, body *')).filter((e) => e.children.length === 0
            && e.offsetParent && !e.closest('header, nav, footer, form, [role=search]') && (e.textContent || '').toLowerCase().includes(t.toLowerCase())).length""",
                                   term)
    except Exception:
        return [finding("*", NOT_POSSIBLE, "the search could not be repeated")]
    return [finding("*", DISAGREED if hits else AGREED,
                    f"searched with the button and looked for '{term}' in the page's elements: {hits} found")]


# ------------------------------------------------------------------------------------------------ functional asserts
def empty_inputs(steps: list[dict], resolved: list[str | None]) -> str:
    """A test whose own input was empty proves nothing (RUN-52: a login test typed an unset credential)."""
    for st, value in zip(steps, resolved):
        raw = str(st.get("value") or "")
        if st.get("action") in ("fill", "type") and "{{" in raw and not (value or "").strip():
            return f"the test's own input for '{raw}' was empty"
    return ""


async def verify_assertion(page, step: dict, el, base_url: str) -> Finding:
    """The asserted thing, read through the DOM directly (not through the test runner's own matcher)."""
    a, value = step.get("action"), str(step.get("value") or "")
    try:
        if a == "assert_text" and el is None:
            text = await page.evaluate("() => document.body ? document.body.textContent : ''")
            ok = re.sub(r"\s+", " ", value).strip().lower() in re.sub(r"\s+", " ", text).lower()
            return finding("*", DISAGREED if ok else AGREED, "read the page's text content directly: "
                           + ("the text is there" if ok else "the text is not there"))
        if a == "assert_not_text":
            shown = await page.evaluate("""(t) => Array.from(document.querySelectorAll('body *')).some((e) => e.children.length === 0 && e.offsetParent
                && (e.textContent || '').toLowerCase().includes(t.toLowerCase()))""", value)
            return finding("*", AGREED if shown else DISAGREED, "looked for a visible element with the text: "
                           + ("found" if shown else "none"))
        if a == "assert_url":
            from app.services.execution.actions import url_regex

            here = await page.evaluate("() => location.href")
            ok = bool(url_regex(value).search(here))
            return finding("*", DISAGREED if ok else AGREED, f"read the address from the page itself: {urlparse(here).path or '/'}"
                           + (f"#{urlparse(here).fragment}" if urlparse(here).fragment else ""))
        if a == "assert_title":
            title = await page.evaluate("() => document.title")
            ok = value.lower() in (title or "").lower()
            return finding("*", DISAGREED if ok else AGREED, f"read the document title directly: '{(title or '')[:60]}'")
        if el is None:
            return finding("*", NO_VERIFIER, f"no second method for {a} without an element")
        if a in ("assert_visible", "assert_hidden"):
            vis = await el.evaluate("""(e) => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
                return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' && +s.opacity > 0; }""")
            bad = (not vis) if a == "assert_visible" else vis
            return finding("*", AGREED if bad else DISAGREED, "read the element's box and styles directly: "
                           + ("shown" if vis else "not shown"))
        if a == "assert_text":
            text = await el.evaluate("(e) => (e.textContent || '') + ' ' + (e.getAttribute('aria-label') || '') + ' ' + (e.title || '') + ' ' + (e.value || '')")
            ok = value.lower() in re.sub(r"\s+", " ", text).lower()
            return finding("*", DISAGREED if ok else AGREED, "read the element's text content directly")
        if a == "assert_value":
            v = await el.evaluate("(e) => e.value")
            return finding("*", DISAGREED if str(v) == value else AGREED, f"read the field's value property directly: '{str(v)[:40]}'")
        if a in ("assert_checked", "assert_unchecked"):
            c = bool(await el.evaluate("(e) => !!e.checked || e.getAttribute('aria-checked') === 'true'"))
            bad = (not c) if a == "assert_checked" else c
            return finding("*", AGREED if bad else DISAGREED, f"read the control's checked state directly: {c}")
        if a == "assert_validation_message":
            msg = await el.evaluate("""(e) => (e.validationMessage || '') + ' ' + (e.getAttribute('aria-invalid') === 'true' ? 'invalid' : '') + ' ' +
                Array.from((e.closest('form, div, section') || document.body).querySelectorAll('[role=alert], .error, .invalid-feedback, [class*=error i]'))
                    .filter((x) => x.offsetParent).map((x) => x.innerText).join(' ')""")
            ok = bool(msg.strip()) and (not value or value.lower() in msg.lower())
            return finding("*", DISAGREED if ok else AGREED, "read the field's validation state and nearby messages directly: "
                           + ("a message is shown" if ok else "no message"))
    except Exception as exc:
        return finding("*", NOT_POSSIBLE, f"the element could not be read ({str(exc).splitlines()[0][:80]})")
    return finding("*", NO_VERIFIER, f"no second method for {a}")
