"""Record login: the user signs in once in a live browser shown in the dashboard; the platform keeps the signed-in session
and the steps that produced it. No AI anywhere in this path.

* Recording: a real browser runs in the API process. Its screen is sent to the dashboard as images and the user's clicks
  and typing are sent back (`Recording`). Every field filled, option chosen and control clicked is captured with several
  ways to find it again.
* Health check (`session_ok`): the saved session opens the signed-in page it ended on; the session works when the
  browser stays there and is not shown a login form (and, if the page had a sign-out control, it still has one).
* Renewal (`replay_login`): when the session has expired, the recorded steps are replayed exactly (same fields, same
  values, same buttons). If that fails too, the user is asked to record again; nothing is guessed.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from app.services.execution.browser import full_storage_state, launch_browser, new_isolated_context, wait_for_stable
from app.services.scope import Scope

logger = logging.getLogger(__name__)

VIEWPORT = (1280, 800)
IDLE_SECONDS = 600  # an abandoned recording is closed after 10 minutes
MAX_RECORDINGS = 3

# Sign-out controls in common languages: a signed-in page usually has one, a signed-out page never does.
_LOGOUT = re.compile(r"\b(log\s?out|sign\s?out|logoff|log off|abmelden|ausloggen|d[ée]connexion|se d[ée]connecter|"
                     r"cerrar sesi[oó]n|salir|esci|uitloggen|wyloguj|sair|ログアウト|退出|登出)\b", re.I)

# Captures what the user does, in the page itself. Fields are reported when they change (their final value), controls
# when clicked, Enter in a field as a key press. Each element gets several selectors, most stable first.
RECORD_JS = r"""
(() => {
  if (window.__qaRecorder) return; window.__qaRecorder = true;
  const css = (s) => (window.CSS && CSS.escape) ? CSS.escape(s) : s.replace(/[^\w-]/g, '\\$&');
  const selectors = (el) => {
    const out = [];
    for (const a of ['data-testid', 'data-test', 'data-test-id', 'data-qa', 'data-cy']) {
      const v = el.getAttribute && el.getAttribute(a); if (v) out.push(`[${a}="${v.replace(/"/g, '\\"')}"]`);
    }
    if (el.id && !/\d{4,}/.test(el.id)) out.push('#' + css(el.id));
    const tag = el.tagName.toLowerCase();
    const name = el.getAttribute('name'); if (name) out.push(`${tag}[name="${name.replace(/"/g, '\\"')}"]`);
    const type = el.getAttribute('type'); if (tag === 'input' && type) out.push(`input[type="${type}"]`);
    const label = (el.getAttribute('aria-label') || el.getAttribute('placeholder') || '').trim();
    if (label) out.push(`${tag}[${el.getAttribute('aria-label') ? 'aria-label' : 'placeholder'}="${label.replace(/"/g, '\\"')}"]`);
    // A control's own label only: never what was typed into a field (a password would end up in a selector).
    const isButtonInput = tag === 'input' && /^(submit|button|image|reset)$/i.test(el.type);
    const text = (tag === 'input' ? (isButtonInput ? el.value : '') : (el.innerText || '')).trim().replace(/\s+/g, ' ');
    if (text && text.length <= 60 && /^(button|a|input)$/.test(tag)) out.push(`text=${text}`);
    let path = [], e = el;
    while (e && e.nodeType === 1 && e !== document.body && path.length < 6) {
      let i = 1, s = e; while ((s = s.previousElementSibling)) if (s.tagName === e.tagName) i++;
      path.unshift(`${e.tagName.toLowerCase()}:nth-of-type(${i})`); e = e.parentElement;
    }
    out.push('body > ' + path.join(' > '));
    return out;
  };
  const describe = (el) => ({
    selectors: selectors(el), tag: el.tagName.toLowerCase(), type: (el.getAttribute('type') || '').toLowerCase(),
    url: location.href,
    name: (el.getAttribute('aria-label') || el.getAttribute('name') || el.getAttribute('placeholder') ||
           (el.innerText || '').trim().slice(0, 40) || '').slice(0, 60),
  });
  const send = (step) => { try { window.__qaRecord(step); } catch (e) {} };
  // Typing is recorded as it happens (not when the field is left), so it always comes before the click that submits.
  document.addEventListener('input', (ev) => {
    const el = ev.target; if (!el || !el.tagName) return;
    const tag = el.tagName.toLowerCase();
    if ((tag === 'input' && !/^(checkbox|radio|file|range)$/i.test(el.type)) || tag === 'textarea')
      send({action: 'fill', value: el.value, ...describe(el)});
  }, true);
  document.addEventListener('change', (ev) => {
    const el = ev.target; if (!el || !el.tagName) return;
    const tag = el.tagName.toLowerCase();
    if (tag === 'select') send({action: 'select', value: el.value, ...describe(el)});
    else if (tag === 'input' && /^(checkbox|radio)$/i.test(el.type)) send({action: el.checked ? 'check' : 'uncheck', ...describe(el)});
    else if (tag === 'input' || tag === 'textarea') send({action: 'fill', value: el.value, ...describe(el)});
  }, true);
  document.addEventListener('keydown', (ev) => {
    const el = ev.target;
    if (ev.key === 'Enter' && el && /^(input)$/i.test(el.tagName)) {
      send({action: 'fill', value: el.value, ...describe(el)});
      send({action: 'press', value: 'Enter', ...describe(el)});
    }
  }, true);
  document.addEventListener('click', (ev) => {
    const el = ev.target && ev.target.closest && ev.target.closest('a,button,input[type=submit],input[type=button],input[type=image],[role=button],[role=link],[role=option],[role=menuitem],label,li,[onclick]');
    if (!el) {
      // A custom control (a styled dropdown and its options are plain <div>s): recorded as a "soft" click on what was
      // clicked, found again by its id or its own short text. A soft click that cannot be repeated is skipped.
      const t = ev.target;
      if (!t || !t.tagName || /^(HTML|BODY|INPUT|TEXTAREA|SELECT|OPTION)$/.test(t.tagName)) return;
      const d = describe(t), own = (t.innerText || '').trim().replace(/\s+/g, ' ');
      if (own && own.length <= 60 && t.children.length <= 2) d.selectors.splice(Math.max(d.selectors.length - 1, 0), 0, `text=${own}`);
      send({action: 'click', soft: true, ...d});
      return;
    }
    if (el.tagName === 'INPUT' && !/^(submit|button|image)$/i.test(el.type)) return;
    send({action: 'click', ...describe(el)});
  }, true);
})();
"""


def _secret_step(step: dict) -> bool:
    return step.get("action") == "fill" and (step.get("type") == "password" or bool(re.search(r"pass|pwd|pin|otp",
                                                                                             step.get("name", ""), re.I)))


def _final_attempt(raw: list[dict]) -> list[dict]:
    """Only the attempt that signed in: the steps on the page where something was last entered, and everything after.
    Earlier tries, detours (a registration, a forgotten-password page) and empty submits are not kept."""
    inputs = [i for i, st in enumerate(raw) if st.get("action") in ("fill", "select", "check", "uncheck")]
    if not inputs:
        return raw  # a login made of clicks only (choose a role, press a button)
    anchor = inputs[-1]
    start = anchor
    while start > 0 and raw[start - 1].get("url") == raw[anchor].get("url"):
        start -= 1
    block = raw[start:]
    # Within it, each field keeps its last value; a control clicked again later was an earlier try.
    last_input = {}
    for i, st in enumerate(block):
        if st.get("action") in ("fill", "select", "check", "uncheck"):
            key = (st.get("selectors") or [""])[0]
            prev = block[last_input[key]] if key in last_input else None
            if prev is not None and prev.get("action") == st.get("action") and prev.get("value") == st.get("value"):
                continue  # the same value reported again (on Enter, on leaving the field): it stays where it was typed
            last_input[key] = i
    pos = anchor - start
    out = []
    for i, st in enumerate(block):
        key = (st.get("selectors") or [""])[0]
        if st.get("action") in ("fill", "select", "check", "uncheck") and last_input.get(key) != i:
            continue
        if st.get("action") in ("click", "press") and i < pos and (
                any((b.get("selectors") or [""])[0] == key and b.get("action") in ("click", "press") for b in block[i + 1:])
                or st.get("tag") == "label"):
            continue
        out.append(st)
    return out


def clean_steps(raw: list[dict]) -> list[dict]:
    """The final sign-in attempt (see _final_attempt); repeated fills of one field collapse to the last value; clicks
    on a field just typed into are dropped; nothing typed appears in a selector."""
    out: list[dict] = []
    for st in _final_attempt(raw):
        key = (st.get("selectors") or [""])[0]
        if st["action"] == "fill" and out and out[-1]["action"] == "fill" and (out[-1].get("selectors") or [""])[0] == key:
            out[-1] = {**out[-1], "value": st.get("value", "")}
            continue
        if st["action"] == "click" and st.get("tag") in ("input", "textarea") and st.get("type") not in (
                "submit", "button", "image", "checkbox", "radio"):
            continue
        typed = [st.get("value", "")] if st["action"] in ("fill", "select") and len(st.get("value") or "") >= 3 else []
        sels = [x for x in (st.get("selectors") or []) if not any(v in x for v in typed)][:8]  # nothing typed in a selector
        out.append({"action": st["action"], "selectors": sels, "value": st.get("value", ""),
                    "name": st.get("name", "")[:60], "tag": st.get("tag", ""), "type": st.get("type", ""),
                    "secret": _secret_step(st), "url": st.get("url", "")} | ({"soft": True} if st.get("soft") else {}))
    return out


def public_steps(steps: list[dict]) -> list[dict]:
    """The steps without any typed value: what the dashboard and logs may show."""
    return [{k: v for k, v in st.items() if k != "value"} | ({"value": "•••"} if st.get("value") else {}) for st in steps]


def secret_values(recorded: dict | None) -> list[str]:
    return [st["value"] for st in (recorded or {}).get("steps", []) if st.get("secret") and st.get("value")]


def _location(url: str) -> str:
    p = urlparse(url or "")
    frag = p.fragment if p.fragment.startswith(("/", "!")) else ""  # single-page app routes (#/account)
    return (p.path.rstrip("/") or "/") + (f"#{frag}" if frag else "")


# ---------------------------------------------------------------------------------------------- health check & replay
async def _signed_in(page, check: dict) -> tuple[bool, str]:
    await wait_for_stable(page, 400, 5000)
    here = _location(page.url)
    if here != _location(check.get("url", "")):
        if check.get("login_url") and here == _location(check["login_url"]):
            return False, "the browser was sent back to the login page"
        return False, f"the browser was sent to {here} instead of the signed-in page"
    try:
        pw = page.locator("input[type=password]").locator("visible=true")
        if await pw.count():
            return False, "the page asks for a password"
        if check.get("logout_seen"):
            body = await page.locator("body").inner_text(timeout=3000)
            names = await page.evaluate("""() => Array.from(document.querySelectorAll('a,button,[role=button],[role=menuitem]'))
                .map(e => (e.innerText || e.getAttribute('aria-label') || e.title || '').trim()).join(' | ')""")
            if not _LOGOUT.search(body + " " + names):
                return False, "the page no longer offers to sign out"
    except Exception as exc:
        return False, f"the page could not be read ({str(exc)[:80]})"
    return True, ""


async def session_ok(browser, state: dict | None, check: dict, scope: Scope) -> tuple[bool, str]:
    """Does this saved session still open the signed-in page? (ok, reason)."""
    from app.services.execution.browser import AuthConfig

    if not state or not (state.get("cookies") or state.get("origins") or state.get("session_storage")):
        return False, "no saved session (the site keeps nothing in the browser: it is signed in again each time)"
    ctx = await new_isolated_context(browser, scope, auth=AuthConfig(auth_type="storage_state", storage_state=state),
                                     viewport=VIEWPORT)
    try:
        page = await ctx.new_page()
        await page.goto(check["url"], wait_until="domcontentloaded", timeout=30000)
        return await _signed_in(page, check)
    except Exception as exc:
        return False, f"the signed-in page did not load ({str(exc).splitlines()[0][:100]})"
    finally:
        await ctx.close()


async def _locate(page, selectors: list[str], timeout_ms: int):
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        for sel in selectors:
            try:
                loc = page.locator(sel).locator("visible=true")
                if await loc.count():
                    return loc.first
            except Exception:
                continue
        if time.monotonic() > deadline:
            return None
        await page.wait_for_timeout(250)


async def sign_in_on_page(page, recorded: dict) -> tuple[bool, str]:
    """Repeat the recorded steps in this page and wait for the signed-in page. (signed in, reason if not).
    Used on its own for sites that keep the sign-in only in the open page: each test signs in in its own page.
    A page that did not load fully the first time (a control of the login is missing) is tried once more."""
    ok, reason = False, ""
    for attempt in range(2):
        try:
            # The second try gives the page time to finish starting up before anything is typed or clicked: a click
            # that came before the page had wired its button does nothing (final round 1).
            ok, reason = await _sign_in_once(page, recorded, settle_ms=2500 if attempt else 0)
        except Exception as exc:
            ok, reason = False, f"replaying the recorded login failed: {str(exc).splitlines()[0][:120]}"
        if ok:
            break
        try:
            await page.wait_for_timeout(1000)
            await page.goto("about:blank")
        except Exception:
            pass
    return ok, reason


async def _enter(page, el, value: str, *, typed: bool) -> None:
    """Put the value in the field and make sure it stayed: a page that is still starting up (a single-page app wiring
    its fields) throws away what was entered too early, so it is entered again (final round 1: bstackdemo)."""
    for attempt in range(4):
        if typed:
            await el.fill("")
            await el.press_sequentially(value, delay=25)
            await page.wait_for_timeout(300)
        else:
            await el.fill(value)
        try:
            if not value or await el.input_value(timeout=1000) == value:
                return
        except Exception:
            return  # not a field whose value can be read back
        await page.wait_for_timeout(700)


async def _sign_in_once(page, recorded: dict, settle_ms: int = 0) -> tuple[bool, str]:
    check = recorded.get("check") or {}
    await page.goto(recorded["start_url"], wait_until="domcontentloaded", timeout=30000)
    await wait_for_stable(page, 400, 5000)
    if settle_ms:
        await page.wait_for_timeout(settle_ms)
    steps = recorded.get("steps", [])
    entered: list[tuple[list, str, bool]] = []  # plain fills so far: checked again before anything is clicked

    async def still_there() -> None:
        for sels, val, typed in entered:
            f = await _locate(page, sels, 1500)
            try:
                if f is not None and val and await f.input_value(timeout=1000) != val:
                    await _enter(page, f, val, typed=typed)  # the page wiped it while starting up
            except Exception:
                pass

    for i, st in enumerate(steps, start=1):
        if st["action"] in ("click", "press"):
            await still_there()
        el = await _locate(page, st.get("selectors") or [], 4000 if st.get("soft") else 10000)
        if el is None:
            if st.get("soft"):
                continue  # a click on a custom control that is not there this time (a menu that is already open)
            return False, f"step {i} ({st['action']} '{st.get('name') or 'element'}') could not be found on the page"
        try:
            nxt = steps[i] if i < len(steps) else {}
            if st["action"] == "fill" and nxt.get("action") == "press" and \
                    (nxt.get("selectors") or [""])[0] == (st.get("selectors") or [""])[0]:
                # Typed and confirmed with a key (a search-as-you-type list): typed key by key as the person did.
                # Filling it in one go offers a different entry first (final round 1: bstackdemo's name list).
                await _enter(page, el, st.get("value", ""), typed=True)
                entered = [e for e in entered if e[0] != st.get("selectors")] + [(st.get("selectors") or [], st.get("value", ""), True)]
            elif st["action"] == "fill":
                await _enter(page, el, st.get("value", ""), typed=False)
                entered = [e for e in entered if e[0] != st.get("selectors")] + [(st.get("selectors") or [], st.get("value", ""), False)]
            elif st["action"] == "press":
                await el.press(st.get("value") or "Enter")
                entered = [e for e in entered if e[0] != st.get("selectors")]  # a pick confirmed with a key clears its field
            elif st["action"] == "select":
                await el.select_option(value=st.get("value", ""))
            elif st["action"] in ("check", "uncheck"):
                await (el.check() if st["action"] == "check" else el.uncheck())
            elif st["action"] == "press":
                await el.press(st.get("value") or "Enter")
            else:
                await el.click(timeout=5000 if st.get("soft") else 30000)
        except Exception as exc:
            if st.get("soft"):
                continue
            return False, f"step {i} ({st['action']} '{st.get('name') or 'element'}') failed: {str(exc).splitlines()[0][:100]}"
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=15000)
        except Exception:
            pass
        await wait_for_stable(page, 300, 4000)
    deadline = time.monotonic() + 15
    reason = "the signed-in page did not appear"
    while time.monotonic() < deadline:
        if _location(page.url) == _location(check.get("url", "")):
            ok, reason = await _signed_in(page, check)
            if ok:
                return True, ""
        await page.wait_for_timeout(500)
    # Some sites land elsewhere after signing in: open the signed-in page in this same page.
    await page.goto(check["url"], wait_until="domcontentloaded", timeout=30000)
    ok, reason = await _signed_in(page, check)
    return ok, "" if ok else f"after replaying the recorded login, {reason}"


async def replay_login(browser, recorded: dict, scope: Scope) -> tuple[dict | None, str]:
    """Sign in again by repeating the recorded steps exactly. (storage state, '') or (None, reason)."""
    ctx = await new_isolated_context(browser, scope, viewport=VIEWPORT)
    try:
        page = await ctx.new_page()
        ok, reason = await sign_in_on_page(page, recorded)
        return (await full_storage_state(ctx), "") if ok else (None, reason)
    except Exception as exc:
        return None, f"replaying the recorded login failed: {str(exc).splitlines()[0][:120]}"
    finally:
        await ctx.close()


async def ensure_session(recorded: dict, state: dict | None, scope: Scope) -> tuple[dict | None, str, str]:
    """A working session for a run: the given one if it still works, else a replayed login.
    Returns (state, how, problem): how is 'saved' or 'renewed'; problem is '' when a session was found."""
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await launch_browser(pw, "chromium")
        try:
            ok, why = await session_ok(browser, state, recorded.get("check") or {}, scope)
            if ok:
                return state, "saved", ""
            new, problem = await replay_login(browser, recorded, scope)
            if new:
                # Does the new session work in another browser? Some sites keep the sign-in only in the open page
                # (lost when a page is opened directly): it cannot be carried to the pages under test (proof run 4).
                if not (await session_ok(browser, new, recorded.get("check") or {}, scope))[0]:
                    new = {**new, "_memory_only": True}
                return new, "renewed", ""
            return None, "", (f"The recorded login no longer works ({why}; {problem}). Record the login again in Setup "
                              "→ Credentials.")
        finally:
            await browser.close()


# ------------------------------------------------------------------------------------------------------- recordings
@dataclass
class Recording:
    id: str
    org_id: str
    project_id: str
    environment_id: str
    user_id: str | None
    start_url: str
    scope: Scope
    steps: list[dict] = field(default_factory=list)
    last_used: float = field(default_factory=time.monotonic)
    _pw: Any = None
    _browser: Any = None
    _ctx: Any = None
    page: Any = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def start(self) -> None:
        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()
        self._browser = await launch_browser(self._pw, "chromium")
        self._ctx = await new_isolated_context(self._browser, self.scope, viewport=VIEWPORT)
        await self._ctx.expose_binding("__qaRecord", lambda _src, step: self._record(step))
        await self._ctx.add_init_script(RECORD_JS)
        self.page = await self._ctx.new_page()
        self._ctx.on("page", self._on_popup)
        await self.page.goto(self.start_url, wait_until="domcontentloaded", timeout=30000)

    def _on_popup(self, popup) -> None:
        # A login that opens in a new window (single sign-on): follow it, the user sees and works in that window.
        self.page = popup

    def _record(self, step: Any) -> None:
        if isinstance(step, dict) and step.get("action") in ("fill", "select", "check", "uncheck", "click", "press"):
            self.steps.append(step)

    async def frame(self) -> bytes:
        self.last_used = time.monotonic()
        if self.page.is_closed():
            pages = [p for p in self._ctx.pages if not p.is_closed()]
            if pages:
                self.page = pages[-1]
        return await self.page.screenshot(type="jpeg", quality=50, timeout=10000, animations="disabled", caret="initial")

    async def act(self, ev: dict) -> dict | None:
        """One input from the dashboard: click, type, key, scroll, back, choose in a dropdown, or open an address
        within the scope. A click on a dropdown returns its options instead: the browser's own option list opens
        outside the page and never appears in the picture, so the dashboard shows the options and sends the choice."""
        self.last_used = time.monotonic()
        kind = ev.get("type")
        async with self.lock:
            p = self.page
            x, y = float(ev.get("x", 0)), float(ev.get("y", 0))
            if kind == "click":
                options = await p.evaluate("""([x, y]) => { const e = document.elementFromPoint(x, y);
                    const s = e && e.closest('select'); if (!s || s.disabled) return null;
                    return Array.from(s.options).map((o) => ({label: o.text.trim(), value: o.value, disabled: o.disabled})); }""",
                                           [x, y])
                if options is not None:
                    return {"select": {"x": x, "y": y, "options": options[:200]}}
                await p.mouse.click(x, y)
            elif kind == "select":
                handle = await p.evaluate_handle("""([x, y]) => { const e = document.elementFromPoint(x, y);
                    return e && e.closest('select'); }""", [x, y])
                el = handle.as_element()
                if el is None:
                    raise ValueError("The dropdown is no longer there")
                await el.select_option(value=str(ev.get("value", "")))  # fires the change the recorder captures
            elif kind == "type":
                await p.keyboard.type(str(ev.get("text", ""))[:500], delay=5)
            elif kind == "key":
                key = str(ev.get("key", ""))
                if key in ("Enter", "Tab", "Backspace", "Delete", "Escape", "ArrowUp", "ArrowDown", "ArrowLeft",
                           "ArrowRight", "Home", "End", "Space"):
                    await p.keyboard.press(key)
            elif kind == "scroll":
                await p.mouse.wheel(0, float(ev.get("dy", 0)))
            elif kind == "back":
                await p.go_back(wait_until="domcontentloaded", timeout=15000)
            elif kind == "goto":
                url = str(ev.get("url", ""))
                if not self.scope.is_url_allowed(url):
                    raise ValueError("That address is outside the project's allowed domains")
                await p.goto(url, wait_until="domcontentloaded", timeout=30000)
        return None

    async def finish(self) -> dict:
        """What to keep: the session, the steps (with values), and how to recognise the signed-in page."""
        async with self.lock:
            await wait_for_stable(self.page, 400, 5000)
            url = self.page.url
            if not self.scope.is_url_allowed(url):
                raise ValueError("The browser is not on the site any more; go back to a signed-in page of the site")
            if await self.page.locator("input[type=password]").locator("visible=true").count():
                raise ValueError("The page still shows a password field: finish signing in, then save")
            body = await self.page.locator("body").inner_text(timeout=5000)
            names = await self.page.evaluate("""() => Array.from(document.querySelectorAll('a,button,[role=button],[role=menuitem]'))
                .map(e => (e.innerText || e.getAttribute('aria-label') || e.title || '').trim()).join(' | ')""")
            steps = clean_steps(self.steps)
            if not steps:
                raise ValueError("No sign-in steps were recorded: type the user name and password in the window")
            if any(re.search(r"regist|sign.?up|create (an )?account|forgot|reset", st.get("name", ""), re.I)
                   and st["action"] == "click" for st in steps):
                raise ValueError("The recording includes registering or resetting an account, which would be repeated "
                                 "every time the session is renewed. Record again and only sign in with an existing account.")
            first = steps[0].get("url") or ""
            start = first if first and self.scope.is_url_allowed(first) else self.start_url
            state = await full_storage_state(self._ctx)
            return {"start_url": start, "steps": steps, "storage_state": state,
                    "check": {"url": url, "login_url": start, "logout_seen": bool(_LOGOUT.search(body + " " + names))}}

    async def close(self) -> None:
        for closer in (self._ctx and self._ctx.close, self._browser and self._browser.close, self._pw and self._pw.stop):
            if closer:
                try:
                    await closer()
                except Exception:
                    pass


class RecordingManager:
    """Recordings live in the API process (one per user at a time, a few in all), closed when idle."""

    def __init__(self) -> None:
        self._items: dict[str, Recording] = {}

    async def start(self, **kw) -> Recording:
        await self.sweep()
        if len(self._items) >= MAX_RECORDINGS:
            raise RuntimeError("Too many login recordings are open; finish or cancel one first")
        for r in list(self._items.values()):
            if r.user_id and r.user_id == kw.get("user_id"):
                await self.cancel(r.id)
        rec = Recording(id=uuid.uuid4().hex, **kw)
        try:
            await rec.start()
        except Exception:
            await rec.close()
            raise
        self._items[rec.id] = rec
        return rec

    def get(self, rec_id: str, org_id: str) -> Recording | None:
        r = self._items.get(rec_id)
        return r if r and r.org_id == org_id else None

    async def cancel(self, rec_id: str) -> None:
        r = self._items.pop(rec_id, None)
        if r:
            await r.close()

    async def sweep(self) -> None:
        now = time.monotonic()
        for rid, r in list(self._items.items()):
            if now - r.last_used > IDLE_SECONDS:
                await self.cancel(rid)


recordings = RecordingManager()
