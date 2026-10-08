"""Guided exploration: functional tests built for a small model (client delivery, part 2).

The AI never writes a test. For each goal (chosen by rules from the discovery map and the uploaded requirements), the
platform shows the model the page as a numbered list of the elements actually on it, and the model makes ONE small
decision per call: click 3, type "hammer" into 5, choose "Price (low to high)" in 7, or done. Anything that is not on the
list, or not allowed (signing out, paying, deleting, typing a password), is refused. The platform performs each step
itself and records what it observed: the address, new text, messages.

A test is written from those observations only (no expectation is invented): the steps that were performed, each
followed by a check of what that step visibly changed. It is kept only if it then passes two replays in fresh browser
sessions. Exploration on a production site runs with every data-sending request stopped in the browser unless the
project allows data creation.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlparse

from app.services.discovery.sitekind import _BUY
from app.services.execution.browser import AuthConfig, launch_browser, new_isolated_context, wait_for_stable
from app.services.generation.heuristic import route_template
from app.services.llm.budget import BudgetExceeded
from app.services.llm.client import LLMUnavailable
from app.services.llm.prompts import EXPLORE_STEP
from app.services.scope import Scope

logger = logging.getLogger(__name__)

MAX_ELEMENTS = 45
_LOGOUT = re.compile(r"\b(log\s?out|sign\s?out|logoff|abmelden|d[ée]connexion|cerrar sesi[oó]n)\b", re.I)
_FORBIDDEN = re.compile(r"\b(pay|place (the )?order|complete (the )?(order|purchase)|confirm (order|purchase|payment)|"
                        r"buy now|checkout now|finish|delete (my )?account|close (my )?account|remove account|"
                        r"unsubscribe|change password|reset password|delete all|empty (the )?cart)\b", re.I)
# Text that reports a problem: seen while exploring it is never written down as the expected result (a test would then
# treat the bug as correct, proof run 2: "Oeps, something went wrong" after Add to cart); it is reported for review.
_PROBLEM = re.compile(r"\b(error|wrong|failed|failure|invalid|not valid|required|could not|couldn't|try again|oops|oeps|"
                      r"denied|forbidden|not found|unavailable)\b", re.I)
_VOLATILE = re.compile(r"\d{1,2}:\d{2}|\b\d{5,}\b|\b(19|20)\d{2}-\d{2}-\d{2}\b|\b(ago|today|yesterday|seconds?|minutes?)\b",
                       re.I)
_STOPWORDS = {"home", "about", "contact", "login", "logout", "sign", "menu", "search", "cart", "account", "more", "next",
              "previous", "back", "close", "open", "view", "show", "read", "click", "here", "with", "your", "this", "that",
              "from", "page", "help", "privacy", "policy", "terms", "cookie", "cookies", "shop", "store", "products"}

# The page, as the model sees it: visible interactive elements, numbered; plus what a visitor reads.
SNAPSHOT_JS = r"""
(max) => {
  const vis = (e) => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
    return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none' && r.bottom > -50; };
  const label = (e) => {
    const l = e.labels && e.labels[0] ? e.labels[0].innerText : '';
    return (e.getAttribute('aria-label') || l || e.getAttribute('placeholder') || e.innerText || (e.type === 'submit' || e.type === 'button' ? e.value : '')
            || e.title || e.getAttribute('alt') || '').trim().replace(/\s+/g, ' ').slice(0, 60);
  };
  const role = (e) => { const t = e.tagName.toLowerCase(), ty = (e.getAttribute('type') || '').toLowerCase();
    if (e.getAttribute('role')) return e.getAttribute('role');
    if (t === 'a') return 'link'; if (t === 'button' || /^(submit|button|reset|image)$/.test(ty)) return 'button';
    if (t === 'select') return 'combobox'; if (t === 'textarea') return 'textbox';
    if (ty === 'checkbox') return 'checkbox'; if (ty === 'radio') return 'radio';
    if (t === 'input') return ty === 'search' ? 'searchbox' : 'textbox'; return 'button'; };
  document.querySelectorAll('[data-qa-idx]').forEach((e) => e.removeAttribute('data-qa-idx'));
  const all = Array.from(document.querySelectorAll('a[href], button, input:not([type=hidden]), select, textarea, [role=button], [role=link], [role=tab], [role=checkbox], [role=menuitem], [role=option]'))
    .filter(vis);
  const els = [];
  for (const e of all) {
    if (els.length >= max) break;
    const i = els.length; e.setAttribute('data-qa-idx', String(i));
    const tag = e.tagName.toLowerCase();
    els.push({i, tag, role: role(e), type: (e.getAttribute('type') || '').toLowerCase(), name: label(e),
      id: e.id || '', nameattr: e.getAttribute('name') || '',
      testid: e.getAttribute('data-test') || e.getAttribute('data-testid') || e.getAttribute('data-test-id') || e.getAttribute('data-qa') || '',
      href: tag === 'a' ? (e.getAttribute('href') || '') : '', disabled: !!e.disabled,
      options: tag === 'select' ? Array.from(e.options).slice(0, 15).map((o) => o.text.trim()) : [],
      value: (tag === 'select' ? (e.options[e.selectedIndex] || {}).text : (/^(checkbox|radio)$/.test(e.type) ? String(e.checked) : (e.type === 'password' ? '' : e.value || ''))).slice(0, 40)});
  }
  const lines = (document.body ? document.body.innerText : '').split('\n').map((l) => l.trim().replace(/\s+/g, ' '))
    .filter((l) => l && l.length <= 140);
  const alerts = Array.from(document.querySelectorAll('[role=alert], [role=status], [aria-live], .alert, .error, .success, .message, .toast, .notification'))
    .filter(vis).map((e) => (e.innerText || '').trim().replace(/\s+/g, ' ')).filter((t) => t && t.length <= 200).slice(0, 5);
  return {url: location.href, title: document.title, h1: (document.querySelector('h1') || {}).innerText || '',
          lines: Array.from(new Set(lines)).slice(0, 400), alerts, elements: els};
}
"""


@dataclass
class Goal:
    key: str
    text: str
    route: str
    requires_auth: bool = False
    kind: str = ""
    requirement_ref: str = ""


@dataclass
class ExploreOutcome:
    specs: list[dict] = field(default_factory=list)
    generation_ids: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=lambda: {"goals": 0, "ai_calls": 0, "refused": 0, "kept": 0,
                                                           "discarded": {}})

    def discard(self, reason: str) -> None:
        self.stats["discarded"][reason] = self.stats["discarded"].get(reason, 0) + 1


# --------------------------------------------------------------------------------------------------------------- goals
def _term(page: dict) -> str:
    """A word a visitor could search for: from the page's own item names, never invented."""
    names = [e.get("text") or "" for e in page.get("elements", []) if e.get("role") == "link"] + page.get("headings", [])
    for n in names:
        for w in re.findall(r"[A-Za-zÀ-ÿ]{4,}", str(n)):
            if w.lower() not in _STOPWORDS:
                return w
    return ""


