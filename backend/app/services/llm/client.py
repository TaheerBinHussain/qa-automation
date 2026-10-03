"""LLM client for any OpenAI-compatible chat-completions API (OpenAI GPT-4o mini by default).

Guardrails enforced here:
  * The model receives text (and optionally a screenshot) only. It is never given
    tools, shell access or network access; it can only return JSON.
  * Every response must be a JSON object; callers validate it with a Pydantic schema
    before anything is stored.
  * All prompt content is passed through secret/PII redaction before leaving the system.
"""
from __future__ import annotations

import base64
import json
import logging
import random
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.core.config import settings
from app.core.redaction import redact_text

logger = logging.getLogger(__name__)


class LLMUnavailable(Exception):
    """Raised when no LLM is configured or the provider fails after retries."""


class LLMQuotaExhausted(LLMUnavailable):
    """The provider's quota needs longer than we are willing to wait (e.g. a daily token limit)."""


@dataclass
class LLMResponse:
    data: dict[str, Any]
    raw_text: str
    provider: str
    model: str
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0
    attempts: int = 1
    notes: list[str] = field(default_factory=list)


def _extract_json(text: str) -> dict[str, Any]:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise
        data = json.loads(text[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("LLM output is not a JSON object")
    return data


class LLMClient:
    def __init__(self) -> None:
        self.provider = settings.llm_provider
        self.base_url = settings.llm_base_url.rstrip("/")
        self.api_key = settings.effective_llm_api_key
        self.model = settings.llm_model
        self.tpm = settings.llm_tokens_per_minute
        self.is_fallback = False
        self.vision_model = settings.llm_vision_model

    def for_task(self, task: str) -> "LLMClient":
        """Route analysis work to its own model so each task draws on a separate quota."""
        if task in ("failure_analysis", "run_analysis") and settings.llm_analysis_model:
            self.model = settings.llm_analysis_model
        return self

    def fallback(self) -> "LLMClient | None":
        if not (settings.llm_fallback_base_url and settings.llm_fallback_api_key and settings.llm_fallback_model):
            return None
        fb = LLMClient()
        host = re.sub(r"^https?://([^/:]+).*", r"\1", settings.llm_fallback_base_url)
        name = "gemini" if "googleapis" in host else host.split(".")[-2] if host.count(".") >= 1 else host
        fb.provider = f"fallback:{name}"[:40]
        fb.base_url = settings.llm_fallback_base_url.rstrip("/")
        fb.api_key = settings.llm_fallback_api_key
        fb.model = settings.llm_fallback_model
        fb.vision_model = settings.llm_fallback_model
        fb.tpm = settings.llm_fallback_tokens_per_minute
        fb.is_fallback = True
        return fb

    def is_available(self) -> bool:
        return self.provider != "heuristic" and bool(self.api_key) and bool(self.base_url)

    @property
    def supports_vision(self) -> bool:
        return self.is_available() and bool(self.vision_model)

    def complete_json(self, system: str, user: str, *, image_png: bytes | None = None, max_tokens: int = 4096,
                      temperature: float | None = None) -> LLMResponse:
        try:
            return self._complete_json(system, user, image_png=image_png, max_tokens=max_tokens, temperature=temperature)
        except LLMUnavailable as primary_error:
            fb = None if self.is_fallback else self.fallback()
            if fb is None:
                raise
            logger.warning("primary LLM unavailable (%s); using fallback provider %s", str(primary_error)[:120], fb.provider)
            try:
                resp = fb._complete_json(system, user, image_png=image_png, max_tokens=max_tokens, temperature=temperature)
            except LLMUnavailable as exc:
                raise LLMUnavailable(f"primary: {primary_error}; fallback: {exc}") from exc
            resp.notes.append(f"fallback after: {str(primary_error)[:200]}")
            return resp

    def _complete_json(
        self,
        system: str,
        user: str,
        *,
        image_png: bytes | None = None,
        max_tokens: int = 4096,
        temperature: float | None = None,
    ) -> LLMResponse:
        if not self.is_available():
            raise LLMUnavailable("No LLM provider configured (set OPENAI_API_KEY or LLM_API_KEY)")

        # Defense in depth: redact again at the boundary even though callers already redact.
        system = redact_text(system)
        user = redact_text(user)
        model = self.model
        if image_png is not None and self.vision_model:
            model = self.vision_model
            content: Any = [
                {"type": "text", "text": user},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(image_png).decode()}},
            ]
        else:
            content = user

        messages = [{"role": "system", "content": system}, {"role": "user", "content": content}]
        # Fit the request into the model's limits: the per-minute budget on free tiers (which counts max_tokens too),
        # otherwise the context window. The answer can never exceed the model's output limit.
        tpm = self.tpm
        prompt_est = _estimate_tokens(system, user, image_png is not None)
        max_tokens = min(max_tokens, settings.llm_max_output_tokens)
        if tpm > 0:
            room = tpm - prompt_est - 200
            if room < 400:
                raise LLMUnavailable(f"Prompt (~{prompt_est} tokens) does not fit the {tpm} tokens/minute limit")
        else:
            room = settings.llm_context_window_tokens - prompt_est - 200
            if room < 400:
                raise LLMUnavailable(f"Prompt (~{prompt_est} tokens) does not fit the "
                                     f"{settings.llm_context_window_tokens}-token context window")
        max_tokens = min(max_tokens, room)
        output_cap = max_tokens if tpm > 0 else min(settings.llm_max_output_tokens, room)
        tok_key = "max_tokens"
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": settings.llm_temperature if temperature is None else temperature,
            tok_key: max_tokens,
            "response_format": {"type": "json_object"},
        }
        if model.startswith("openai/gpt-oss"):
            # Reasoning models spend output tokens on hidden reasoning; keep it short so the JSON fits.
            body["reasoning_effort"] = "low"
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

        last_error: Exception | None = None
        started = time.monotonic()
        attempt = 0
        rate_limited = 0
        while attempt < settings.llm_max_retries:
            attempt += 1
            _throttle(model, prompt_est + body[tok_key], tpm)
            try:
                with httpx.Client(timeout=settings.llm_timeout_seconds) as client:
                    resp = client.post(f"{self.base_url}/chat/completions", json=body, headers=headers)
                if resp.status_code == 429:
                    wait, too_long, detail = _retry_after(resp)
                    raise _RetryAfter(wait, 429, too_long, detail)
                if resp.status_code >= 500:
                    raise httpx.HTTPStatusError(f"transient {resp.status_code}", request=resp.request, response=resp)
                if resp.status_code == 413:
                    # "Limit X, Requested Y": shrink the output budget and retry.
                    m = re.search(r"Limit (\d+), Requested (\d+)", resp.text)
                    if m and body[tok_key] - (int(m.group(2)) - int(m.group(1))) - 100 >= 400:
                        body[tok_key] -= int(m.group(2)) - int(m.group(1)) + 100
                        last_error = LLMUnavailable("request too large; reduced max_tokens")
                        continue
                if resp.status_code == 400:
                    # Some models reject an optional parameter; drop only the one the provider names and retry.
                    # Any other 400 (e.g. context_length_exceeded) is reported, never silently degraded.
                    err = resp.text.lower()
                    if "reasoning_effort" in body and "reasoning_effort" in err:
                        body.pop("reasoning_effort")
                    elif "response_format" in body and ("response_format" in err or "json_object" in err):
                        body.pop("response_format")
                    elif tok_key == "max_tokens" and "max_completion_tokens" in err:
                        # Newer OpenAI models only accept max_completion_tokens.
                        tok_key = "max_completion_tokens"
                        body[tok_key] = body.pop("max_tokens")
                    elif image_png is not None and "image" in err:
                        logger.warning("provider rejected the screenshot; analysing without it on %s", self.model)
                        return self._complete_json(system, user, image_png=None, max_tokens=max_tokens, temperature=temperature)
                    else:
                        raise LLMUnavailable(f"LLM provider error 400: {redact_text(resp.text[:300])}")
                    last_error = LLMUnavailable(f"provider rejected an optional parameter: {redact_text(resp.text[:200])}")
                    continue
                if resp.status_code >= 400:
                    raise LLMUnavailable(f"LLM provider error {resp.status_code}: {redact_text(resp.text[:300])}")
                payload = resp.json()
                _record_usage(model, int((payload.get("usage") or {}).get("total_tokens", 0)))
                choice = payload["choices"][0]
                text = choice["message"].get("content") or ""
                try:
                    data = _extract_json(text)
                except (ValueError, json.JSONDecodeError) as exc:
                    last_error = exc
                    if choice.get("finish_reason") == "length":
                        body[tok_key] = min(int(body[tok_key] * 1.5), max(400, output_cap))
                    messages.append({"role": "assistant", "content": text[:4000]})
                    messages.append({"role": "user", "content": "Your previous reply was not a valid, complete JSON object. "
                                     "Reply again with ONLY the JSON object matching the requested schema; be concise."})
                    continue
                usage = payload.get("usage") or {}
                return LLMResponse(
                    data=data, raw_text=text, provider=self.provider, model=payload.get("model") or model,
                    tokens_in=int(usage.get("prompt_tokens", 0)), tokens_out=int(usage.get("completion_tokens", 0)),
                    latency_ms=int((time.monotonic() - started) * 1000), attempts=attempt,
                )
            except _RetryAfter as ra:
                last_error = ra
                if ra.too_long:
                    if image_png is not None and model != self.model:
                        # Vision model out of quota: analyse without the screenshot using the main model.
                        logger.warning("vision model quota exhausted; retrying without screenshot on %s", self.model)
                        return self._complete_json(system, user, image_png=None, max_tokens=max_tokens, temperature=temperature)
                    raise LLMQuotaExhausted(f"{model}: provider quota exhausted ({ra.detail}); falling back") from None
                rate_limited += 1
                if rate_limited <= settings.llm_rate_limit_retries:
                    attempt -= 1  # rate limits are waited out, not counted as failures
                logger.info("LLM rate limited; waiting %.1fs", ra.seconds)
                time.sleep(ra.seconds)
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                last_error = exc
                time.sleep(min(2 ** attempt + random.random(), 20))
        raise LLMUnavailable(f"LLM call failed after {attempt} attempts: {last_error}")


