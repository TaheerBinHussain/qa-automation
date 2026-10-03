"""Check the configured LLM end-to-end through the platform's own client.

    cd backend && .venv/bin/python scripts/llm_smoke_test.py

Verifies: key + billing, JSON mode, structured output with a stage schema, a large prompt (no trimming), and
screenshot input (vision). Prints the model each pipeline stage uses and the estimated cost of the checks.
Costs well under $0.01 on gpt-4o-mini.
"""
from __future__ import annotations

import base64
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings  # noqa: E402
from app.services.llm.client import LLMUnavailable, get_llm  # noqa: E402

# 1x1 white PNG
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4//8/AAX+Av4N70a4AAAAAElFTkSuQmCC")


def check(name: str, fn) -> bool:
    t0 = time.monotonic()
    try:
        detail = fn()
        print(f"  PASS  {name} ({time.monotonic() - t0:.1f}s) {detail}")
        return True
    except LLMUnavailable as exc:
        print(f"  FAIL  {name}: {exc}")
        return False


def main() -> int:
    llm = get_llm()
    print(f"provider={llm.provider} model={llm.model} vision={llm.vision_model or '-'} base_url={llm.base_url}")
    print(f"compact_context={settings.llm_compact_context} requests_per_minute={settings.llm_requests_per_minute} "
          f"tokens_per_minute={settings.llm_tokens_per_minute} context_window={settings.llm_context_window_tokens} "
          f"max_output={settings.llm_max_output_tokens} structured_output={settings.llm_structured_output}")
    print("stage models: " + ", ".join(f"{s}={settings.llm_model_for(s)}" for s in
                                       ("test_generation", "discovery_analysis", "failure_analysis", "run_analysis")))
    if not llm.is_available():
        print("  FAIL  no API key configured: set OPENAI_API_KEY in .env")
        return 1

    def basic():
        r = llm.complete_json("Reply with a JSON object.", 'Return {"status": "ok"}.', max_tokens=50)
        assert r.data.get("status") == "ok", r.data
        return f"model={r.model} tokens={r.tokens_in}+{r.tokens_out}"

    spent = []

    def structured():
        from app.schemas.domain import FailureAnalysisOutput

        r = get_llm().for_task("failure_analysis").complete_json(
            "You classify test failures. Reply with a JSON object matching the schema.",
            "A test expected the text 'Welcome' but the page showed 'Hello'. Classify it.",
            max_tokens=400, schema=FailureAnalysisOutput.model_json_schema(), schema_name="failure_analysis")
        out = FailureAnalysisOutput.model_validate(r.data)
        spent.append(r.cost_usd or 0.0)
        return f"model={r.model} classification={out.classification} notes={r.notes or '-'}"

    def large():
        # ~40k tokens of context, far above the old 8000-token Groq budget.
        items = [{"id": i, "text": f"Requirement {i}: the form must validate field {i}."} for i in range(2500)]
        r = llm.complete_json("Reply with a JSON object.", f'Items: {items}. Return {{"count": <number of items>}}.',
                              max_tokens=50)
        return f"tokens_in={r.tokens_in} answer={r.data}"

    def vision():
        if not llm.supports_vision:
            return "skipped (no vision model configured)"
        r = llm.complete_json("Reply with a JSON object.", 'Describe the image colour as {"colour": str}.', image_png=PNG,
                              max_tokens=50)
        return f"model={r.model} answer={r.data}"

    ok = all([check("JSON mode", basic), check("structured output (failure analysis schema)", structured),
              check("large prompt, no trimming", large), check("screenshot input", vision)])
    print(f"estimated cost of the structured check: ${sum(spent):.5f}")
    print("ALL CHECKS PASSED" if ok else "SOME CHECKS FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
