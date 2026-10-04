"""AI Test Case Generator (spec §6, §7, §14).

Receives the Application Map + client requirements (+ previous failures for regression
scenarios) and asks the LLM for structured tests in page batches. By default the full
context is sent (GPT-4o mini has a 128k-token window); LLM_COMPACT_CONTEXT=true shrinks it
for small free-tier quotas. Every candidate is validated against the Test Case JSON schema before it can be
stored; invalid candidates are rejected and recorded. When the LLM is unavailable the
deterministic rule-based generator is used and clearly labelled as such.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.redaction import redact_text
from app.schemas.domain import Conflict, GeneratedSuite, TestCaseSpec
from app.services.generation.heuristic import CONDITION_RULES, HEURISTIC_VERSION, generate_heuristic
from app.services.llm.client import LLMUnavailable, cap, get_llm
from app.services.llm.prompts import DISCOVERY_ANALYSIS, TEST_GENERATION
from app.services.llm.budget import BudgetExceeded
from app.services.llm.records import heuristic_record, run_llm

logger = logging.getLogger(__name__)

BATCH_CHAR_BUDGET = 5000  # compact mode only
PAGES_PER_BATCH = 3  # keeps each answer focused and inside the model's output limit


@dataclass
class Candidate:
    spec: TestCaseSpec
    origin: str  # ai_generated | heuristic
    generation_id: str | None


@dataclass
class GenerationOutcome:
    candidates: list[Candidate] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)
    conflicts: list[dict] = field(default_factory=list)
    coverage_notes: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    generation_ids: list[str] = field(default_factory=list)
    llm_used: bool = False
    llm_error: str = ""
    budget_stop: str = ""  # set when the AI spend limit stopped generation
    ai_test_cap_reached: bool = False


# Hard per-page limits for AI input, in every mode: one very large page (thousands of elements, long articles) must not
# crowd out the other pages or the budget (Part 4).
PAGE_BUDGET = {"elements": 250, "states": 40, "forms": 20, "text": 6000, "headings": 30, "api_calls": 30}


def compact_page(p: dict, global_first: dict[str, str] | None = None) -> dict:
    """Page view for the LLM: everything needed to write executable tests. The size caps apply only in compact mode.

    Only what visitors can see is included (hidden headings and closed popups are not). A form repeated on every page
    (footer newsletter) is shown only on the first page it was seen on, so it is tested once."""
    global_first = global_first or {}
    def el_view(e: dict) -> dict:
        loc = next((l for l in e.get("locators", []) if l["strategy"] not in ("css", "xpath")), None) or \
            (e.get("locators") or [{}])[0]
        v = {"k": e["element_key"], "t": e["element_type"], "n": cap(e.get("label") or e.get("accessible_name") or
                                                                 e.get("placeholder") or e.get("field_name") or "", 60)}
        if loc:
            v["loc"] = {kk: vv for kk, vv in loc.items() if kk in ("strategy", "value", "role")}
        if e.get("input_type"):
            v["it"] = e["input_type"]
        if e.get("validation"):
            v["val"] = e["validation"]
        if e.get("options"):
            v["opts"] = [o["value"] for o in cap(e["options"], 8)]
        if e.get("is_destructive"):
            v["destructive"] = True
        if e.get("href"):
            v["href"] = cap(e["href"].split("://", 1)[-1].split("/", 1)[-1], 80)
        return v

    forms = []
    for f in p.get("forms", []):
        g = f.get("global_key")
        if g and global_first.get(g) not in (None, p["page_key"]):
            continue
        forms.append({"k": f["form_key"], "purpose": f.get("purpose", "other"), "region": f.get("region", ""),
                      **({"global": g} if g else {}), "fields": f.get("fields", []), "submit": f.get("submit_element_key"),
                      "destructive": f.get("is_destructive", False), "novalidate": f.get("novalidate", False),
                      "validation_observed": cap([{"field": v["name"], "msgs": cap([pr["message"] for pr in v["probes"]
                                                                 if pr.get("message") and not pr["message"].startswith("Browser truncates")], 2)}
                                              for v in f.get("validation_observed", [])], 8)})
    hidden_global = {k for f in p.get("forms", []) if f.get("global_key") and global_first.get(f["global_key"]) not in
                     (None, p["page_key"]) for k in f.get("fields", []) + [f.get("submit_element_key")]}
    els = [el_view(e) | ({"revealed_by": e["revealed_by"]} if e.get("revealed_by") else {})
           for e in p.get("elements", []) if (e.get("visible", True) or e.get("revealed_by")) and e["element_key"] not in hidden_global]
    # Keep distinct names only (37 identical product buttons add nothing).
    seen_names: set = set()
    uniq_els = []
    for e in els:
        key = (e["t"], e["n"])
        if key in seen_names and e["t"] in ("button", "link"):
            continue
        seen_names.add(key)
        uniq_els.append(e)
    els = cap(uniq_els, 45)[:PAGE_BUDGET["elements"]]
    states = [{"k": st["state_key"], "click": st["trigger_path"], "effect": st["effect"],
               "revealed": cap(st.get("revealed_names", []), 8),
               "changes": cap([{"el": c.get("element_key"), "from": c["before"], "to": c["after"]} for c in st.get("changes", [])], 3),
               "counts": st.get("count_changes") or {}, "scrolled_to": st.get("scrolled_to", ""),
               "to": st.get("navigates_to", "")} for st in cap(p.get("states") or [], 14)][:PAGE_BUDGET["states"]]
    truncated = {k: n for k, n in (("elements", len(uniq_els)), ("states", len(p.get("states") or [])),
                                   ("forms", len(forms))) if n > PAGE_BUDGET[k]}
    forms = forms[:PAGE_BUDGET["forms"]]
    view = {
        "page": p["page_key"], "route": p["route"], "title": cap(p.get("title", ""), 80), "kinds": p.get("page_kinds", []),
        "requires_auth": p.get("requires_auth", False), "headings": cap([h["text"] for h in p.get("headings", [])], 6),
        "text": cap(p.get("visible_text", ""), 300), "forms": forms, "elements": els,
        "console_errors": cap([cap(c["text"], 120) for c in p.get("console_errors", [])], 3),
        "failed_requests": cap([f"{n.get('method')} {cap(n.get('url', '').split('://', 1)[-1], 80)} {n.get('status')}"
                                for n in p.get("network_errors", [])], 3),
        "api_calls": cap([f"{a['method']} {cap(a['url'].split('://', 1)[-1], 80)} {a['status']}" for a in p.get("api_calls", [])], 5),
        "states": states, "in_page_sections": cap(p.get("fragment_targets", []), 10)[:30],
        **({"soft_404": True} if p.get("soft_404") else {}),
    }
    view["text"] = view["text"][:PAGE_BUDGET["text"]]
    view["headings"] = view["headings"][:PAGE_BUDGET["headings"]]
    view["api_calls"] = view["api_calls"][:PAGE_BUDGET["api_calls"]]
    if truncated:
        view["truncated"] = {k: f"showing {PAGE_BUDGET[k]} of {n}" for k, n in truncated.items()}
    return view


def fit_context(context: dict, system: str, budget_tokens: int) -> dict:
    """Shrink a generation context until system + context fit the provider's per-request token budget.
    Least important information is trimmed first, so large sites still get AI-generated test cases.
    In full-context mode this is only a safety net for requests that would overflow the context window."""
    from app.services.llm.client import _estimate_tokens

    def size() -> int:
        return _estimate_tokens(system, json.dumps(context, default=str), False)

    steps = [
        lambda: context.__setitem__("existing_test_titles", context.get("existing_test_titles", [])[:15]),
        lambda: context.__setitem__("previous_failures", context.get("previous_failures", [])[:4]),
        lambda: [p.update(api_calls=[], console_errors=p.get("console_errors", [])[:1], failed_requests=[]) for p in context["pages"]],
        lambda: [p.update(text=p.get("text", "")[:120], headings=p.get("headings", [])[:3]) for p in context["pages"]],
        lambda: context.__setitem__("requirements", context.get("requirements", [])[:8]),
        lambda: [p.update(elements=p["elements"][:28]) for p in context["pages"]],
        lambda: [p.update(states=p.get("states", [])[:6]) for p in context["pages"]],
        lambda: context.__setitem__("existing_test_titles", []),
        lambda: [p.update(elements=p["elements"][:16]) for p in context["pages"]],
        lambda: context.__setitem__("preferred_test_conditions", context.get("preferred_test_conditions", [])[:12]),
        lambda: [p.update(elements=p["elements"][:10], forms=p.get("forms", [])[:2]) for p in context["pages"]],
    ]
    for step in steps:
        if size() <= budget_tokens:
            break
        step()
    return context


def generation_budget() -> int:
    """Prompt tokens available per generation request, leaving room for the model's answer."""
    if settings.llm_tokens_per_minute > 0:
        return settings.llm_tokens_per_minute - 3200
    return settings.llm_context_window_tokens - settings.llm_max_output_tokens - 1000


