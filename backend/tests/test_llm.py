import json

import httpx
import pytest

from app.services.analysis.analyzer import no_fix_claims
from app.services.llm import client as llm_client
from app.services.llm.client import LLMClient, LLMUnavailable


def _client_with(handler, monkeypatch) -> LLMClient:
    real = httpx.Client
    monkeypatch.setattr(llm_client.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(llm_client.time, "sleep", lambda s: None)
    c = LLMClient()
    c.provider, c.api_key, c.base_url, c.model = "groq", "gsk_test_key_1234567890abcdefghij", "https://llm.test/v1", "m"
    return c


def _ok(content: str, usage=None):
    return httpx.Response(200, json={"model": "m", "choices": [{"message": {"content": content}}],
                                     "usage": usage or {"prompt_tokens": 10, "completion_tokens": 5}})


def test_json_mode_and_fence_extraction(monkeypatch):
    seen = {}

    def handler(req: httpx.Request):
        body = json.loads(req.content)
        seen["body"] = body
        seen["auth"] = req.headers["authorization"]
        return _ok("```json\n{\"a\": 1}\n```")

    c = _client_with(handler, monkeypatch)
    r = c.complete_json("sys", "user password=hunter22")
    assert r.data == {"a": 1} and r.tokens_in == 10
    assert seen["body"]["response_format"] == {"type": "json_object"}
    assert "hunter22" not in json.dumps(seen["body"])  # redacted at the boundary
    assert "tools" not in seen["body"]  # the model is never given tools


def test_retries_transient_then_repairs_invalid_json(monkeypatch):
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(503)
        if calls["n"] == 2:
            return _ok("not json at all")
        return _ok('{"ok": true}')

    r = _client_with(handler, monkeypatch).complete_json("s", "u")
    assert r.data == {"ok": True} and calls["n"] == 3


def test_gives_up_with_llm_unavailable(monkeypatch):
    c = _client_with(lambda req: httpx.Response(500), monkeypatch)
    with pytest.raises(LLMUnavailable):
        c.complete_json("s", "u")


def test_unconfigured_is_unavailable():
    c = LLMClient()
    c.api_key = ""
    assert not c.is_available()


def test_never_claims_fixed():
    assert "fixed" not in no_fix_claims("The bug has been fixed in this build").replace("not proof of a fix", "")


def test_daily_quota_fails_fast_without_switching_model(monkeypatch):
    seen = []

    def handler(req):
        body = json.loads(req.content)
        seen.append(body["model"])
        return httpx.Response(429, headers={"retry-after": "1520"}, json={"error": {
            "message": "Rate limit reached on tokens per day (TPD): Limit 200000. Please try again in 25m19.7s."}})

    c = _client_with(handler, monkeypatch)
    c.vision_model = "vision-m"
    with pytest.raises(LLMUnavailable):
        c.complete_json("s", "u", image_png=b"\x89PNG")
    assert seen == ["vision-m"]  # no silent retry on another model


def test_daily_quota_does_not_wait(monkeypatch):
    c2 = _client_with(lambda req: httpx.Response(429, json={"error": {"message": "tokens per day (TPD) ... try again in 3m2s"}}), monkeypatch)
    with pytest.raises(LLMUnavailable):
        c2.complete_json("s", "u")  # no long waiting loop


def test_no_backup_provider_even_if_old_fallback_variables_are_set(monkeypatch):
    """Phase 5: a failed call is reported, never answered by another provider (the RUN-21 Gemini fallback)."""
    monkeypatch.setenv("LLM_FALLBACK_BASE_URL", "https://backup.test/v1")
    monkeypatch.setenv("LLM_FALLBACK_API_KEY", "backup-key-123456")
    monkeypatch.setenv("LLM_FALLBACK_MODEL", "backup-m")
    hosts = []

    def handler(req):
        hosts.append(req.url.host)
        return httpx.Response(429, json={"error": {"message": "tokens per day (TPD) limit reached, try again in 20m1s"}})

    c = _client_with(handler, monkeypatch)
    with pytest.raises(LLMUnavailable):
        c.complete_json("s", "u")
    assert hosts == ["llm.test"]


def test_analysis_tasks_use_analysis_model(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "llm_analysis_model", "small-m")
    assert LLMClient().for_task("failure_analysis").model == "small-m"
    assert LLMClient().for_task("test_generation").model == settings.llm_model


# ---- GPT-4o mini / full-context behaviour ----

def test_output_tokens_clamped_to_model_limit(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "llm_max_output_tokens", 16384)
    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content)
        return _ok('{"ok": 1}')

    c = _client_with(handler, monkeypatch)
    c.tpm = 0
    c.complete_json("s", "u", max_tokens=50000)
    assert seen["body"]["max_tokens"] == 16384


