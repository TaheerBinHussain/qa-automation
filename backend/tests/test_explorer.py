"""Guided exploration (client delivery, part 2): one small decision per call on listed elements; the platform acts and
observes; a test is written from observations only and kept only after two replays. A scripted model stands in for the
AI here, so the rules of the engine are what is tested."""
import asyncio
import re

import pytest
from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from tests.sites.harness import serve

pytestmark = pytest.mark.browser

PRODUCTS = ["Claw Hammer", "Garden Saw", "Wood Chisel"]


def _shop() -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None)
    cards = "".join(f'<div class="card"><h3><a href="/product/{i}">{n}</a></h3><span>$1{i}.00</span>'
                    f'<button class="add" onclick="add()">Add to cart</button></div>' for i, n in enumerate(PRODUCTS))

    @app.get("/", response_class=HTMLResponse)
    def home():
        return f"""<html><head><title>Tools</title></head><body><nav><a href="/cart" id="cart">Cart <span id="badge"></span></a>
          <a href="/logout">Log out</a></nav><form action="/search"><input name="q" placeholder="Search"><button>Search</button></form>
          <h1>Tools</h1>{cards}<button id="dead">Compare</button><button id="order" onclick="fetch('/api/order', {{method: 'POST'}})">Place order</button>
          <form id="news" onsubmit="event.preventDefault(); fetch('/api/subscribe', {{method: 'POST'}}).then(() => msg.textContent = 'Subscribed')">
          <input name="email" placeholder="Email"><button>Subscribe</button></form><p id="msg"></p>
          <script>function add() {{ const n = +(sessionStorage.n || 0) + 1; sessionStorage.n = n; badge.textContent = n;
            document.getElementById('toast').textContent = 'Added to your cart'; }}</script><p id="toast" role="status"></p></body></html>"""

    @app.get("/search", response_class=HTMLResponse)
    def search(q: str = ""):
        hits = [n for n in PRODUCTS if q.lower() in n.lower()]
        return f"<html><body><h1>Results for {q}</h1>" + "".join(f"<p>{n}</p>" for n in hits) + "</body></html>"

    @app.get("/cart", response_class=HTMLResponse)
    def cart():
        return """<html><body><h1>Your cart</h1><p id="items"></p><script>
          document.getElementById('items').textContent = (sessionStorage.n || 0) + ' item(s) in your cart';</script></body></html>"""

    return app


def _pick(context: dict, name: str) -> int | None:
    for line in context["elements"]:
        m = re.match(r"\[(\d+)\] \S+ \"([^\"]*)\"", line)
        if m and m.group(2).startswith(name):
            return int(m.group(1))
    return None


def _scripted(plans: dict[str, list]):
    """A stand-in for the model: per goal, a list of (action, element name, value) decisions."""
    async def call(context):
        plan = plans[context["goal"]]
        if not plan:
            return {"action": "done"}
        action, name, value = plan.pop(0)
        idx = 999 if name == "#invalid" else _pick(context, name)
        return {"action": action, "element": idx, "value": value or ""}
    return call