def batch_pages(pages: list[dict], global_first: dict[str, str] | None = None) -> list[list[dict]]:
    batches: list[list[dict]] = []
    cur: list[dict] = []
    size = 0
    for p in pages:
        c = compact_page(p, global_first)
        n = len(json.dumps(c))
        over_budget = settings.llm_compact_context and size + n > BATCH_CHAR_BUDGET
        if cur and (over_budget or len(cur) >= PAGES_PER_BATCH):
            batches.append(cur)
            cur, size = [], 0
        cur.append(c)
        size += n
    if cur:
        batches.append(cur)
    return batches


def _requirements_context(requirements: list[dict], limit_chars: int = 5000) -> list[dict]:
    if not settings.llm_compact_context:
        # Full mode: every requirement item and the complete document text.
        return [{"ref": r.get("ref"), "title": r.get("title"), "items": r["items"]} if r.get("items")
                else {"ref": r.get("ref"), "title": r.get("title"), "text": r.get("text", "")}
                for r in requirements if r.get("items") or r.get("text")]
    out, used = [], 0
    for r in requirements:
        items = r.get("items") or []
        if items:
            for it in items:
                s = json.dumps(it)[:600]
                if used + len(s) > limit_chars:
                    return out
                out.append(it)
                used += len(s)
        else:
            text = r.get("text", "")[: max(0, limit_chars - used)]
            if text:
                out.append({"ref": r.get("ref"), "text": text})
                used += len(text)
        if used >= limit_chars:
            break
    return out


