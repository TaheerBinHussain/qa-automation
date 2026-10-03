"""LLM client for one OpenAI-compatible chat-completions provider (OpenAI GPT-4o mini by default).

Guardrails enforced here:
  * One provider, configured from the environment. The API key is never hard-coded, logged or stored: it is
    registered with the secret redaction registry so it cannot appear in logs, reports, evidence or AI context.
  * The model receives text (and optionally a screenshot) only: no tools, no shell, no network. It returns JSON,
    constrained by the stage's schema (structured outputs) and validated by the caller before anything is stored.
  * Retries with exponential backoff for transient errors; 429s wait for the provider's retry hint; a rate limiter
    shared by all workers keeps requests and tokens per minute under the configured budget.
  * No silent fallback: when a call still fails it raises LLMUnavailable, and the caller records the failure so the
    report shows it. There is no backup provider or model.
"""
from __future__ import annotations

import base64
import json
import logging
import random
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.core.config import settings
from app.core.redaction import redact_text, secret_registry

logger = logging.getLogger(__name__)


class LLMUnavailable(Exception):
    """No LLM is configured, or the provider failed after retries."""

    # Tokens billed by replies that were received but unusable (set when the provider was reached).
    tokens_in = tokens_out = tokens_cached = 0
    model = ""


class LLMQuotaExhausted(LLMUnavailable):
    """The provider's quota needs longer than we are willing to wait (daily limit, no credit)."""


# USD per 1M tokens (input, output). Estimates for cost logging; override or extend with LLM_PRICES.
DEFAULT_PRICES: dict[str, tuple[float, float]] = {
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1": (2.00, 8.00),
    "gpt-4.1-nano": (0.10, 0.40),
}


def prices() -> dict[str, tuple[float, float]]:
    table = dict(DEFAULT_PRICES)
    if settings.llm_prices:
        try:
            table.update({k: (float(v[0]), float(v[1])) for k, v in json.loads(settings.llm_prices).items()})
        except (ValueError, TypeError, IndexError):
            logger.warning("LLM_PRICES is not valid JSON of {model: [input, output]}; using built-in prices")
    return table


# OpenAI bills input tokens served from its automatic prompt cache at a discount (half price or better).
CACHED_INPUT_FACTOR = 0.5


def cost_usd(model: str, tokens_in: int, tokens_out: int, tokens_cached: int = 0) -> float | None:
    """Estimated cost; None when the model's price is unknown (never guessed). `tokens_cached` is the part of
    `tokens_in` the provider served from its prompt cache."""
    table = prices()
    base = model if model in table else next((k for k in sorted(table, key=len, reverse=True) if model.startswith(k)), None)
    if base is None:
        return None
    pin, pout = table[base]
    cached = min(max(0, tokens_cached), tokens_in)
    return round((tokens_in - cached + cached * CACHED_INPUT_FACTOR) / 1e6 * pin + tokens_out / 1e6 * pout, 6)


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
    cached: bool = False  # answered from our own prompt cache (no call made)
    tokens_cached: int = 0  # input tokens the provider served from its prompt cache (billed at a discount)

    @property
    def cost_usd(self) -> float | None:
        return 0.0 if self.cached else cost_usd(self.model, self.tokens_in, self.tokens_out, self.tokens_cached)