def test_exploration_builds_tests_from_what_it_observed_and_keeps_only_replayable_ones():
    from app.services.generation.explorer import Explorer, Goal, plan_goals
    from app.services.scope import Scope

    with serve(_shop()) as base:
        goals = [Goal("G-1", "add to cart", "/", kind="cart"), Goal("G-2", "search", "/", kind="search"),
                 Goal("G-3", "dead button", "/", kind="state:x"), Goal("G-4", "subscribe", "/", kind="form:newsletter")]
        plans = {"add to cart": [("click", "#invalid", None), ("click", "Add to cart", None), ("click", "Log out", None),
                                 ("click", "Cart", None)],
                 "search": [("fill", "Search", "Hammer"), ("press_enter", "Search", None)],
                 "dead button": [("click", "Compare", None)],
                 "subscribe": [("fill", "Email", "test@example.com"), ("click", "Subscribe", None)]}
        ex = Explorer(None, base_url=base, scope=Scope(["127.0.0.1"], allow_private=True), org_id="o", project_id="p",
                      job_id=None, block_writes=True, call=_scripted(plans))
        out = asyncio.run(ex.run(goals))
    assert out.stats["refused"] == 2  # an element that is not listed, and signing out
    titles = [s["title"] for s in out.specs]
    assert len(out.specs) == 2, (titles, out.stats, out.notes)
    cart = next(s for s in out.specs if "Add to cart" in s["title"])
    actions = [st["action"] for st in cart["steps"]]
    assert actions[:2] == ["goto", "click"] and "assert_url" in actions
    assert any(st["action"] == "assert_text" and "Added to your cart" in st["value"] for st in cart["steps"])
    assert cart["steps"][1]["locator"] == {"strategy": "role", "role": "button", "value": "Add to cart", "exact": True}
    search = next(s for s in out.specs if s["title"].startswith("Search"))
    # "Claw Hammer" was on the page before the search, so it proves nothing about the search and is not a check.
    assert [st["value"] for st in search["steps"] if st["action"] == "assert_text"] == ["Results for Hammer"]
    assert all("replayed-2x" in s["tags"] for s in out.specs)
    assert out.stats["discarded"] == {"nothing observable to check": 1, "needed to send data (safe mode)": 1}

    goals = plan_goals({"pages": [{"route": "/", "page_kinds": ["catalog"], "forms": [{"purpose": "search"},
                                                                                      {"purpose": "contact"}],
                                   "elements": [{"role": "link", "text": "Claw Hammer"}, {"text": "Add to cart"}],
                                   "headings": ["Tools"]}]},
                       [{"text": "Customers can filter tools by price", "ref": "DOC-1#1"}], signed_in=False,
                       data_allowed=False)
    kinds = [g.kind for g in goals]
    assert {"requirement", "search", "cart", "detail"} <= set(kinds) and "form:contact" not in kinds  # no data on prod
    assert "'Claw'" in next(g.text for g in goals if g.kind == "search")  # a word from the page, not invented


def test_the_model_cannot_choose_what_is_not_allowed():
    from app.services.generation.explorer import _refusal

    els = {0: {"i": 0, "tag": "input", "role": "textbox", "type": "password", "name": "Password"},
           1: {"i": 1, "tag": "select", "role": "combobox", "name": "Sort", "options": ["Name (A to Z)", "Price (low to high)"]},
           2: {"i": 2, "tag": "button", "role": "button", "name": "Place order"},
           3: {"i": 3, "tag": "a", "role": "link", "name": "Sign out"}}
    assert "password" in _refusal({"action": "fill", "element": 0, "value": "x"}, els, False)
    assert "not one of the listed options" in _refusal({"action": "select", "element": 1, "value": "Newest"}, els, False)
    assert _refusal({"action": "select", "element": 1, "value": "Price (low to high)"}, els, False) == ""
    assert "pay" in _refusal({"action": "click", "element": 2}, els, False)
    assert "signing out" in _refusal({"action": "click", "element": 3}, els, False)
    assert "not in the list" in _refusal({"action": "click", "element": 9}, els, False)


