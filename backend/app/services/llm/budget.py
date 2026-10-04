"""AI spending limits per run.

A run's AI spend is everything the report's "AI usage" section lists for it: the analysis calls of the run itself plus the
generation job(s) that produced its tests, the first time those tests run. The project setting `ai_budget_usd_per_run`
(default $0.25) caps it. Before every paid call the worst-case cost (prompt tokens + the full output allowance) is
compared with what is left; a call that might cross the limit is not made. Cache hits are free and always allowed.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.services.llm.client import LLMUnavailable, prices

DEFAULT_BUDGET_USD = 0.25
DEFAULT_MAX_AI_TESTS = 30
SKIPPED = "skipped_budget"  # AIGeneration.status of a call the budget did not allow


class BudgetExceeded(LLMUnavailable):
    """The next call could cross the run's AI spend limit; it was not sent."""


def budget_limit(project_settings: dict | None) -> float:
    raw = (project_settings or {}).get("ai_budget_usd_per_run")
    try:
        return max(0.0, float(raw)) if raw not in (None, "") else DEFAULT_BUDGET_USD
    except (TypeError, ValueError):
        return DEFAULT_BUDGET_USD


def ai_enabled(project_settings: dict | None) -> bool:
    """AI is turned off on purpose by the project switch, or by a $0 spend limit."""
    s = project_settings or {}
    return s.get("ai_enabled", True) is not False and budget_limit(s) > 0


def max_ai_tests(project_settings: dict | None) -> int:
    raw = (project_settings or {}).get("max_ai_tests_per_run")
    try:
        return max(0, int(raw)) if raw not in (None, "") else DEFAULT_MAX_AI_TESTS
    except (TypeError, ValueError):
        return DEFAULT_MAX_AI_TESTS


def _price(model: str) -> tuple[float, float] | None:
    table = prices()
    base = model if model in table else next((k for k in sorted(table, key=len, reverse=True) if model.startswith(k)), None)
    return table[base] if base else None


def worst_case_cost(model: str, prompt_chars: int, max_tokens: int, has_image: bool = False) -> float | None:
    """Upper bound of one call: ~3 characters per token for JSON prompts, an image allowance (a low-detail image is
    ~2.8k tokens on gpt-4o-mini), all output tokens used."""
    p = _price(model)
    if p is None:
        return None
    tokens_in = prompt_chars // 3 + (3000 if has_image else 0)
    return tokens_in / 1e6 * p[0] + max_tokens / 1e6 * p[1]


@dataclass
class SpendBudget:
    limit_usd: float
    spent_usd: float = 0.0  # already spent in this scope (earlier calls, earlier attempts of the job)
    scope: str = "run"
    calls_stopped: int = 0
    stopped_stages: set[str] = field(default_factory=set)
    disabled: bool = False  # AI turned off on purpose: no call is attempted at all

    @property
    def remaining_usd(self) -> float:
        return max(0.0, self.limit_usd - self.spent_usd)

    @property
    def reached(self) -> bool:
        return self.calls_stopped > 0

    def message(self) -> str:
        if self.disabled:
            return "AI was turned off for this run"
        return (f"AI spend limit of ${self.limit_usd:.2f} per run reached (${self.spent_usd:.4f} spent): "
                f"{self.calls_stopped} AI call(s) were not made")

    def check(self, model: str, stage: str, prompt_chars: int, max_tokens: int, has_image: bool = False) -> None:
        if self.disabled:
            raise BudgetExceeded("AI was turned off for this run")
        estimate = worst_case_cost(model, prompt_chars, max_tokens, has_image)
        if estimate is None:
            self._stop(stage)
            raise BudgetExceeded(f"no price is configured for model '{model}', so the AI spend limit cannot be enforced; "
                                 "add it to LLM_PRICES")
        if estimate > self.remaining_usd:
            self._stop(stage)
            raise BudgetExceeded(f"AI spend limit reached: ${self.spent_usd:.4f} of ${self.limit_usd:.2f} per run spent; "
                                 f"the next {stage.replace('_', ' ')} call could cost up to ${estimate:.4f}, so it was not made")

    def add(self, cost: float | None) -> None:
        self.spent_usd += cost or 0.0

    def _stop(self, stage: str) -> None:
        self.calls_stopped += 1
        self.stopped_stages.add(stage)

    def as_dict(self) -> dict:
        return {"limit_usd": self.limit_usd, "spent_usd": round(self.spent_usd, 6), "scope": self.scope,
                "calls_stopped": self.calls_stopped, "stages_stopped": sorted(self.stopped_stages),
                "reached": self.reached and not self.disabled, "disabled": self.disabled,
                "message": self.message() if (self.reached or self.disabled) else ""}


def _spent(db: Session, *conditions) -> float:
    from app.models import AIGeneration

    return float(db.scalar(select(func.coalesce(func.sum(AIGeneration.cost_usd), 0.0)).where(*conditions)) or 0.0)


def generation_budget(db: Session, project, job_id: str) -> SpendBudget:
    """A generation job: its own calls so far (a retried job does not start from zero)."""
    from app.models import AIGeneration

    return SpendBudget(limit_usd=budget_limit(project.settings), scope="generation",
                       spent_usd=_spent(db, AIGeneration.job_id == job_id), disabled=not ai_enabled(project.settings))


def run_budget(db: Session, project, run) -> SpendBudget:
    """A test run: its own analysis calls plus the generation jobs that produced its tests, unless an earlier run
    already executed tests from those jobs (generation is paid once, by the first run that uses it)."""
    from app.models import AIGeneration, TestCase, TestResult, TestRun

    gen_ids = set(db.scalars(select(TestCase.generation_id).join(TestResult, TestResult.test_case_id == TestCase.id)
                             .where(TestResult.run_id == run.id, TestCase.generation_id.is_not(None))))
    jobs = set(db.scalars(select(AIGeneration.job_id).where(AIGeneration.id.in_(gen_ids or {""}),
                                                            AIGeneration.job_id.is_not(None))))
    unpaid = set()
    for job in jobs:
        job_gens = select(AIGeneration.id).where(AIGeneration.job_id == job)
        earlier = db.scalar(select(func.count()).select_from(TestResult)
                            .join(TestCase, TestResult.test_case_id == TestCase.id)
                            .join(TestRun, TestResult.run_id == TestRun.id)
                            .where(TestCase.generation_id.in_(job_gens), TestRun.id != run.id,
                                   TestRun.created_at < run.created_at))
        if not earlier:
            unpaid.add(job)
    spent = _spent(db, AIGeneration.run_id == run.id)
    if unpaid:
        spent += _spent(db, AIGeneration.job_id.in_(unpaid), AIGeneration.run_id.is_(None))
    return SpendBudget(limit_usd=budget_limit(project.settings), scope="run", spent_usd=spent,
                       disabled=not ai_enabled(project.settings))