def plan_goals(app_map: dict, requirements: list[dict] | None = None, *, signed_in: bool, data_allowed: bool,
               max_goals: int = 10) -> list[Goal]:
    """What to explore, decided by rules from what discovery saw (and from uploaded requirements). No AI."""
    from app.services.discovery.crawlcontrol import is_error_page

    # An app page the static host answers with 404 but the app clearly shows is a page (proof: saucedemo).
    pages = [p for p in app_map.get("pages", []) if not p.get("soft_404") and not is_error_page(p)
             and (signed_in or not p.get("requires_auth"))]
    seen_tpl: set[str] = set()
    reps = [p for p in pages if not (route_template(p["route"]) in seen_tpl or seen_tpl.add(route_template(p["route"])))]
    goals: list[Goal] = []
    kinds_done: set[tuple[str, str]] = set()

    def add(kind: str, page: dict, text: str, ref: str = "") -> None:
        key = (kind, route_template(page["route"]))
        if key in kinds_done or len(goals) >= max_goals * 2:
            return
        kinds_done.add(key)
        goals.append(Goal(key=f"G-{len(goals) + 1:02d}", text=text, route=page["route"],
                          requires_auth=bool(page.get("requires_auth")), kind=kind, requirement_ref=ref))

    for req in (requirements or [])[:6]:
        text = re.sub(r"\s+", " ", str(req.get("text") or req.get("title") or "")).strip()[:240]
        if not text:
            continue
        words = {w.lower() for w in re.findall(r"[A-Za-zÀ-ÿ]{4,}", text)}
        best = max(reps or pages, key=lambda p: len(words & {w.lower() for w in re.findall(
            r"[A-Za-zÀ-ÿ]{4,}", f"{p.get('title', '')} {' '.join(p.get('headings', [])[:5])} {p['route']}")}), default=None)
        if best:
            add("requirement", best, f"Check that the site does what this requirement says: \"{text}\"",
                req.get("ref") or req.get("id") or "")
    for p in reps:
        forms = p.get("forms") or []
        if any(f.get("purpose") == "search" for f in forms) or "search" in (p.get("page_kinds") or []):
            term = _term(p)
            if term:
                add("search", p, f"Search the site for '{term}' with its search box and look at the results")
        if any(_BUY.search(e.get("text") or e.get("label") or "") for e in p.get("elements", [])):
            add("cart", p, "Add one product to the cart, then open the cart and look at what it shows")
        if {"catalog", "product_list", "listing"} & set(p.get("page_kinds") or []):
            add("detail", p, "Open the details of one item from this list")
        for st in (p.get("states") or [])[:3]:
            if st.get("effect") in ("open", "update", "filter", "navigation") and st.get("trigger_name"):
                add(f"state:{st['trigger_name'][:30]}", p, f"Use the '{st['trigger_name'][:40]}' control and one of the "
                                                            "options it shows")
        for f in forms:
            if f.get("purpose") in ("search", "login") or f.get("has_password"):
                continue
            if data_allowed:
                add(f"form:{f.get('purpose')}", p, f"Fill in the {f.get('purpose') or 'main'} form with valid test data "
                                                   "and send it")
        if p.get("requires_auth"):
            add("signed_in", p, f"Use the main function of the signed-in page '{(p.get('title') or p['route'])[:50]}'")
    # Interleave kinds so a big catalogue does not use every slot on one kind of goal.
    by_kind: dict[str, list[Goal]] = {}
    for g in goals:
        by_kind.setdefault(g.kind.split(":")[0], []).append(g)
    out: list[Goal] = []
    while len(out) < max_goals and any(by_kind.values()):
        for k in list(by_kind):
            if by_kind[k] and len(out) < max_goals:
                out.append(by_kind[k].pop(0))
    return out


