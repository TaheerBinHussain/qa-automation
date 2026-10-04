"""AI cost controls: spend limit per run, AI test cap, prompt-cache reuse across runs."""
import json
from types import SimpleNamespace

import pytest

from app.services.llm.budget import (
    DEFAULT_BUDGET_USD,
    SKIPPED,
    BudgetExceeded,
    SpendBudget,
    budget_limit,
    max_ai_tests,
    worst_case_cost,
)
from app.services.llm.client import LLMResponse, cost_usd
from app.services.llm.prompts import FAILURE_ANALYSIS, MANUAL_CONVERSION
from app.services.llm.records import run_llm


class Model:
    provider, model, vision_model = "openai", "gpt-4o-mini", ""

    def __init__(self, tokens_in=10_000, tokens_out=1_000, tokens_cached=0, data=None):
        self.calls, self.tokens_in, self.tokens_out, self.tokens_cached = 0, tokens_in, tokens_out, tokens_cached
        self.data = data or {"steps": []}

    def complete_json(self, system, user, image_png=None, max_tokens=0, **kw):
        self.calls += 1
        return LLMResponse(data=self.data, raw_text=json.dumps(self.data), provider="openai", model="gpt-4o-mini",
                           tokens_in=self.tokens_in, tokens_out=self.tokens_out, tokens_cached=self.tokens_cached)


class DB:
    """Just enough of a session for run_llm: records rows, keeps cache entries by key."""

    def __init__(self):
        self.rows, self.cache = [], {}

    def add(self, obj):
        obj.id = f"gen-{len(self.rows) + 1}"
        self.rows.append(obj)

    def flush(self):
        pass

    def get(self, model, key):
        return self.cache.get(key)

    def merge(self, obj):
        from datetime import datetime, timezone

        obj.created_at = obj.created_at or datetime.now(timezone.utc)
        self.cache[obj.key] = obj


@pytest.fixture(autouse=True)
def _no_storage(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "llm_cache_enabled", True)  # these tests use an in-memory cache
    monkeypatch.setattr("app.services.llm.records.get_storage", lambda: type("S", (), {
        "put": lambda self, key, data, ct: type("O", (), {"key": key})()})())


def call(db, model, budget=None, context=None, basis=None, max_tokens=2000, template=MANUAL_CONVERSION):
    return run_llm(db, template=template, context=context or {"text": "page"}, org_id=None, project_id=None, llm=model,
                   budget=budget, cache_basis=basis, max_tokens=max_tokens)


def test_project_settings_and_defaults():
    assert budget_limit({}) == DEFAULT_BUDGET_USD == 0.25
    assert budget_limit({"ai_budget_usd_per_run": 1.5}) == 1.5 and budget_limit({"ai_budget_usd_per_run": 0}) == 0.0
    assert max_ai_tests({}) == 30 and max_ai_tests({"max_ai_tests_per_run": 5}) == 5


def test_worst_case_assumes_every_output_token_is_used():
    # gpt-4o-mini: $0.15 / $0.60 per 1M tokens. 30,000 chars ~ 10,000 tokens.
    assert worst_case_cost("gpt-4o-mini", 30_000, 16_384) == pytest.approx(10_000 * 0.15e-6 + 16_384 * 0.60e-6)
    assert worst_case_cost("unknown-model", 100, 100) is None


def test_provider_cached_input_is_billed_at_half_price():
    full = cost_usd("gpt-4o-mini", 10_000, 0)
    assert cost_usd("gpt-4o-mini", 10_000, 0, tokens_cached=10_000) == pytest.approx(full / 2)
    r = LLMResponse(data={}, raw_text="", provider="openai", model="gpt-4o-mini", tokens_in=10_000, tokens_cached=4_000)
    assert r.cost_usd == pytest.approx(cost_usd("gpt-4o-mini", 6_000, 0) + cost_usd("gpt-4o-mini", 4_000, 0) / 2)


def test_spend_is_counted_and_the_limit_stops_the_next_call():
    db, model = DB(), Model(tokens_in=10_000, tokens_out=1_000)  # $0.0021 per call
    budget = SpendBudget(limit_usd=0.004)
    call(db, model, budget, context={"text": "a"}, max_tokens=1000)
    assert budget.spent_usd == pytest.approx(0.0021) and not budget.reached
    with pytest.raises(BudgetExceeded, match="AI spend limit reached"):
        call(db, model, budget, context={"text": "b"}, max_tokens=4000)  # worst case $0.0024 > $0.0019 left
    assert model.calls == 1  # the second call was never sent
    stopped = db.rows[-1]
    assert stopped.status == SKIPPED and stopped.cost_usd == 0.0 and "not made" in stopped.error
    assert budget.reached and "1 AI call(s) were not made" in budget.message()


def test_zero_budget_makes_no_paid_calls_but_cache_hits_are_free():
    db, model = DB(), Model()
    call(db, model, context={"text": "same"})  # first run, no limit: fills the cache
    budget = SpendBudget(limit_usd=0.0)
    resp, gen = call(db, model, budget, context={"text": "same"})
    assert resp.cached and gen.cost_usd == 0.0 and model.calls == 1
    with pytest.raises(BudgetExceeded):
        call(db, model, budget, context={"text": "different"})
    assert model.calls == 1


def test_unknown_price_cannot_be_enforced_so_no_call_is_made():
    db, model = DB(), Model()
    model.model = "mystery-model"
    with pytest.raises(BudgetExceeded, match="no price is configured"):
        call(db, model, SpendBudget(limit_usd=10))
    assert model.calls == 0