def analyze_discovery(db: Session, app_map: dict, *, org_id: str, project_id: str, job_id: str | None) -> dict:
    """Optional AI Discovery Agent pass: application summary + journeys from observed data only."""
    llm = get_llm()
    if not llm.is_available():
        return {}
    ctx = {"pages": cap([{"page": p["page_key"], "route": p["route"], "title": p.get("title"), "kinds": p.get("page_kinds"),
                          "headings": cap([h["text"] for h in p.get("headings", [])], 5),
                          "forms": [{"k": f["form_key"], "fields": len(f.get("fields", [])), "submit": f.get("submit_text")}
                                    for f in p.get("forms", [])], "requires_auth": p.get("requires_auth")}
                         for p in app_map.get("pages", [])], 40),
           "navigation": cap(app_map.get("navigation", []), 80),
           "api_endpoints": cap([f"{e['method']} {e['path']}" for e in app_map.get("api_endpoints", [])], 30),
           "heuristic_journeys": [{"name": j["name"], "pages": j["page_refs"]} for j in app_map.get("journeys", [])]}
    try:
        resp, gen = run_llm(db, template=DISCOVERY_ANALYSIS, context=ctx, org_id=org_id, project_id=project_id,
                            job_id=job_id, max_tokens=2000 if settings.llm_compact_context else 4000)
    except LLMUnavailable as exc:
        logger.warning("discovery analysis unavailable: %s", exc)
        return {"error": str(exc)[:300]}
    from app.schemas.domain import DiscoveryInsights

    try:
        insights = DiscoveryInsights.model_validate(resp.data).model_dump()
    except ValidationError as exc:
        gen.schema_valid = False
        gen.error = str(exc)[:1000]
        return {"error": "AI output failed schema validation"}
    insights["generation_id"] = gen.id
    insights["provider"] = gen.provider
    insights["model"] = gen.model
    insights["prompt_version"] = gen.prompt_version
    return insights