def test_prompt_larger_than_context_window_is_refused(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "llm_context_window_tokens", 1000)
    c = _client_with(lambda req: _ok("{}"), monkeypatch)
    c.tpm = 0
    with pytest.raises(LLMUnavailable, match="context window"):
        c.complete_json("s", "x" * 10000)


def test_unrelated_400_is_reported_not_degraded(monkeypatch):
    bodies = []

    def handler(req):
        bodies.append(json.loads(req.content))
        return httpx.Response(400, json={"error": {"code": "context_length_exceeded", "message": "maximum context length"}})

    c = _client_with(handler, monkeypatch)
    with pytest.raises(LLMUnavailable, match="400"):
        c.complete_json("s", "u")
    assert len(bodies) == 1 and bodies[0]["response_format"] == {"type": "json_object"}


def test_400_naming_a_parameter_drops_only_that_parameter(monkeypatch):
    bodies = []

    def handler(req):
        body = json.loads(req.content)
        bodies.append(body)
        if "max_tokens" in body:
            return httpx.Response(400, json={"error": {"message": "Unsupported parameter: 'max_tokens'. Use 'max_completion_tokens' instead."}})
        return _ok('{"ok": 1}')

    r = _client_with(handler, monkeypatch).complete_json("s", "u")
    assert r.data == {"ok": 1}
    assert "max_completion_tokens" in bodies[-1] and bodies[-1]["response_format"] == {"type": "json_object"}


def test_openai_insufficient_quota_fails_fast(monkeypatch):
    from app.services.llm.client import LLMQuotaExhausted

    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(429, json={"error": {"type": "insufficient_quota", "code": "insufficient_quota",
                                                   "message": "You exceeded your current quota, please check your plan and billing details."}})

    with pytest.raises(LLMQuotaExhausted, match="credit"):
        _client_with(handler, monkeypatch).complete_json("s", "u")
    assert len(calls) == 1


def test_openai_tpm_rate_limit_is_waited_out(monkeypatch):
    calls = []

    def handler(req):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, json={"error": {"message": "Rate limit reached for gpt-4o-mini in organization org-x on "
                                                       "tokens per min (TPM): Limit 200000, Used 199000, Requested 3000. "
                                                       "Please try again in 300ms."}})
        return _ok('{"ok": 1}')

    assert _client_with(handler, monkeypatch).complete_json("s", "u").data == {"ok": 1} and len(calls) == 2


def test_api_key_follows_provider(monkeypatch):
    from app.core.config import Settings

    s = Settings(llm_provider="openai", openai_api_key="sk-openai", groq_api_key="gsk-groq", llm_api_key="", _env_file=None)
    assert s.effective_llm_api_key == "sk-openai"  # a leftover Groq key is never sent to OpenAI
    s = Settings(llm_provider="groq", openai_api_key="sk-openai", groq_api_key="gsk-groq", llm_api_key="", _env_file=None)
    assert s.effective_llm_api_key == "gsk-groq"
    s = Settings(llm_provider="openai", openai_api_key="sk-openai", llm_api_key="explicit", _env_file=None)
    assert s.effective_llm_api_key == "explicit"


def test_defaults_target_gpt_4o_mini():
    from app.core.config import Settings

    d = {k: f.default for k, f in Settings.model_fields.items()}
    assert (d["llm_provider"], d["llm_model"], d["llm_base_url"]) == ("openai", "gpt-4o-mini", "https://api.openai.com/v1")
    assert (d["llm_requests_per_minute"], d["llm_tokens_per_minute"]) == (300, 150000) and d["llm_compact_context"] is False
    assert (d["llm_context_window_tokens"], d["llm_max_output_tokens"]) == (128000, 16384)


def _big_page() -> dict:
    els = [{"element_key": f"E-{i:04d}", "element_type": "input", "label": f"Field number {i} " + "x" * 100,
            "locators": [{"strategy": "label", "value": f"Field number {i}"}], "visible": True} for i in range(80)]
    return {"page_key": "P-001", "route": "/big", "title": "T" * 200, "visible_text": "word " * 2000,
            "headings": [{"text": f"H{i}"} for i in range(20)], "elements": els,
            "states": [{"state_key": f"S-{i}", "trigger_path": ["E-0001"], "effect": "reveal"} for i in range(30)],
            "console_errors": [{"text": f"err {i}"} for i in range(10)]}