class _RetryAfter(Exception):
    def __init__(self, seconds: float, status: int, too_long: bool = False, detail: str = "") -> None:
        super().__init__(f"rate limited ({status}), retry after {seconds:.1f}s")
        self.seconds = seconds
        self.too_long = too_long
        self.detail = detail


def _estimate_tokens(system: str, user: str, has_image: bool) -> int:
    # Conservative (~3.2 chars/token for JSON-heavy text) so requests stay under the limit.
    return int((len(system) + len(user)) / 3.2) + (1100 if has_image else 0) + 50


def _retry_after(resp: httpx.Response) -> tuple[float, bool, str]:
    """(seconds to wait, whether that exceeds our patience, short reason). Daily limits are never waited out."""
    text = resp.text
    daily = bool(re.search(r"per day|\(TPD\)|\(RPD\)", text))
    # OpenAI returns 429 "insufficient_quota" when the account has no credit left: waiting never helps.
    billing = bool(re.search(r"insufficient_quota|exceeded your current quota", text))
    raw = 0.0
    header = resp.headers.get("retry-after")
    if header:
        try:
            raw = float(header)
        except ValueError:
            raw = 0.0
    m = re.search(r"try again in (?:(\d+)h)?(?:(\d+)m)?([\d.]+)(ms|s)", text)
    if m:
        secs = float(m.group(3)) / (1000 if m.group(4) == "ms" else 1) + 60 * int(m.group(2) or 0) + 3600 * int(m.group(1) or 0)
        raw = max(raw, secs)
    too_long = daily or billing or raw > settings.llm_rate_limit_wait_max_seconds
    detail = ("account out of credit (insufficient_quota): add billing credit to the API account" if billing
              else "daily limit reached" if daily else f"retry after {raw:.0f}s")
    return _retry_after_seconds(resp), too_long, detail