def shrink_image(png: bytes, max_px: int | None = None) -> tuple[bytes, str]:
    """Screenshot as sent to the model: the top of a tall page (at most twice as tall as wide), shrunk to fit
    max_px x max_px, as JPEG. Returns the original PNG if it cannot be decoded."""
    max_px = max_px or settings.llm_image_max_px
    try:
        from io import BytesIO

        from PIL import Image

        im = Image.open(BytesIO(png))
        im.load()
    except Exception:
        return png, "image/png"
    w, h = im.size
    if h > 2 * w:
        im = im.crop((0, 0, w, 2 * w))
    im.thumbnail((max_px, max_px))
    out = BytesIO()
    im.convert("RGB").save(out, "JPEG", quality=70, optimize=True)
    return out.getvalue(), "image/jpeg"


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
        if self.api_key:
            secret_registry.register(self.api_key)  # scrubbed from every log line, report and stored context
        self.model = settings.llm_model
        self.vision_model = settings.llm_vision_model
        self.stage = ""

    def __repr__(self) -> str:  # never show the key
        return f"LLMClient(provider={self.provider!r}, model={self.model!r}, stage={self.stage!r})"

    def for_task(self, task: str) -> "LLMClient":
        """Use the model configured for this pipeline stage (LLM_MODEL_<STAGE>, else LLM_MODEL)."""
        self.stage = task
        self.model = settings.llm_model_for(task)
        return self

    def is_available(self) -> bool:
        return self.provider != "heuristic" and bool(self.api_key) and bool(self.base_url)

    @property
    def supports_vision(self) -> bool:
        return self.is_available() and bool(self.vision_model)

    def complete_json(self, system: str, user: str, *, image_png: bytes | None = None, max_tokens: int = 4096,
                      temperature: float | None = None, schema: dict | None = None, schema_name: str = "output") -> LLMResponse:
        if not self.is_available():
            raise LLMUnavailable("No LLM provider configured (set OPENAI_API_KEY in .env)")

        # Defense in depth: redact again at the boundary even though callers already redact.
        system = redact_text(system)
        user = redact_text(user)
        model = self.vision_model if (image_png is not None and self.vision_model) else self.model
        if image_png is not None:
            img, mime = shrink_image(image_png)
            image_url: dict[str, Any] = {"url": f"data:{mime};base64," + base64.b64encode(img).decode()}
            if settings.llm_image_detail:
                image_url["detail"] = settings.llm_image_detail
            content: Any = [{"type": "text", "text": user}, {"type": "image_url", "image_url": image_url}]
        else:
            content = user
        messages = [{"role": "system", "content": system}, {"role": "user", "content": content}]
        prompt_est = _estimate_tokens(system, user, image_png is not None)
        room = settings.llm_context_window_tokens - prompt_est - 200
        if room < 400:
            raise LLMUnavailable(f"Prompt (~{prompt_est} tokens) does not fit the {settings.llm_context_window_tokens}-token "
                                 "context window")
        max_tokens = min(max_tokens, settings.llm_max_output_tokens, room)
        tok_key = "max_tokens"
        if schema is not None and settings.llm_structured_output == "json_schema":
            response_format: dict = {"type": "json_schema",
                                     "json_schema": {"name": re.sub(r"[^a-zA-Z0-9_-]", "_", schema_name)[:64],
                                                     "schema": schema, "strict": False}}
        else:
            response_format = {"type": "json_object"}
        body: dict[str, Any] = {"model": model, "messages": messages, tok_key: max_tokens, "response_format": response_format,
                                "temperature": settings.llm_temperature if temperature is None else temperature}
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        notes: list[str] = []

        last_error: Exception | None = None
        started = time.monotonic()
        attempt = 0
        rate_limited = 0
        # Tokens of replies that had to be asked again are billed too.
        used_in = used_out = used_cached = 0
        while attempt < settings.llm_max_retries:
            attempt += 1
            limiter().acquire(prompt_est + body[tok_key])
            try:
                with httpx.Client(timeout=settings.llm_timeout_seconds) as client:
                    resp = client.post(f"{self.base_url}/chat/completions", json=body, headers=headers)
                if resp.status_code == 429:
                    wait, too_long, detail = _retry_after(resp)
                    raise _RetryAfter(wait, 429, too_long, detail)
                if resp.status_code >= 500:
                    raise httpx.HTTPStatusError(f"transient {resp.status_code}", request=resp.request, response=resp)
                if resp.status_code == 400:
                    # Adapt only to what the provider names; any other 400 (e.g. context too long) is reported.
                    err = resp.text.lower()
                    if body["response_format"].get("type") == "json_schema" and ("json_schema" in err or "response_format" in err):
                        body["response_format"] = {"type": "json_object"}
                        notes.append("provider rejected the JSON schema; asked for a JSON object and validated it locally")
                    elif tok_key == "max_tokens" and "max_completion_tokens" in err:
                        tok_key = "max_completion_tokens"  # newer OpenAI models only accept this name
                        body[tok_key] = body.pop("max_tokens")
                    elif "temperature" in err and "temperature" in body:
                        body.pop("temperature")
                        notes.append("model does not accept a temperature; used its default")
                    else:
                        raise LLMUnavailable(f"LLM provider error 400: {redact_text(resp.text[:300])}")
                    last_error = LLMUnavailable(f"provider rejected a parameter: {redact_text(resp.text[:200])}")
                    attempt -= 1
                    continue
                if resp.status_code >= 400:
                    raise LLMUnavailable(f"LLM provider error {resp.status_code}: {redact_text(resp.text[:300])}")
                payload = resp.json()
                usage = payload.get("usage") or {}
                limiter().record(int(usage.get("total_tokens", 0)) - (prompt_est + body[tok_key]))
                choice = payload["choices"][0]
                text = choice["message"].get("content") or ""
                used_in += int(usage.get("prompt_tokens", 0))
                used_out += int(usage.get("completion_tokens", 0))
                used_cached += int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
                try:
                    data = _extract_json(text)
                except (ValueError, json.JSONDecodeError) as exc:
                    last_error = exc
                    if choice.get("finish_reason") == "length":
                        body[tok_key] = min(int(body[tok_key] * 1.5), max(400, room))
                    messages.append({"role": "assistant", "content": text[:4000]})
                    messages.append({"role": "user", "content": "Your previous reply was not a valid, complete JSON object. "
                                     "Reply again with ONLY the JSON object matching the requested schema; be concise."})
                    continue
                return LLMResponse(
                    data=data, raw_text=text, provider=self.provider, model=payload.get("model") or model,
                    tokens_in=used_in, tokens_out=used_out, tokens_cached=used_cached,
                    latency_ms=int((time.monotonic() - started) * 1000), attempts=attempt, notes=notes,
                )
            except _RetryAfter as ra:
                last_error = ra
                if ra.too_long:
                    raise LLMQuotaExhausted(f"{model}: provider quota exhausted ({ra.detail})") from None
                rate_limited += 1
                if rate_limited <= settings.llm_rate_limit_retries:
                    attempt -= 1  # rate limits are waited out, not counted as failures
                logger.info("LLM rate limited; waiting %.1fs", ra.seconds)
                time.sleep(ra.seconds)
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                last_error = exc
                time.sleep(min(2 ** attempt + random.random(), 20))  # exponential backoff with jitter
        exc = LLMUnavailable(f"LLM call failed after {attempt} attempts: {redact_text(str(last_error))}")
        exc.tokens_in, exc.tokens_out, exc.tokens_cached, exc.model = used_in, used_out, used_cached, model
        raise exc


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