def test_full_context_mode_sends_the_whole_page(monkeypatch):
    from app.core.config import settings
    from app.services.generation.generator import compact_page

    monkeypatch.setattr(settings, "llm_compact_context", False)
    v = compact_page(_big_page())
    assert len(v["elements"]) == 80 and len(v["states"]) == 30 and len(v["headings"]) == 20
    # Full context mode keeps everything up to the per-page budget (Part 4), not an unbounded page.
    from app.services.generation.generator import PAGE_BUDGET

    assert v["text"] == ("word " * 2000)[:PAGE_BUDGET["text"]] and len(v["title"]) == 200 and len(v["console_errors"]) == 10
    assert v["elements"][0]["n"].endswith("x" * 100)


def test_compact_mode_still_trims_for_free_tiers(monkeypatch):
    from app.core.config import settings
    from app.services.generation.generator import compact_page

    monkeypatch.setattr(settings, "llm_compact_context", True)
    v = compact_page(_big_page())
    assert len(v["elements"]) == 45 and len(v["states"]) == 14 and len(v["text"]) == 300 and len(v["elements"][0]["n"]) == 60


def test_full_context_requirements_are_not_truncated(monkeypatch):
    from app.core.config import settings
    from app.services.generation.generator import _requirements_context

    monkeypatch.setattr(settings, "llm_compact_context", False)
    reqs = [{"ref": "DOC-1", "title": "PRD", "text": "r" * 50000}, {"ref": "DOC-2", "items": [{"id": i} for i in range(500)]}]
    out = _requirements_context(reqs)
    assert out[0]["text"] == "r" * 50000 and len(out[1]["items"]) == 500


def test_fit_context_does_not_mutate_shared_batches():
    from app.services.generation.generator import fit_context

    page = {"elements": list(range(100)), "text": "t" * 5000, "states": list(range(20))}
    ctx = {"pages": [page]}
    fit_context(json.loads(json.dumps(ctx)), "s", 10)
    assert len(page["elements"]) == 100 and len(page["text"]) == 5000


def test_run_llm_sends_placeholders_and_restores_real_values(tmp_path, monkeypatch):
    """The model never sees personal data, but its tests use the site's real values (audit item 8, TC-0190)."""
    import json

    from app.services.llm.client import LLMResponse
    from app.services.llm.prompts import MANUAL_CONVERSION
    from app.services.llm.records import run_llm

    sent = {}

    class Model:
        provider, model, vision_model = "fake", "fake-1", ""

        def complete_json(self, system, user, image_png=None, max_tokens=0, **kw):
            sent["user"] = user
            data = {"steps": [{"action": "assert_attribute", "value": "href=mailto:[EMAIL_1]"}]}
            return LLMResponse(data=data, raw_text=json.dumps(data), provider="fake", model="fake-1")

    class DB:
        def add(self, obj):
            obj.id = "gen-1"

        def flush(self):
            pass

        def get(self, *a):
            return None

        def merge(self, obj):
            pass

    monkeypatch.setattr("app.services.llm.records.get_storage", lambda: type("S", (), {
        "put": lambda self, key, data, ct: type("O", (), {"key": key})()})())
    resp, _ = run_llm(DB(), template=MANUAL_CONVERSION, context={"text": "Email Info@zahrun.com, password=hunter2"},
                      org_id=None, project_id=None, llm=Model())
    assert "Info@zahrun.com" not in sent["user"] and "[EMAIL_1]" in sent["user"] and "hunter2" not in sent["user"]
    assert resp.data["steps"][0]["value"] == "href=mailto:Info@zahrun.com"