# ---------------------------------------------------------------------------------------------------------- the model
def _element_line(e: dict) -> str:
    bits = [f"[{e['i']}] {e['role']}"]
    if e.get("name"):
        bits.append(f"\"{e['name']}\"")
    if e.get("type") and e["role"] in ("textbox", "searchbox"):
        bits.append(f"type={e['type']}")
    if e.get("value"):
        bits.append(f"value=\"{e['value']}\"")
    if e.get("options"):
        bits.append("options=" + json.dumps(e["options"]))
    if e.get("disabled"):
        bits.append("disabled")
    return " ".join(bits)


def _refusal(choice: dict, els: dict[int, dict], allow_purchases: bool) -> str:
    """Why this choice is not allowed ('' if it is). The model may only use what is listed, in the way it allows."""
    action, idx = choice.get("action"), choice.get("element")
    if action == "done":
        return ""
    if idx not in els:
        return f"element {idx} is not in the list"
    e = els[idx]
    name = e.get("name") or ""
    if e.get("disabled"):
        return f"element {idx} is disabled"
    if _LOGOUT.search(name):
        return "signing out is not allowed"
    if _FORBIDDEN.search(name) and not allow_purchases:
        return f"'{name}' could pay, delete or change the account, which exploration never does"
    if action == "fill":
        if e["role"] not in ("textbox", "searchbox") or e["tag"] not in ("input", "textarea"):
            return f"element {idx} is not a text field"
        if e.get("type") == "password":
            return "exploration never types passwords"
        if not (choice.get("value") or "").strip():
            return "fill needs a value"
    if action == "select":
        if e["tag"] != "select":
            return f"element {idx} is not a dropdown"
        if choice.get("value") not in (e.get("options") or []):
            return f"'{choice.get('value')}' is not one of the listed options"
    if action == "press_enter" and e["role"] not in ("textbox", "searchbox"):
        return "press_enter needs a text field"
    if action == "click" and e["role"] in ("textbox", "searchbox") and e["tag"] in ("input", "textarea"):
        return "click a button or link, or fill the field"
    return ""