def generate_tests(
    db: Session,
    *,
    app_map: dict,
    requirements: list[dict],
    prior_failures: list[dict],
    existing_titles: list[str],
    org_id: str,
    project_id: str,
    job_id: str | None,
    max_tests: int,
    has_credentials: bool,
    include_baseline: bool = True,
    focus: str = "",
    budget=None,
    max_ai_tests: int | None = None,
    use_cache: bool = True,
    coverage: dict | None = None,
) -> GenerationOutcome:
    out = GenerationOutcome()
    llm = get_llm()
    pages = app_map.get("pages", [])

    ai_cap = max_tests if max_ai_tests is None else min(max_tests, max_ai_tests)
    ai_off = budget is not None and budget.disabled
    if llm.is_available() and pages and ai_cap > 0 and not ai_off:
        from app.services.generation.heuristic import route_template

        seen_tpl: set[str] = set()
        representative = [p for p in pages if not (route_template(p["route"]) in seen_tpl or seen_tpl.add(route_template(p["route"])))]
        global_first = {g["global_key"]: g["first_page"] for g in app_map.get("global_forms", [])}
        batches = batch_pages(representative, global_first)
        # Small sites get several focused passes ("lenses") so a one-page site still receives broad, deep coverage.
        lenses = [
            "End-to-end user journeys and core functional behaviour (use the observed states: open, filter, add, update, close).",
            "Negative, edge-case and error-handling scenarios: invalid or empty input, repeated actions, rapid toggling, "
            "boundary values, back/forward navigation, state after reload.",
            "Content & UI integrity: each section's key text and CTAs, contact details, in-page navigation, dialogs/drawers, "
            "and behaviour on a mobile viewport (set_viewport 375x812).",
        ]
        passes = [(b, lens) for lens in (lenses if len(batches) <= 2 else lenses[:1]) for b in batches]
        passes = passes[:max(len(batches), 6)]
        # Detailed tests are ~600-900 output tokens each; stay inside the model's output limit.
        per_batch_max = 10 if settings.llm_compact_context else max(10, min(15, settings.llm_max_output_tokens // 1000))
        per_batch = max(4, min(per_batch_max, -(-ai_cap // max(1, len(passes)))))
        req_ctx = _requirements_context(requirements)
        for bi, (batch, lens) in enumerate(passes):
            ai_so_far = sum(c.origin == "ai_generated" for c in out.candidates)
            if ai_so_far >= ai_cap:
                out.ai_test_cap_reached = True
                out.coverage_notes.append(f"AI test cap reached ({ai_cap} per run): {len(passes) - bi} generation pass(es) "
                                          "were not requested")
                break
            # What is the same on every run comes first (system prompt, conditions, application, pages), so the
            # provider's automatic prompt caching can bill the repeated prefix at a discount.
            context = {
                "preferred_test_conditions": sorted({c for _, c in CONDITION_RULES}),
                "note": "Reuse a preferred test_condition whenever it fits so related test cases group together. Standard audits (accessibility, performance, SEO, security headers, broken links, images, viewport "
                        "overflow) are generated automatically - concentrate on behaviour, not on repeating those audits.",
                "application": {"start_url": app_map.get("target", {}).get("start_url"),
                                "authentication_configured": has_credentials,
                                "platform": app_map.get("platform", ""),
                                "site": app_map.get("site") or {},
                                "global_forms": [{"k": g["global_key"], "purpose": g["purpose"], "region": g["region"],
                                                  "on_pages": g["pages"], "tested_on": g["first_route"]}
                                                 for g in app_map.get("global_forms", [])],
                                "journeys": [{"k": j["journey_key"], "name": j["name"], "pages": j["page_refs"]}
                                             for j in cap(app_map.get("journeys", []), 12)]},
                "pages": batch,
                "requirements": req_ctx,
                "task": f"Generate up to {min(per_batch, ai_cap - ai_so_far)} high-value test cases for the pages above.",
                "focus": (focus + " | " if focus else "") + lens,
                "batch": f"{bi + 1}/{len(passes)}",
                "previous_failures": cap(prior_failures, 10),
                "existing_test_titles": cap(existing_titles, 60),
            }
            before = json.dumps(context, default=str)
            # Work on a copy: the page dicts are shared by every lens pass over the same batch.
            context = fit_context(json.loads(before), TEST_GENERATION.system, generation_budget())
            if not settings.llm_compact_context and json.dumps(context, default=str) != before:
                note = f"Batch {bi + 1}: context exceeded the model's context window and was trimmed to fit"
                logger.warning(note)
                out.coverage_notes.append(note)
            # Cached by what the answer depends on: the site as discovered, not the titles and failures that change
            # between runs (duplicates of existing tests are removed by validation anyway).
            basis = {k: v for k, v in context.items() if k not in ("previous_failures", "existing_test_titles")}
            try:
                resp, gen = run_llm(db, template=TEST_GENERATION, context=context, org_id=org_id,
                                    project_id=project_id, job_id=job_id, budget=budget, cache_basis=basis,
                                    use_cache=use_cache,
                                    max_tokens=6000 if settings.llm_compact_context else settings.llm_max_output_tokens)
            except BudgetExceeded as exc:
                out.budget_stop = str(exc)[:500]
                out.coverage_notes.append(f"Generation stopped at pass {bi + 1}/{len(passes)}: {out.budget_stop}")
                logger.warning("generation stopped by the AI spend limit: %s", exc)
                break
            except LLMUnavailable as exc:
                out.llm_error = str(exc)[:500]
                logger.warning("LLM generation failed on batch %s: %s", bi + 1, exc)
                break
            out.llm_used = True
            out.generation_ids.append(gen.id)
            try:
                suite = GeneratedSuite.model_validate(resp.data)
            except ValidationError as exc:
                gen.schema_valid = False
                gen.error = str(exc)[:2000]
                out.rejected.append({"batch": bi + 1, "reason": "suite schema invalid", "detail": str(exc)[:500]})
                continue
            accepted = 0
            for raw in suite.test_cases:
                try:
                    spec = TestCaseSpec.model_validate(raw)
                except ValidationError as exc:
                    out.rejected.append({"title": str(raw.get("title", ""))[:200] if isinstance(raw, dict) else "",
                                         "reason": "test case schema invalid", "detail": redact_text(str(exc))[:600]})
                    continue
                if accepted + ai_so_far >= ai_cap:
                    out.ai_test_cap_reached = True
                    out.rejected.append({"title": spec.title[:200], "reason": f"AI test cap reached ({ai_cap} per run)"})
                    continue
                out.candidates.append(Candidate(spec=spec, origin="ai_generated", generation_id=gen.id))
                accepted += 1
            gen.output_summary = {"accepted": accepted, "rejected": len(suite.test_cases) - accepted,
                                  "conflicts": len(suite.requirement_conflicts)}
            out.conflicts += [c.model_dump() for c in suite.requirement_conflicts]
            out.coverage_notes += suite.coverage_notes[:10]
            out.assumptions += suite.assumptions[:10]

    if include_baseline or not out.llm_used:
        if out.llm_used:
            note = ""
        elif out.budget_stop:
            note = "AI generation not run: " + out.budget_stop + " — rule-based generator used"
        elif ai_off:
            note = "AI was turned off for this project — rule-based generator used"
        elif llm.is_available() and pages and ai_cap <= 0:
            note = "AI test cap is 0 — rule-based generator used"
        else:
            note = "LLM unavailable: " + (out.llm_error or "no provider configured") + " — rule-based generator used"
        # De-duplication and the per-condition cap (TEST_VALIDATION) keep the suite proportionate; cutting the rule-based
        # list here by priority dropped whole conditions (security headers, keyboard access) before they were seen.
        heuristic = generate_heuristic(app_map, has_credentials=has_credentials, max_tests=max(300, max_tests * 2),
                                       coverage=coverage)
        gen = heuristic_record(db, purpose="test_generation", version=HEURISTIC_VERSION, org_id=org_id,
                               project_id=project_id, job_id=job_id, note=note,
                               context_summary={"pages": len(pages), "has_credentials": has_credentials})
        out.generation_ids.append(gen.id)
        ok = 0
        for raw in heuristic:
            try:
                spec = TestCaseSpec.model_validate(raw)
            except ValidationError as exc:
                out.rejected.append({"title": raw.get("title"), "reason": "heuristic schema invalid", "detail": str(exc)[:300]})
                continue
            out.candidates.append(Candidate(spec=spec, origin="heuristic", generation_id=gen.id))
            ok += 1
        gen.output_summary = {"accepted": ok}
        if note:
            out.coverage_notes.append(note)

    # Conflicts reported inside individual tests are surfaced at suite level too.
    for c in out.candidates:
        for conf in c.spec.conflicts:
            out.conflicts.append(conf.model_dump() | {"test_title": c.spec.title})
    seen = set()
    uniq = []
    for c in out.conflicts:
        key = json.dumps(c, sort_keys=True)
        if key not in seen:
            seen.add(key)
            uniq.append(Conflict.model_validate(c).model_dump() | ({"test_title": c["test_title"]} if "test_title" in c else {}))
    out.conflicts = uniq
    return out