# ---------------- Phase 5: provider layer ----------------
def test_each_stage_uses_its_configured_model(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")
    monkeypatch.setattr(settings, "llm_model_analysis", "gpt-4o")
    monkeypatch.setattr(settings, "llm_model_generation", "")
    assert LLMClient().for_task("failure_analysis").model == "gpt-4o"
    assert LLMClient().for_task("run_analysis").model == "gpt-4o"  # follows analysis unless set on its own
    assert LLMClient().for_task("test_generation").model == "gpt-4o-mini"
    monkeypatch.setattr(settings, "llm_model_run_analysis", "gpt-4.1-mini")
    assert LLMClient().for_task("run_analysis").model == "gpt-4.1-mini"


def test_structured_output_schema_is_sent_and_downgraded_only_when_rejected(monkeypatch):
    bodies = []

    def handler(req):
        body = json.loads(req.content)
        bodies.append(body["response_format"])
        if body["response_format"]["type"] == "json_schema" and len(bodies) == 1:
            return httpx.Response(400, json={"error": {"message": "Invalid parameter: 'response_format' of type 'json_schema' "
                                                                  "is not supported with this model"}})
        return _ok('{"summary": "fine"}')

    c = _client_with(handler, monkeypatch)
    r = c.complete_json("s", "u", schema={"type": "object", "properties": {"summary": {"type": "string"}}}, schema_name="failure_analysis")
    assert bodies[0]["type"] == "json_schema" and bodies[0]["json_schema"]["name"] == "failure_analysis"
    assert bodies[1] == {"type": "json_object"} and r.data == {"summary": "fine"}
    assert any("JSON schema" in n for n in r.notes)  # recorded, not silent


def test_transient_errors_back_off_exponentially(monkeypatch):
    sleeps, calls = [], []

    def handler(req):
        calls.append(1)
        return httpx.Response(503) if len(calls) < 3 else _ok('{"ok": true}')

    c = _client_with(handler, monkeypatch)
    monkeypatch.setattr(llm_client.time, "sleep", lambda s: sleeps.append(s))
    assert c.complete_json("s", "u").data == {"ok": True}
    assert len(sleeps) == 2 and 2 <= sleeps[0] < 3 and 4 <= sleeps[1] < 5


def test_rate_limiter_holds_requests_and_tokens_per_minute():
    from app.services.llm.client import RateLimiter

    now = [120.0]
    waits = []

    def sleep(s):
        waits.append(s)
        now[0] += s

    rl = RateLimiter(rpm=2, tpm=1000, clock=lambda: now[0], sleep=sleep)
    rl.acquire(100)
    rl.acquire(100)
    assert waits == []
    rl.acquire(100)  # third request in the same minute waits for the next window
    assert len(waits) == 1 and int(now[0] // 60) == 3
    rl.acquire(950)  # 100 + 950 tokens exceed 1000 in this window
    assert len(waits) == 2
    big = RateLimiter(rpm=0, tpm=1000, clock=lambda: now[0], sleep=sleep)
    big.acquire(5000)  # a single request larger than the budget is let through rather than blocked forever
    assert len(waits) == 2


def test_cost_estimates_from_token_counts(monkeypatch):
    from app.core.config import settings
    from app.services.llm.client import LLMResponse, cost_usd

    assert cost_usd("gpt-4o-mini", 1_000_000, 1_000_000) == 0.75
    assert cost_usd("gpt-4o-mini-2024-07-18", 2000, 1000) == round(2000 / 1e6 * 0.15 + 1000 / 1e6 * 0.60, 6)
    assert cost_usd("some-unknown-model", 1000, 1000) is None  # never guessed
    monkeypatch.setattr(settings, "llm_prices", '{"some-unknown-model": [1.0, 2.0]}')
    assert cost_usd("some-unknown-model", 1_000_000, 1_000_000) == 3.0
    assert LLMResponse(data={}, raw_text="", provider="openai", model="gpt-4o", tokens_in=10, cached=True).cost_usd == 0.0


def test_api_key_never_leaves_the_process(monkeypatch, caplog):
    import logging

    from app.core.logging import RedactingJsonFormatter as JsonFormatter
    from app.core.redaction import redact_obj, redact_text

    key = "sk-proj-AbCdEfGhIjKlMnOpQrStUvWxYz0123456789abcd"
    c = _client_with(lambda req: httpx.Response(401, json={"error": {"message": f"Incorrect API key provided: {key}"}}),
                     monkeypatch)
    c.api_key = key
    from app.core.redaction import secret_registry

    secret_registry.register(key)
    assert key not in repr(c)
    with pytest.raises(LLMUnavailable) as exc:
        c.complete_json("s", "u")
    assert key not in str(exc.value)  # provider echoes the key: scrubbed
    record = logging.LogRecord("t", logging.ERROR, __file__, 1, f"calling with {key}", None, None)
    assert key not in JsonFormatter().format(record)
    assert key not in str(redact_obj({"report": {"note": f"key {key}"}}, mask_keys=False))
    assert redact_text(f"Bearer {key}") == "Bearer [REDACTED]"
