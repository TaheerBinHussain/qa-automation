"""Run an LLM call with full reproducibility + usage recording.

Each call produces an `ai_generations` row holding the prompt version/hash, model, a hash of
the (redacted) context and object-storage copies of the exact context sent and raw output received.
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from pydantic import ValidationError

from sqlalchemy.orm import Session

from app.core.redaction import Pseudonymizer, redact_obj, redact_text
from app.core.config import settings
from app.models import AIGeneration, LLMCacheEntry
from app.models.enums import UsageKind
from app.services.llm.budget import SKIPPED, BudgetExceeded, SpendBudget
from app.services.llm.client import LLMClient, LLMResponse, LLMUnavailable, cost_usd, get_llm
from app.services.llm.prompts import PromptTemplate
from app.services.storage import get_storage
from app.services.usage import record_usage

logger = logging.getLogger(__name__)


def _dump(obj: Any) -> str:
    return json.dumps(obj, indent=1, default=str, ensure_ascii=False)


def _cache_key(model: str, template: PromptTemplate, user_prompt: str, image_png: bytes | None, max_tokens: int,
               cache_basis: Any = None) -> str:
    """Identical prompts share an answer. A caller may give a `cache_basis` instead: the stable facts the answer depends on,
    leaving out what changes on every run (durations, timestamps, screenshots, run ids) so a repeat costs nothing."""
    if cache_basis is not None:
        body = ["basis", _dump(redact_obj(cache_basis))]
    else:
        body = [hashlib.sha256(image_png).hexdigest() if image_png else "", user_prompt]
    basis = json.dumps([model, template.name, template.version, template.hash, settings.llm_structured_output, max_tokens,
                        *body])
    return hashlib.sha256(basis.encode()).hexdigest()


def _validated(template: PromptTemplate, data: dict) -> tuple[dict | None, str]:
    """(validated data, error). Without a schema the caller validates."""
    if template.schema is None:
        return data, ""
    try:
        return template.schema.model_validate(data).model_dump(), ""
    except ValidationError as exc:
        return None, "; ".join(f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in exc.errors()[:8])


def run_llm(
    db: Session,
    *,
    template: PromptTemplate,
    context: dict[str, Any],
    org_id: str | None,
    project_id: str | None,
    job_id: str | None = None,
    run_id: str | None = None,
    extra_secrets: list[str] | None = None,
    image_png: bytes | None = None,
    max_tokens: int = 4096,
    llm: LLMClient | None = None,
    budget: SpendBudget | None = None,
    cache_basis: Any = None,
    use_cache: bool = True,
) -> tuple[LLMResponse, AIGeneration]:
    """Returns (response with schema-validated data, generation record).

    Identical prompts (or identical `cache_basis`) are answered from the cache for free. A paid call is only made when
    its worst-case cost fits the `budget`; otherwise BudgetExceeded is raised and the record is stored as skipped.
    A schema mismatch gets one repair request. Any failure raises LLMUnavailable after the generation record is stored
    as failed, so reports can show it (no silent fallback)."""
    llm = llm or get_llm()
    if hasattr(llm, "for_task"):
        llm = llm.for_task(template.name)
    # Secrets are removed for good; personal data is replaced by placeholders that are restored in the answer.
    pseudo = Pseudonymizer()
    safe_context = pseudo.apply(redact_obj(context, extra_secrets=extra_secrets or []))
    user_prompt = _dump(safe_context)
    context_hash = hashlib.sha256(user_prompt.encode()).hexdigest()
    storage = get_storage()
    model = llm.vision_model if (image_png is not None and getattr(llm, "vision_model", "")) else llm.model

    gen = AIGeneration(
        org_id=org_id, project_id=project_id, purpose=template.name, provider=llm.provider, model=model,
        prompt_version=template.version, prompt_hash=template.hash, context_hash=context_hash, job_id=job_id, run_id=run_id,
    )
    db.add(gen)
    db.flush()
    prefix = f"projects/{project_id or 'global'}/ai/{gen.id}"
    try:
        gen.context_key = storage.put(f"{prefix}/context.json", _dump(
            {"prompt_version": template.version, "system": template.system, "user": safe_context}).encode(),
            "application/json").key
    except Exception as exc:  # storage outage must not block analysis; record it
        logger.warning("could not persist AI context: %s", exc)

    key = _cache_key(model, template, user_prompt, image_png, max_tokens, cache_basis)
    if settings.llm_cache_enabled and use_cache:
        hit = db.get(LLMCacheEntry, key)
        if hit is not None and hit.created_at >= datetime.now(timezone.utc) - timedelta(hours=settings.llm_cache_ttl_hours):
            hit.hits += 1
            gen.cached, gen.status, gen.cost_usd, gen.attempts = True, "succeeded", 0.0, 0
            gen.output_key = ""
            db.flush()
            return LLMResponse(data=pseudo.restore(hit.data), raw_text=hit.raw_text, provider=llm.provider, model=hit.model,
                               cached=True, notes=["answered from the prompt cache"]), gen

    from app.services.jobs import heartbeat

    heartbeat(job_id)
    schema = template.schema.model_json_schema() if template.schema is not None else None
    prompt_chars = len(template.system) + len(user_prompt) + len(json.dumps(schema) if schema else "")
    out_allowance = min(max_tokens, settings.llm_max_output_tokens)

    def _allowed() -> None:
        if budget is not None:
            try:
                budget.check(model, template.name, prompt_chars, out_allowance, image_png is not None)
            except BudgetExceeded as exc:
                gen.status, gen.error, gen.cost_usd, gen.attempts = SKIPPED, str(exc)[:2000], 0.0, 0
                db.flush()
                raise

    _allowed()
    try:
        resp = llm.complete_json(template.system, user_prompt, image_png=image_png, max_tokens=max_tokens,
                                 schema=schema, schema_name=template.name)
        data, problem = _validated(template, resp.data)
        if data is None:
            # One repair round: show the model exactly what did not match.
            if budget is not None:
                budget.add(resp.cost_usd)
                try:
                    _allowed()
                except BudgetExceeded:
                    # The first reply was paid for: keep its tokens on the record.
                    gen.tokens_in, gen.tokens_out, gen.cost_usd = resp.tokens_in, resp.tokens_out, resp.cost_usd
                    gen.schema_valid = False
                    db.flush()
                    raise
                budget.add(-(resp.cost_usd or 0.0))  # counted once, below, with the repair's tokens
            repair = llm.complete_json(template.system, user_prompt + "\n\nYour previous answer did not match the required "
                                       f"schema ({problem}). Previous answer:\n{resp.raw_text[:6000]}\n"
                                       "Reply with the corrected JSON object only.",
                                       image_png=image_png, max_tokens=max_tokens, schema=schema, schema_name=template.name)
            data, problem2 = _validated(template, repair.data)
            repair.tokens_in += resp.tokens_in
            repair.tokens_out += resp.tokens_out
            repair.attempts += resp.attempts
            repair.notes = resp.notes + ["schema repair: " + problem[:300]] + repair.notes
            resp = repair
            if data is None:
                gen.schema_valid = False
                raise LLMUnavailable(f"output did not match the {template.schema.__name__} schema after one repair: {problem2[:300]}")
        resp.data = data
    except BudgetExceeded:
        raise
    except LLMUnavailable as exc:
        gen.status = "failed"
        gen.error = redact_text(str(exc))[:2000]
        if exc.tokens_in or exc.tokens_out:  # replies were billed even though none was usable
            gen.tokens_in, gen.tokens_out = exc.tokens_in, exc.tokens_out
            gen.cost_usd = cost_usd(exc.model or model, exc.tokens_in, exc.tokens_out, exc.tokens_cached)
            if budget is not None:
                budget.add(gen.cost_usd)
        db.flush()
        raise

    heartbeat(job_id)
    resp.data = pseudo.restore(resp.data)
    gen.model = (resp.model or model)[:120]
    gen.provider = (resp.provider or "")[:40]
    gen.tokens_in, gen.tokens_out, gen.latency_ms = resp.tokens_in, resp.tokens_out, resp.latency_ms
    gen.attempts, gen.cost_usd = resp.attempts, resp.cost_usd
    if budget is not None:
        budget.add(resp.cost_usd)
    if resp.tokens_cached:
        gen.output_summary = {**(gen.output_summary or {}), "provider_cached_tokens": resp.tokens_cached}
    if resp.notes:
        gen.output_summary = {**(gen.output_summary or {}), "notes": [redact_text(n)[:300] for n in resp.notes]}
    try:
        gen.output_key = storage.put(f"{prefix}/output.json", resp.raw_text.encode(), "application/json").key
    except Exception as exc:
        logger.warning("could not persist AI output: %s", exc)
    if settings.llm_cache_enabled and use_cache:
        db.merge(LLMCacheEntry(key=key, purpose=template.name, model=gen.model, data=pseudo.apply(resp.data),
                               raw_text=resp.raw_text, tokens_in=resp.tokens_in, tokens_out=resp.tokens_out, hits=0,
                               created_at=datetime.now(timezone.utc)))
    if org_id:
        record_usage(db, org_id, UsageKind.AI_TOKENS.value, resp.tokens_in + resp.tokens_out, project_id=project_id,
                     run_id=run_id, meta={"purpose": template.name, "model": resp.model, "cost_usd": resp.cost_usd})
        record_usage(db, org_id, UsageKind.AI_CALLS.value, 1, project_id=project_id, run_id=run_id,
                     meta={"purpose": template.name})
    db.flush()
    return resp, gen


def heuristic_record(db: Session, *, purpose: str, version: str, org_id: str | None, project_id: str | None,
                     context_summary: dict, job_id: str | None = None, note: str = "") -> AIGeneration:
    """Record a deterministic (non-LLM) generation so the audit trail is uniform."""
    payload = _dump(context_summary)
    gen = AIGeneration(
        org_id=org_id, project_id=project_id, purpose=purpose, provider="heuristic", model="rule-engine",
        prompt_version=version, prompt_hash=hashlib.sha256(version.encode()).hexdigest(),
        context_hash=hashlib.sha256(payload.encode()).hexdigest(), job_id=job_id, status="succeeded",
        error=note[:2000],
    )
    db.add(gen)
    db.flush()
    return gen