def _locators(e: dict) -> list[dict]:
    """Ways to find this element again in a replay, most stable first."""
    out = []
    if e.get("testid"):
        out.append({"strategy": "testid", "value": e["testid"]})
    if e.get("name") and e["role"] in ("link", "button", "combobox", "checkbox", "radio", "tab", "menuitem", "textbox",
                                       "searchbox", "option"):
        out.append({"strategy": "role", "role": e["role"], "value": e["name"], "exact": True})
    if e.get("id") and not re.search(r"\d{3,}|[a-f0-9]{8,}", e["id"]):
        out.append({"strategy": "css", "value": f"#{e['id']}" if re.fullmatch(r"[A-Za-z][\w-]*", e["id"]) else
                    f"[id=\"{e['id']}\"]"})
    if e.get("nameattr"):
        out.append({"strategy": "css", "value": f"{e['tag']}[name=\"{e['nameattr']}\"]"})
    if e.get("href") and e["tag"] == "a" and not e["href"].startswith(("javascript", "#")) and len(e["href"]) < 200:
        out.append({"strategy": "css", "value": f"a[href=\"{e['href']}\"]"})
    if e.get("name") and e["tag"] in ("a", "button"):
        out.append({"strategy": "text", "value": e["name"], "exact": True})
    return out


def _path(url: str) -> str:
    p = urlparse(url)
    frag = f"#{p.fragment}" if p.fragment.startswith(("/", "!")) else ""
    return (p.path or "/") + frag


def _stable_path(path: str) -> str:
    """An address to check after a step, without parts that change per visit (ids, tokens)."""
    parts = path.split("/")
    keep = []
    for seg in parts:
        if re.fullmatch(r"\d{2,}|[0-9a-f]{8,}(-[0-9a-f]{4,})*", seg or "x", re.I):
            break
        keep.append(seg)
    out = "/".join(keep)
    return out if out.strip("/#") else ""


def _good_line(line: str) -> bool:
    return 3 <= len(line) <= 80 and bool(re.search(r"[A-Za-zÀ-ÿ]{2,}", line)) and not _VOLATILE.search(line)


