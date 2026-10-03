"""Run an LLM call with full reproducibility + usage recording.

Each call produces an `ai_generations` row holding the prompt version/hash, model, a hash of
the (redacted) context and object-storage copies of the exact context sent and raw output received.
"""
from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

from sqlalchemy.orm import Session

from app.core.redaction import Pseudonymizer, redact_obj, redact_text
from app.models import AIGeneration
from app.models.enums import UsageKind
from app.services.llm.client import LLMClient, LLMResponse, LLMUnavailable, get_llm
from app.services.llm.prompts import PromptTemplate
from app.services.storage import get_storage
from app.services.usage import record_usage

logger = logging.getLogger(__name__)


def _dump(obj: Any) -> str:
    return json.dumps(obj, indent=1, default=str, ensure_ascii=False)


def run_llm(
    db: Session,
    *,
    template: PromptTemplate,
    context: dict[str, Any],
    org_id: str | None,
    project_id: str | None,
    job_id: str | None = None,
    extra_secrets: list[str] | None = None,
    image_png: bytes | None = None,
    max_tokens: int = 4096,
    llm: LLMClient | None = None,
) -> tuple[LLMResponse, AIGeneration]:
    """Returns (response, generation-record). Raises LLMUnavailable (record is still stored as failed)."""
    llm = llm or get_llm()
    if hasattr(llm, "for_task"):
        llm = llm.for_task(template.name)
    # Secrets are removed for good; personal data is replaced by placeholders that are restored in the answer.
    pseudo = Pseudonymizer()
    safe_context = pseudo.apply(redact_obj(context, extra_secrets=extra_secrets or []))
    user_prompt = _dump(safe_context)
    context_hash = hashlib.sha256(user_prompt.encode()).hexdigest()
    storage = get_storage()

    gen = AIGeneration(
        org_id=org_id, project_id=project_id, purpose=template.name, provider=llm.provider,
        model=llm.vision_model if (image_png is not None and llm.vision_model) else llm.model,
        prompt_version=template.version, prompt_hash=template.hash, context_hash=context_hash, job_id=job_id,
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

    from app.services.jobs import heartbeat

    heartbeat(job_id)
    try:
        resp = llm.complete_json(template.system, user_prompt, image_png=image_png, max_tokens=max_tokens)
    except LLMUnavailable as exc:
        gen.status = "failed"
        gen.error = redact_text(str(exc))[:2000]
        db.flush()
        raise

    heartbeat(job_id)
    resp.data = pseudo.restore(resp.data)
    gen.model = (resp.model or "")[:120]
    gen.provider = (resp.provider or "")[:40]
    gen.tokens_in, gen.tokens_out, gen.latency_ms = resp.tokens_in, resp.tokens_out, resp.latency_ms
    try:
        gen.output_key = storage.put(f"{prefix}/output.json", resp.raw_text.encode(), "application/json").key
    except Exception as exc:
        logger.warning("could not persist AI output: %s", exc)
    if org_id:
        record_usage(db, org_id, UsageKind.AI_TOKENS.value, resp.tokens_in + resp.tokens_out, project_id=project_id,
                     meta={"purpose": template.name, "model": resp.model})
        record_usage(db, org_id, UsageKind.AI_CALLS.value, 1, project_id=project_id, meta={"purpose": template.name})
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