def _retry_after_seconds(resp: httpx.Response) -> float:
    header = resp.headers.get("retry-after")
    wait = 0.0
    if header:
        try:
            wait = float(header)
        except ValueError:
            wait = 0.0
    m = re.search(r"try again in (?:(\d+)h)?(?:(\d+)m)?([\d.]+)(ms|s)", resp.text)
    if m:
        secs = float(m.group(3)) / (1000 if m.group(4) == "ms" else 1) + 60 * int(m.group(2) or 0) + 3600 * int(m.group(1) or 0)
        wait = max(wait, secs)
    if wait <= 0:
        wait = 10.0
    return min(wait + 0.5 + random.random(), settings.llm_rate_limit_wait_max_seconds)


# In-process sliding window of tokens used per model, so bursts stay within the per-minute quota.
_usage_lock = threading.Lock()
_usage: dict[str, deque] = {}


def _record_usage(model: str, tokens: int) -> None:
    with _usage_lock:
        _usage.setdefault(model, deque()).append((time.monotonic(), tokens))


def _throttle(model: str, needed: int, tpm: int) -> None:
    if tpm <= 0:
        return
    while True:
        with _usage_lock:
            window = _usage.setdefault(model, deque())
            now = time.monotonic()
            while window and now - window[0][0] > 60:
                window.popleft()
            used = sum(t for _, t in window)
            if used + needed <= tpm or not window:
                return
            wait = 60 - (now - window[0][0]) + 0.5
        logger.info("LLM throttle: waiting %.1fs to stay under %s tokens/minute", wait, tpm)
        time.sleep(max(0.5, wait))


def get_llm() -> LLMClient:
    return LLMClient()


def cap(items, n: int):
    """Slice a list/string for the prompt only in compact mode (small free-tier quotas); otherwise keep everything."""
    return items[:n] if settings.llm_compact_context else items