# ------------------------------------------------------------------------------------------------------------ engine
class Explorer:
    def __init__(self, db, *, base_url: str, scope: Scope, org_id: str, project_id: str, job_id: str | None,
                 budget=None, storage_state: dict | None = None, block_writes: bool = True, allow_purchases: bool = False,
                 environment_type: str = "production", max_steps: int = 8, call=None) -> None:
        self.db, self.base_url, self.scope = db, base_url.rstrip("/"), scope
        self.org_id, self.project_id, self.job_id, self.budget = org_id, project_id, job_id, budget
        self.storage_state, self.block_writes, self.allow_purchases = storage_state, block_writes, allow_purchases
        self.environment_type, self.max_steps = environment_type, max_steps
        self._call = call  # tests inject a scripted model here
        self.out = ExploreOutcome()
        self._stop = ""
        self._seen_problems: list[str] = []

    async def _decide(self, goal: Goal, snap: dict, history: list[str]) -> dict:
        context = {"goal": goal.text, "page": {"address": _path(snap["url"]), "title": snap["title"][:120],
                                              "heading": (snap["h1"] or "")[:120],
                                              "text": [l for l in snap["lines"] if _good_line(l)][:25],
                                              "messages": snap["alerts"]},
                   "elements": [_element_line(e) for e in snap["elements"]],
                   "steps_so_far": history[-8:]}
        self.out.stats["ai_calls"] += 1
        if self._call is not None:
            return await self._call(context)
        from app.services.llm.records import run_llm

        resp, gen = await asyncio.to_thread(run_llm, self.db, template=EXPLORE_STEP, context=context, org_id=self.org_id,
                                            project_id=self.project_id, job_id=self.job_id, budget=self.budget,
                                            max_tokens=200)
        self.out.generation_ids.append(gen.id)
        return resp.data

    async def _context(self, browser, requires_auth: bool):
        auth = AuthConfig(auth_type="storage_state", storage_state=self.storage_state) if (
            requires_auth and self.storage_state) else None
        ctx = await new_isolated_context(browser, self.scope, auth=auth)
        page = await ctx.new_page()
        writes: list[str] = []
        if self.block_writes:
            async def _no_writes(route, request) -> None:
                if request.method in ("GET", "HEAD", "OPTIONS"):
                    await route.fallback()
                else:
                    writes.append(f"{request.method} {request.url.split('?')[0][:120]}")
                    await route.abort("blockedbyclient")

            await page.route("**/*", _no_writes)
        return ctx, page, writes

    async def _settle(self, page) -> None:
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=10000)
        except Exception:
            pass
        await wait_for_stable(page, 400, 5000)

    async def _episode(self, browser, goal: Goal) -> dict | None:
        ctx, page, writes = await self._context(browser, goal.requires_auth)
        try:
            await page.goto(urljoin(self.base_url + "/", goal.route.lstrip("/")), wait_until="domcontentloaded",
                            timeout=30000)
            await self._settle(page)
            steps: list[dict] = [{"action": "goto", "value": goal.route, "description": f"Open {goal.route}"}]
            history: list[str] = []
            uses: dict[tuple[str, str], int] = {}
            self._seen_problems = []
            observed_any = False
            invalid = 0
            for _ in range(self.max_steps):
                snap = await page.evaluate(SNAPSHOT_JS, MAX_ELEMENTS)
                if not snap["elements"]:
                    break
                try:
                    choice = await self._decide(goal, snap, history)
                except BudgetExceeded as exc:
                    self._stop = f"AI spend limit reached: {str(exc)[:200]}"
                    break
                except LLMUnavailable as exc:
                    self._stop = f"AI unavailable: {str(exc)[:200]}"
                    break
                els = {e["i"]: e for e in snap["elements"]}
                why = _refusal(choice, els, self.allow_purchases)
                if not why and choice.get("action") in ("click", "press_enter"):
                    used = (choice["action"], (els[choice["element"]].get("name") or "") + "|" + els[choice["element"]]["role"])
                    if uses.get(used, 0) >= 2:
                        why = f"'{used[1].split('|')[0]}' was already used twice; try something else or say done"
                    uses[used] = uses.get(used, 0) + 1
                if why:
                    self.out.stats["refused"] += 1
                    invalid += 1
                    history.append(f"refused ({why}); choose again")
                    if invalid >= 2:
                        break
                    continue
                invalid = 0
                if choice["action"] == "done":
                    break
                e = els[choice["element"]]
                target = page.locator(f'[data-qa-idx="{e["i"]}"]').first
                before_lines, before_url, before_alerts = set(snap["lines"]), snap["url"], set(snap["alerts"])
                n_writes = len(writes)
                try:
                    if choice["action"] == "click":
                        await target.click(timeout=8000)
                    elif choice["action"] == "fill":
                        await target.fill(choice["value"][:120], timeout=8000)
                    elif choice["action"] == "select":
                        await target.select_option(label=choice["value"], timeout=8000)
                    else:
                        await target.press("Enter", timeout=8000)
                except Exception as exc:
                    history.append(f"{choice['action']} [{e['i']}] failed: {str(exc).splitlines()[0][:80]}")
                    continue
                await self._settle(page)
                if not page.url.startswith("http") or not self.scope.is_url_allowed(page.url):
                    # The step left the site (an outside link the scope stopped, a blank page): nothing about the site
                    # to check; the exploration of this goal ends with the steps before it (proof run 3).
                    history.append(f"{choice['action']} [{e['i']}] left the site")
                    break
                if len(writes) > n_writes:
                    # The step tried to send data and safe mode stopped it: what follows is not the site's real answer.
                    history.append(f"{choice['action']} [{e['i']}] '{e.get('name')}': the site tried to send data; "
                                   "safe mode stopped it")
                    self.out.discard("needed to send data (safe mode)")
                    return None
                after = await page.evaluate(SNAPSHOT_JS, MAX_ELEMENTS)
                locs = _locators(e)
                if not locs:
                    history.append(f"[{e['i']}] cannot be found again reliably; choose another element")
                    continue
                step = {"action": {"press_enter": "press"}.get(choice["action"], choice["action"]),
                        "locator": locs[0], "fallback_locators": locs[1:4],
                        "description": f"{choice['action'].replace('_', ' ').capitalize()} '{e.get('name') or e['role']}'"}
                if choice["action"] in ("fill", "select"):
                    step["value"] = choice["value"][:120]
                elif choice["action"] == "press_enter":
                    step["value"] = "Enter"
                steps.append(step)
                checks = self._checks(before_url, before_lines, before_alerts, after, choice, e)
                observed_any = observed_any or bool(checks)
                steps += checks
                seen = ([f"address now {_path(after['url'])}"] if _path(after["url"]) != _path(before_url) else []) + \
                       [f"new text: {c['value']}" for c in checks if c["action"] == "assert_text"]
                history.append(f"{choice['action']} [{e['i']}] '{e.get('name') or e['role']}'"
                               + (f" = '{choice['value']}'" if choice.get("value") else "") + " -> "
                               + ("; ".join(seen) if seen else "nothing visible changed"))
            if self._seen_problems:
                # For a person to judge: an error on the way is a possible defect, never an expected result.
                self.out.notes.append(f"Exploration ('{goal.text[:70]}') saw the page report a problem: "
                                      f"'{self._seen_problems[0][:100]}' — not used as an expected result; please review")
            if not observed_any:
                self.out.discard("nothing observable to check")
                return None
            return self._spec(goal, steps)
        finally:
            await ctx.close()

    def _checks(self, before_url: str, before_lines: set[str], before_alerts: set[str], after: dict, choice: dict,
                e: dict) -> list[dict]:
        """What this step visibly changed, as checks. Only observations; nothing expected that was not seen."""
        out: list[dict] = []
        if _path(after["url"]) != _path(before_url):
            stable = _stable_path(_path(after["url"]))
            if stable:
                out.append({"action": "assert_url", "value": stable, "description": f"The address now contains {stable}"})
        typed = (choice.get("value") or "").strip().lower()
        new_alerts = [a for a in after["alerts"] if a not in before_alerts and _good_line(a)]
        new_lines = [ln for ln in after["lines"] if ln not in before_lines and _good_line(ln)
                     and ln.strip().lower() != typed]
        if choice["action"] == "fill":
            return out  # typing changes the field itself; the next action shows what it did
        # Messages the page shows (alerts, status areas), not any new line: a blog title with "failure" in it is no error.
        problems = list(dict.fromkeys(t for t in new_alerts if _PROBLEM.search(t)))
        self._seen_problems += [t[:120] for t in problems[:2]]
        new_alerts = [t for t in new_alerts if t not in problems]
        new_lines = [t for t in new_lines if t not in problems]
        for text in (new_alerts[:1] or new_lines[:2]):
            out.append({"action": "assert_text", "value": text[:80], "description": f"'{text[:60]}' is shown"})
        return out[:3]

    def _spec(self, goal: Goal, steps: list[dict]) -> dict:
        # A test ends at its last check: steps after it prove nothing (and could send data for nothing).
        last = max(i for i, s in enumerate(steps) if s["action"].startswith("assert_"))
        steps = steps[:last + 1]
        checks = [s for s in steps if s["action"].startswith("assert_")]
        shown = [c["value"] for c in checks if c["action"] == "assert_text"][:2]
        url = next((c["value"] for c in checks if c["action"] == "assert_url"), "")
        outcome = (f"shows '{shown[0][:40]}'" if shown else f"leads to {url}") + (f" and {len(checks) - 1} more check(s)"
                                                                              if len(checks) > 1 else "")
        label = {"search": "Search", "cart": "Add to cart", "detail": "Item details", "signed_in": "Signed-in page",
                 "requirement": "Requirement"}.get(goal.kind.split(":")[0], "Interaction")
        if label == "Add to cart" and not any(_BUY.search(str(s.get("description") or "")) for s in steps):
            label = "Interaction"  # the title names only what the steps did
        if label == "Search" and not any(s["action"] in ("fill", "press") for s in steps):
            label = "Interaction"
        return {
            "title": f"{label} on {goal.route}: {outcome}"[:200],
            "test_condition": "Verify observed behaviour (guided exploration)",
            "category": "functional", "priority": "P2", "steps": steps,
            "expected_result": "Each step shows what it showed when the platform explored the page: "
                               + "; ".join(c["description"] for c in checks)[:900],
            "target_url": goal.route, "requires_auth": goal.requires_auth, "confidence": 0.8,
            "tags": ["explored", f"goal:{goal.kind.split(':')[0]}"],
            "source": {"type": "requirement" if goal.requirement_ref else "discovered",
                       "requirement_refs": [goal.requirement_ref] if goal.requirement_ref else [],
                       "notes": f"Guided exploration, goal: {goal.text[:200]}"},
        }

    async def _replays_pass(self, spec: dict, times: int = 2) -> tuple[bool, str]:
        """Kept only if the test passes `times` replays, each in a fresh browser session."""
        from app.services.execution.adapter import ExecutableTest, ExecutionContext, ExecutionSettings
        from app.services.execution.playwright_adapter import PlaywrightAdapter

        for n in range(times):
            results: list[dict] = []

            async def ev(*a):
                return {"artifact_id": "", "kind": a[2]}

            async def sink(test, raw):
                results.append(raw)

            test = ExecutableTest("explore", "explore", "EXPLORE", 1, spec["title"], "functional", "P2", spec["steps"], {},
                                  spec["expected_result"], spec["target_url"], spec["requires_auth"], False,
                                  block_writes=self.block_writes)
            auth = AuthConfig(auth_type="storage_state", storage_state=self.storage_state) if self.storage_state else None
            ctx = ExecutionContext("explore", "EXPLORE", self.base_url, self.scope,
                                   ExecutionSettings(retries=0, workers=1, session_spacing_ms=0, trace_on_failure=False,
                                                     confirm_failures=False, video_enabled=False,
                                                     environment_type=self.environment_type),
                                   ev, sink, lambda: False, auth=auth, auth_storage_state=self.storage_state)
            await PlaywrightAdapter().execute([test], ctx)
            final = next((r for r in results if r.get("is_final")), None)
            if not final or final["status"] != "PASSED":
                return False, f"replay {n + 1}: {(final or {}).get('status', 'no result')} " \
                              f"{((final or {}).get('error_message') or '')[:120]}"
            if ((final.get("environment") or {}).get("verification") or {}).get("pass_checked") is False:
                return False, f"replay {n + 1}: its checks did not prove anything"
        return True, ""

    async def run(self, goals: list[Goal]) -> ExploreOutcome:
        from playwright.async_api import async_playwright

        self.out.stats["goals"] = len(goals)
        async with async_playwright() as pw:
            browser = await launch_browser(pw, "chromium")
            try:
                for goal in goals:
                    if self._stop:
                        break
                    if goal.requires_auth and not self.storage_state:
                        self.out.discard("signed-in goal without a valid session")
                        continue
                    t0 = time.monotonic()
                    try:
                        spec = await self._episode(browser, goal)
                    except Exception as exc:
                        logger.warning("exploration of %s failed: %s", goal.key, exc)
                        self.out.discard("the page could not be explored")
                        continue
                    if spec is None:
                        continue
                    ok, why = await self._replays_pass(spec)
                    if not ok:
                        self.out.discard("did not pass two replays")
                        self.out.notes.append(f"{goal.text[:80]}: dropped, {why}")
                        continue
                    spec["tags"].append("replayed-2x")
                    self.out.specs.append(spec)
                    self.out.stats["kept"] += 1
                    logger.info("explored %s in %.0fs: kept", goal.key, time.monotonic() - t0)
            finally:
                await browser.close()
        if self._stop:
            self.out.notes.append(f"Exploration stopped early: {self._stop}")
        return self.out