def test_generation_uses_guided_exploration_by_default(monkeypatch):
    """The generation job: rule-based tests plus explored ones (origin ai_explored), each AI decision recorded with
    its prompt version and cost; no AI-written whole tests."""
    import json

    from sqlalchemy import select

    from app.core.config import settings
    from app.db.session import SessionLocal
    from app.models import AIGeneration, Job, TestCase
    from app.models.enums import JobType
    from app.services import jobs
    from app.services.discovery.crawler import Crawler, DiscoveryConfig
    from app.workers.handlers import handle_generation, handle_validation
    from tests.test_integration import FakeLLM, _seed_project_with_map, client, db_ready  # noqa: F401

    monkeypatch.setattr(settings, "allow_private_network_targets", True)
    monkeypatch.setattr(settings, "llm_prices", '{"fake-model": [0.15, 0.6]}')

    def decide(system, user):
        ctx = json.loads(user)
        done = len(ctx["steps_so_far"])
        pick = lambda name: next(int(l.split("]")[0][1:]) for l in ctx["elements"] if f'"{name}' in l)  # noqa: E731
        if ctx["goal"].startswith("Add one product") and done < 2:
            return {"action": "click", "element": pick("Add to cart" if done == 0 else "Cart")}
        if ctx["goal"].startswith("Search") and done < 2:
            return {"action": "fill", "element": pick("Search"), "value": "Hammer"} if done == 0 else \
                {"action": "press_enter", "element": pick("Search")}
        return {"action": "done"}

    fake = FakeLLM(decide)
    monkeypatch.setattr("app.services.llm.records.get_llm", lambda: fake)
    monkeypatch.setattr("app.services.generation.generator.get_llm", lambda: fake)
    with serve(_shop()) as base:
        cfg = DiscoveryConfig(start_url=base + "/", allowed_domains=["127.0.0.1"], max_pages=4, capture_screenshots=False,
                              explore_interactions=False, use_sitemap=False, respect_robots=False)
        app_map = asyncio.run(Crawler(cfg).run())
        from fastapi.testclient import TestClient

        from app.main import app as api
        with TestClient(api) as c:
            h, pid, target, env, dr_id, org_id = _seed_project_with_map(c, app_map, functional_tests="explore",
                                                                        url=base + "/")
            with SessionLocal() as db:
                job = jobs.create_job(db, JobType.TEST_GENERATION, org_id=org_id, project_id=pid, input={"max_tests": 20})
                db.commit()
                out = handle_generation(db, job)
                db.commit()
                vjob = db.scalars(select(Job).where(Job.parent_job_id == job.id)).one()
                handle_validation(db, vjob)
                db.commit()
                tcs = db.scalars(select(TestCase).where(TestCase.project_id == pid)).all()
                explored = [t for t in tcs if t.origin == "ai_explored"]
                assert explored and not [t for t in tcs if t.origin == "ai_generated"], [t.title for t in tcs]
                assert any("Guided exploration" in n for n in out["coverage_notes"])
                gens = db.scalars(select(AIGeneration).where(AIGeneration.job_id == job.id,
                                                             AIGeneration.purpose == "explore_step")).all()
                assert gens and all(g.prompt_version == "ex-1.0" and g.model == "fake-model" for g in gens)


def test_an_error_seen_while_exploring_is_never_an_expected_result():
    """Proof run 2 (Toolshop): explored tests expected "Oeps, something went wrong" after Add to cart and "Subject is
    required" after choosing a subject; steps after the last check (5 more Add to cart clicks) proved nothing."""
    from app.services.generation.explorer import Explorer, Goal
    from app.services.scope import Scope

    ex = Explorer(None, base_url="https://x.test", scope=Scope(["x.test"]), org_id="o", project_id="p", job_id=None)
    ex._seen_problems = []
    after = {"url": "https://x.test/p/1", "alerts": ["Oeps, something went wrong."],
             "lines": ["Oeps, something went wrong.", "Cart (1)", "Capturing Screenshots on Test Failure"]}
    checks = ex._checks("https://x.test/p/1", set(), set(), after, {"action": "click"}, {"name": "Add to cart"})
    # an error message is not a check; a blog title that happens to say "failure" is not an error message
    assert [c["value"] for c in checks] == ["Cart (1)", "Capturing Screenshots on Test Failure"]
    assert ex._seen_problems == ["Oeps, something went wrong."]
    steps = [{"action": "goto", "value": "/p/1"}, {"action": "click", "description": "Click 'Add to cart'"},
             {"action": "assert_text", "value": "Cart (1)", "description": "x"}, {"action": "click", "description": "Click 'Add to cart'"}]
    spec = ex._spec(Goal("G", "add", "/p/1", kind="cart"), steps)
    assert spec["steps"][-1]["action"] == "assert_text" and spec["title"].startswith("Add to cart")
    spec = ex._spec(Goal("G", "add", "/p/1", kind="cart"), [steps[0], {"action": "click", "description": "Click 'Details'"},
                                                          steps[2]])
    assert spec["title"].startswith("Interaction")  # the title names only what the steps did