def test_repeat_of_the_same_failure_is_answered_from_the_cache():
    """A second run with the same failure differs only in timings, attempt, evidence ids and history."""
    from app.services.analysis.analyzer import failure_cache_basis

    def ctx(duration, evidence_id, history):
        return {"test": {"test_id": "TC-0001", "version": 1, "title": "Header is accessible"},
                "result": {"status": "FAILED", "failed_step": 2, "error_message": "2 serious violations", "duration_ms": duration,
                           "attempt": 1},
                "steps": [{"n": 2, "action": "audit_accessibility", "status": "failed"}],
                "evidence": [{"id": evidence_id, "kind": "screenshot", "step": 2, "bytes": 1234}],
                "history_for_this_test": history}

    data = {"summary": "Header issues", "classification": "application_defect", "confidence": 0.8, "root_cause_hypothesis": "x"}
    db, model = DB(), Model(data=data)
    first, second = ctx(4120, "ev-1", []), ctx(3987, "ev-9", [{"run": "RUN-1", "status": "FAILED"}])
    _, g1 = call(db, model, template=FAILURE_ANALYSIS, context=first, basis=failure_cache_basis(first))
    resp, g2 = call(db, model, template=FAILURE_ANALYSIS, context=second, basis=failure_cache_basis(second))
    assert model.calls == 1 and resp.cached and g2.cost_usd == 0.0
    # A different failure is not.
    third = ctx(4000, "ev-3", [])
    third["result"]["error_message"] = "3 serious violations"
    call(db, model, template=FAILURE_ANALYSIS, context=third, basis=failure_cache_basis(third))
    assert model.calls == 2


def _app_map():
    page = {"page_key": "P1", "route": "/", "url": "https://shop.test/", "title": "Home", "headings": [], "forms": [],
            "elements": [], "links": [], "page_kinds": ["home"]}
    return {"target": {"start_url": "https://shop.test/"}, "pages": [page], "journeys": [], "global_forms": []}


class GenModel(Model):
    """Answers every generation pass with 8 distinct tests."""

    def complete_json(self, system, user, image_png=None, max_tokens=0, **kw):
        self.calls += 1
        tests = [{"title": f"Pass {self.calls} test {i}", "objective": "o", "category": "functional", "priority": "P2",
                  "target_url": "https://shop.test/", "steps": [{"action": "goto", "value": "/"}],
                  "expected_result": "loads", "test_condition": "Verify page loads"} for i in range(8)]
        data = {"test_cases": tests}
        return LLMResponse(data=data, raw_text=json.dumps(data), provider="openai", model="gpt-4o-mini",
                           tokens_in=8000, tokens_out=6000)

    def is_available(self):
        return True


def _generate(monkeypatch, model, **kw):
    from app.services.generation import generator

    db = DB()
    monkeypatch.setattr(generator, "get_llm", lambda: model)
    monkeypatch.setattr("app.services.llm.records.get_llm", lambda: model)
    return generator.generate_tests(db, app_map=_app_map(), requirements=[], prior_failures=[], existing_titles=[],
                                    org_id=None, project_id=None, job_id=None, max_tests=40, has_credentials=False,
                                    include_baseline=False, **kw)


def test_ai_test_cap_stops_generation_passes(monkeypatch):
    model = GenModel()
    out = _generate(monkeypatch, model, max_ai_tests=10)
    ai = [c for c in out.candidates if c.origin == "ai_generated"]
    assert len(ai) == 10 and out.ai_test_cap_reached
    assert model.calls == 2  # the third pass was not requested
    assert any("AI test cap reached (10 per run)" in n for n in out.coverage_notes)


def test_spend_limit_stops_generation_with_a_note(monkeypatch):
    model = GenModel()
    out = _generate(monkeypatch, model, max_ai_tests=40, budget=SpendBudget(limit_usd=0.012))
    assert model.calls == 1 and out.budget_stop
    assert any("Generation stopped at pass 2/3" in n and "AI spend limit reached" in n for n in out.coverage_notes)


def test_report_states_the_limit_and_what_was_not_done():
    from app.services.reports.builder import budget_summary

    run = SimpleNamespace(config={"ai_budget": {"limit_usd": 0.25, "spent_usd": 0.2493}})
    stopped = [SimpleNamespace(purpose="failure_analysis"), SimpleNamespace(purpose="failure_analysis"),
               SimpleNamespace(purpose="run_analysis")]
    b = budget_summary(run, stopped)
    assert b["reached"] and b["stopped_calls"] == 3 and b["limit_usd"] == 0.25
    assert b["message"].startswith("AI spend limit reached ($0.25 per run): 3 AI call(s) were not made")
    assert "marked “needs review”" in b["message"] and "rule-based" in b["message"]
    assert not budget_summary(run, [])["reached"]


def test_ai_turned_off_on_purpose_makes_no_call_and_says_so(monkeypatch):
    from app.services.llm.budget import ai_enabled
    from app.services.reports.builder import budget_summary

    assert ai_enabled({}) and not ai_enabled({"ai_enabled": False}) and not ai_enabled({"ai_budget_usd_per_run": 0})
    model = GenModel()
    out = _generate(monkeypatch, model, budget=SpendBudget(limit_usd=0.25, disabled=True))
    assert model.calls == 0 and not out.llm_used and not out.budget_stop
    b = SpendBudget(limit_usd=0.0, disabled=True)
    assert b.as_dict()["disabled"] and not b.as_dict()["reached"] and b.as_dict()["message"] == "AI was turned off for this run"
    s = budget_summary(SimpleNamespace(config={"ai_budget": b.as_dict()}), [])
    assert s["disabled"] and not s["reached"] and s["message"].startswith("AI was turned off for this run")
    assert "spend limit" not in s["message"]