# ---------------------------------------------------------------------------------------------------- rate limiter
class RateLimiter:
    """Requests and tokens per minute, in fixed one-minute windows. Shared by all workers through Redis when it is
    reachable, otherwise per process. A request waits for the next window instead of exceeding the budget."""

    def __init__(self, rpm: int, tpm: int, redis_client=None, clock=time.time, sleep=time.sleep) -> None:
        self.rpm, self.tpm = rpm, tpm
        self.redis = redis_client
        self.clock, self.sleep = clock, sleep
        self._lock = threading.Lock()
        self._local: dict[int, list[int]] = {}

    def _window(self) -> int:
        return int(self.clock() // 60)

    def _add(self, window: int, requests: int, tokens: int) -> tuple[int, int]:
        if self.redis is not None:
            try:
                pipe = self.redis.pipeline()
                pipe.incrby(f"llm:rl:{window}:req", requests)
                pipe.incrby(f"llm:rl:{window}:tok", tokens)
                pipe.expire(f"llm:rl:{window}:req", 120)
                pipe.expire(f"llm:rl:{window}:tok", 120)
                req, tok, *_ = pipe.execute()
                return int(req), int(tok)
            except Exception:  # Redis down: fall back to a per-process window rather than not limiting at all
                self.redis = None
        with self._lock:
            cur = self._local.setdefault(window, [0, 0])
            cur[0] += requests
            cur[1] += tokens
            for w in [w for w in self._local if w < window - 1]:
                del self._local[w]
            return cur[0], cur[1]

    def acquire(self, tokens: int) -> None:
        if self.rpm <= 0 and self.tpm <= 0:
            return
        while True:
            window = self._window()
            req, tok = self._add(window, 1, tokens)
            over = (self.rpm > 0 and req > self.rpm) or (self.tpm > 0 and tok > self.tpm and tok != tokens)
            if not over:
                return
            self._add(window, -1, -tokens)  # give the reservation back and wait for the next window
            wait = 60 - (self.clock() % 60) + 0.2
            logger.info("LLM rate limiter: waiting %.1fs (budget %s req / %s tokens per minute)", wait, self.rpm, self.tpm)
            self.sleep(wait)

    def record(self, correction: int) -> None:
        """Adjust the window by the difference between estimated and actual tokens."""
        if correction and self.tpm > 0:
            self._add(self._window(), 0, correction)


_limiter: RateLimiter | None = None
_limiter_lock = threading.Lock()


def limiter() -> RateLimiter:
    global _limiter
    with _limiter_lock:
        if _limiter is None:
            client = None
            if settings.llm_requests_per_minute > 0 or settings.llm_tokens_per_minute > 0:
                try:
                    import redis

                    client = redis.Redis.from_url(settings.redis_url, socket_connect_timeout=1, socket_timeout=1)
                    client.ping()
                except Exception:
                    client = None
            _limiter = RateLimiter(settings.llm_requests_per_minute, settings.llm_tokens_per_minute, client)
        return _limiter


def get_llm() -> LLMClient:
    return LLMClient()


def cap(items, n: int):
    """Slice a list/string for the prompt only in compact mode (small free-tier quotas); otherwise keep everything."""
    return items[:n] if settings.llm_compact_context else items
