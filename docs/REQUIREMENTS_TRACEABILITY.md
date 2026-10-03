# Requirements Traceability Matrix

Source: *AI-Powered Quality Assurance Automation — Product Requirements & Technical Development Specification v1.0 (24 Sep 2026)*.

Status legend: ✅ implemented & verified · ◐ implemented at the scope the spec defines for MVP (details noted) · ⏭ explicitly deferred by the spec.

Verification legend: **U** = unit test, **I** = integration test (API + DB), **B** = real-browser test, **E2E** = full pipeline run (`scripts/e2e_demo.py`, local and Docker), **UI** = exercised through the dashboard in a browser.

Paths are relative to `backend/app/` unless noted.

## §1 Product vision / §2 Core user journey

| # | Requirement | Implementation | Verified |
|---|---|---|---|
| 1.1 | Accept URL, repository/source zip, other authorized context | `api/routes/projects.py` (URL), `api/routes/design.py` upload (PRD, user stories, OpenAPI, manual tests, `code_zip`) | I, UI |
| 1.2 | Every AI test and failure classification is an auditable artifact with source, evidence and confidence | `models/testing.py` `AIGeneration`, `TestCase.source/confidence`, `TestCaseVersion`; `models/execution.py` `AIAnalysis.evidence_refs/confidence/provider/model/prompt_version` | I |
| 2.1 | Create project, enter URL or source | `POST /projects` (with `url`), requirements upload | I, UI |
| 2.2 | Configure credentials; stored securely; not sent to the LLM | `services/secrets.py`, `routes/projects.py` credentials, `{{credential.*}}` placeholders, `core/redaction.py` | I (`test_secrets_never_exposed`), U |
| 2.3 | Isolated browser session performs discovery | `services/discovery/crawler.py`, `services/execution/browser.py:new_isolated_context` | B, E2E |
| 2.4 | AI Discovery Agent identifies pages, journeys, forms, validations, navigation, API behaviour, scenarios | crawler + `generation/generator.py:analyze_discovery` (prompt `DISCOVERY_ANALYSIS`) | B, E2E |
| 2.5 | Generator: positive / negative / boundary / validation / regression | `generation/generator.py`, `generation/heuristic.py`, prompt `TEST_GENERATION` | U (`test_heuristic_covers_strategy_categories`), I |
| 2.6 | Validate completeness, deduplicate, prioritize | `generation/validator.py`, `workers/handlers.py:handle_validation` | U, I |
| 2.7 | Orchestrator sends to Playwright engine | `TEST_EXECUTION` job → `execution/adapter.py:get_adapter` | E2E |
| 2.8 | Isolated sessions; screenshots, traces, console/network errors, step results | `execution/playwright_adapter.py` | B, E2E |
| 2.9 | Result Collector normalizes into a common schema | `execution/normalizer.py`, `handle_normalization` → `normalized_results.json` (`schemas/domain.py:ExecutionResult`) | U, I |
| 2.10 | QA Analysis LLM separates product defects from test/environment issues, root cause, improvements | `analysis/analyzer.py` | I, E2E |
| 2.11 | Final report: totals, pass/fail/blocked/skipped, severity, URLs, evidence, recommendations | `reports/builder.py`, `templates/report.html` | I, E2E (PDF reviewed) |
| 2.12 | Review, export, re-run after fixes | report download (PDF/JSON), `POST /runs/{id}/rerun` (failed/selected/all), comparison | I, E2E, UI |

## §3 Architecture

| Layer | Implementation | Status |
|---|---|---|
| Frontend dashboard | `frontend/` (Next.js 14) | ✅ |
| API gateway: auth, authz, projects, jobs, status, reports | `main.py`, `api/deps.py`, `api/routes/*` | ✅ |
| Orchestration: queue, retries, state | Celery + Redis, `services/jobs.py`, `workers/tasks.py` | ✅ |
| AI: discovery agent, test generator, QA analysis agent | `generation/generator.py`, `analysis/analyzer.py`, `llm/*` | ✅ |
| Browser automation engine | `execution/playwright_adapter.py` | ✅ |
| API test runner | `execution/actions.py:_api_request` + `inputs/openapi.py` | ✅ |
| PostgreSQL | `models/*`, `alembic/` | ✅ |
| Object storage for evidence and reports | `services/storage.py` (S3 or local); SeaweedFS in compose | ✅ |
| Vector store (optional) | Not included. Historical context comes from PostgreSQL (previous failures and existing tests feed generation) | ◐ optional |
| Observability: logs, metrics, AI usage, audit | JSON logs with correlation IDs and redaction (`core/logging.py`), `/metrics` (HTTP, jobs, AI tokens, execution time), `usage_records`, `audit_logs` | ✅ |
| Stack (React/Next.js, FastAPI, PostgreSQL, Redis+Celery, Playwright, object storage, LLM) | as recommended | ✅ |

## §4 Input types

| Input | MVP? | Implementation | Status |
|---|---|---|---|
| Public web URL | Yes | targets | ✅ E2E |
| Private/staging URL | Yes | `target_type=private_url`, `ALLOW_PRIVATE_NETWORK_TARGETS` (metadata IPs always blocked) | ✅ E2E (Docker network host) |
| Login credentials / auth session | Yes | form login, HTTP basic, bearer, cookies, storage state; cached short-lived sessions | ✅ I, B, E2E |
| Source repository | Phase 2 | `inputs/code_context.py` (zip; routes, fields, validation hints; zip-slip and zip-bomb safe) | ◐ lightweight context (deep analysis deferred) — U |
| API spec (OpenAPI/Postman) | Phase 2 | `inputs/openapi.py` → executable `api_request` tests | ✅ U |
| Requirements / PRD / user stories | Phase 2 | `inputs/requirements.py` (PDF, DOCX, MD, TXT, HTML, JSON) → referenceable items | ✅ U |
| Existing manual test cases | Phase 2 | `inputs/manual_import.py` (CSV/JSON → executable drafts; unconverted steps flagged) | ✅ U |
| Database/schema | Phase 2 | — | ⏭ deferred |

## §5 Discovery engine

| Requirement | Implementation | Verified |
|---|---|---|
| Follow allowed internal navigation from start URL | `Crawler._crawl_phase` BFS with `max_pages`/`max_depth` | B |
| Record URLs/routes, titles, visible text, elements, forms | `discovery/extract.py:EXTRACT_JS`, `ApplicationPage`/`ApplicationElement` | B |
| Stable locators: role, label, test ID, accessible name; CSS/XPath fallback | `crawler.build_locators` (ordered) | B, UI |
| Detect links, buttons, dropdowns, checkboxes, radios, inputs, file uploads, controls | `element_type` classification in the extraction script | B |
| Detect validation: required, formats, boundaries, messages | HTML attributes + `PROBE_VALIDATION_JS` (in-page, no submission) + visible error texts | B (`validation_observed`) |
| Candidate journeys: registration, login, search, CRUD, checkout, profile, logout | `crawler.derive_journeys` + AI journeys (flagged inferred) | E2E, UI |
| Capture network requests and console errors | `PageTelemetry` | B |
| Avoid destructive actions unless authorized | never clicks; skips destructive links and logout; `allow_destructive_discovery` flag; form probing skipped for destructive forms | B |
| Respect robots.txt and the configured scope; never crawl external domains | `_load_robots`, `Scope` route guard (blocked requests recorded) | U, B |
| Normalized Application Map JSON artifact | `DiscoveryRun.app_map` + `application_map.json` in object storage; `GET /discovery/{id}/app-map` | I, UI |
| (extra) Correct `requires_auth` | anonymous HTTP probe of pages found only after login | E2E |

## §6 Test case fields

| Field | Implementation |
|---|---|
| test_id (unique, immutable) | `TestCase.test_key` (`TC-0001`, per-project counter, never reused) |
| title, category, priority (P0–P3), preconditions, steps, test_data, expected_result, target_url, risk, source, confidence | `schemas/domain.py:TestCaseSpec`, `models/testing.py:TestCase` |
| status: draft, approved, executing, passed, failed, blocked, skipped | `TestCaseStatus` (+ `rejected`) |

Verified by U (schema tests) and I.

## §7 Coverage strategy

Each item has a generator in `generation/heuristic.py` and is required in the LLM prompt (`llm/prompts.py:TEST_GENERATION` rule 4). Verified by U (`test_heuristic_covers_strategy_categories`).

| Item | Generator |
|---|---|
| Happy path | valid-data form submission, search with results, login |
| Invalid input / validation errors | invalid email, empty submission |
| Required vs optional fields | required-field validation, optional checkbox toggle |
| Boundary / length limits | maxlength ±1 / exact, minlength−1, number min/max ±1, missing lower bound |
| Empty / null input | empty search, empty form |
| Duplicate submissions | repeated submission tests |
| Navigation, back/forward | link navigation, history test |
| Authentication/authorization in scope | protected page redirects anonymous users, login negative tests |
| Session expiry / logout | logout ends session, cookie-clear expiry |
| Error handling | unknown-route page must not leak internals, special-character inputs |
| Responsive / viewport | mobile viewport test |
| Regression from previous failures | regression guards for pages with observed errors, `POST /results/{id}/regression-test`, previous failures fed to the LLM |

## §8 Execution engine

| Capability | Implementation | Verified |
|---|---|---|
| Wrapped behind an Execution Adapter | `execution/adapter.py` (`ExecutionAdapter`, `get_adapter`) | code |
| Better alternative to Playwright? | Answered in README ("Execution engine choice") | — |
| Browser isolation per run | new browser per run, new context per test attempt, service workers blocked | B |
| Browser matrix: Chromium first, Firefox/WebKit later | selectable per environment/run; the Docker image ships all three | code |
| Screenshots on failure, optionally every step | `_capture`, `screenshot_every_step` | B, E2E |
| Trace for failed tests | tracing per attempt, saved only on failure (suppressed with a stated reason if credentials were typed) | E2E |
| Video (optional per project) | `video_enabled` | code/UI |
| Console logs (errors/warnings) | `PageTelemetry`, `console_log` evidence | B |
| Network logs (failed requests, status codes) | `network_log` evidence (failures, API calls, scope blocks) | B |
| Retries with configurable policy; original result preserved | `retries`, `retry_on`; each attempt is its own row (`attempt`, `is_final`) | code, UI |
| Global and per-step timeouts | `test_timeout_ms`, `step_timeout_ms`, `navigation_timeout_ms` | code |
| Parallelism with configurable worker limit | asyncio semaphore `workers` (capped by plan) | E2E |
| Test data isolation | `{{unique.*}}` per execution; session-ending tests get their own login | B (`test_session_ending_tests_do_not_break_parallel_tests`) |

## §9 Execution result schema

`schemas/domain.py:ExecutionResult` with run_id, test_id, status, duration_ms, failed_step, expected, actual, error_type (Application/Assertion/Environment/Locator/Timeout/Unknown, plus Authentication and Scope), severity, evidence, confidence, timestamp, environment. It is persisted in `test_results` and exported as `normalized_results.json`. Verified by I.

## §10 LLM failure analysis

| Requirement | Implementation | Verified |
|---|---|---|
| Structured results and evidence only, not raw system data | `analyzer.failure_context` (redacted, PII-scrubbed) | U |
| Plain-language summary; expected vs actual | `FailureAnalysisOutput.summary/expected_vs_actual` | I |
| Inspect screenshots, trace metadata, console, network | failure-screenshot sent to the vision model when configured; console, network, page text, evidence list | code |
| Classify: application / test / environment / auth / locator / inconclusive | `FailureClassification` | U, I |
| Root-cause hypothesis with evidence references | `root_cause_hypothesis`, `evidence_refs` | I |
| Developer/QA remediation | `recommendations` (grouped in the UI and report) | E2E |
| Detect repeated failures with a common cause | deterministic `failure_signature` clusters + LLM clusters | E2E (3 clusters found) |
| Identify missing coverage | `analyzer.missing_coverage` + LLM | E2E |
| Confidence; uncertain conclusions marked | `confidence`, `is_uncertain`, `uncertain_conclusions` | I |
| Never claim a bug is fixed | prompt rule + `no_fix_claims` sanitizer; comparison wording "passed after failure" | U, I |
| Groq free API for testing (since upgraded to GPT-4o mini) | default provider OpenAI `gpt-4o-mini` with full, untrimmed context; Groq still supported via `LLM_COMPACT_CONTEXT=true`; any OpenAI-compatible endpoint | U (mock provider), `scripts/llm_smoke_test.py` (live) |

## §11 Final report

All ten sections are present in `reports/builder.py` (JSON) and `templates/report.html` (PDF): Executive Summary, Coverage, Result Summary, Failures, Severity, Root-Cause Analysis, Recommendations, Regression History, Artifacts, AI Audit. Observed sections are labelled **OBSERVED** and AI sections **AI-INFERRED**. Verified by I and by reviewing the rendered PDF.

## §12 Client dashboard

| Feature | Location (frontend) |
|---|---|
| Sign up / login | `app/signup`, `app/login` |
| Create project; add URL | `app/projects` |
| Configure environment & authentication | `projects/[id]/setup` |
| Define allowed domains / scope | `setup` → Target scope |
| Upload requirements | `projects/[id]/requirements` |
| Generate test plan | `projects/[id]/tests` → Generate |
| Review / edit / approve | `tests` list + `tests/[testId]` (visual step editor, versions) |
| Start test run | `projects/[id]/runs` → Start |
| Live run progress | `runs/[runId]` (polling progress and pipeline jobs) |
| Test-case result table | `runs/[runId]` |
| Failure details & evidence viewer | Result modal (screenshots, logs, DOM, trace/video download) |
| AI analysis & recommendations | `runs/[runId]` (clearly labelled AI) |
| Run history & regression comparison | `runs` (trend chart + compare) and `runs/[runId]?compare=` |
| Export PDF/JSON | run page, `reports` |
| API key / integration settings | `app/settings` (API keys, webhooks, usage, audit, members) |

All exercised with Playwright against the production build (UI).

## §13 Security & data protection

| Requirement | Implementation | Verified |
|---|---|---|
| Treat URLs, credentials, code, logs, screenshots as confidential | authenticated evidence download, private object keys, RBAC on every endpoint | I |
| Encrypt secrets at rest and in transit; prefer a secret manager | Fernet-encrypted `secrets` table or HashiCorp Vault backend; TLS at ingress (HSTS in production); optional S3 SSE | I |
| No passwords/tokens/cookies to the LLM | placeholders; `redact_obj`/`redact_text` at context build and at the client boundary | U |
| Short-lived credentials/tokens | 15-min access JWT, rotating refresh (httpOnly cookie, reuse detection), 30-min cached auth sessions, expiry job | I |
| Isolate each client's execution | per-run browser, per-test context, per-tenant queues possible | B |
| Strict domain allowlists | `services/scope.py` guard on every request, target validation, SSRF protection | U, B |
| RBAC for org/project members | owner/admin/editor/viewer + project overrides | I |
| Audit trail | `audit()` on generation, approvals, edits, runs, reports, credentials, authorization, access | I, UI |
| Configurable retention and deletion | org/project `retention_days`, nightly `retention_cleanup`, project hard delete | code |
| Redact secrets/PII from logs before LLM | `RedactingJsonFormatter`, secret registry | U |
| Explicit authorization before testing | `POST /targets/{id}/authorize` required for discovery, credential tests, runs; revoked on scope change | I |
| Destructive tests marked and disabled by default | validator detection, `is_enabled=False`, admin-only enable/include | U, E2E |
| (extra) Login lockout, rate limits, security headers, API keys hashed | `routes/auth.py`, `deps.hit_rate_limit`, middleware | — |

## §14 AI guardrails

| Guardrail | Implementation |
|---|---|
| AI tests are drafts until validated | status `draft`, `validated_at`; approval requires validation with no blocking issues |
| No invented elements without an "inferred" label | validator marks steps and lists `inferred_items` (I: `test_ai_generation_validation_pipeline`) |
| Surface requirement conflicts | `requirement_conflicts` → validation output, per-test `conflicts`, dashboard banner |
| Source + confidence on every test | required schema fields; confidence penalized for inferred items |
| Retain prompt/context version | `AIGeneration` (prompt version/hash, context hash, stored context/output); `TestCaseVersion.prompt_version` |
| Structured JSON schemas validated before storing | Pydantic; invalid output rejected and counted |
| No shell commands or unrestricted network for the LLM | the LLM has no tools; closed step DSL; scope guard |
| Execution tools narrowly scoped | `schemas/domain.py:ALL_ACTIONS` (U: unknown actions rejected) |

## §15 API modules

| Module | Endpoints (prefix `/api/v1`) |
|---|---|
| Auth | `/auth/signup`, `/auth/login`, `/auth/refresh`, `/auth/logout`, `/auth/me`; RBAC in `deps.py` |
| Projects | `GET/POST /projects`, `GET/PATCH/DELETE /projects/{id}`, `/projects/{id}/overview`, `/members` |
| Targets | `/projects/{id}/environments`, `/projects/{id}/targets`, `/targets/{id}` (scope), `/authorize`, `/verify` |
| Credentials | `/projects/{id}/credentials`, `PUT /credentials/{id}` (rotate), `/credentials/{id}/test` (auth session setup) |
| Discovery | `POST /projects/{id}/discovery`, `/discovery/{id}` (status), `/app-map`, `/pages`, `/cancel` |
| Test generation | `/tests/generate`, `/tests/regenerate`, `/tests/{id}/approve`, `PATCH /tests/{id}` (edit), `/tests/deduplicate`, bulk approve, versions |
| Runs | `POST /projects/{id}/runs`, `/runs/{id}/cancel`, `/progress`, `/resume`, `/rerun`, `GET /projects/{id}/runs` (history), `/compare` |
| Results | `/runs/{id}/results`, `/results/{id}` (steps, evidence metadata), `/evidence/{id}`, `/evidence/{id}/download` |
| AI analysis | `/runs/{id}/analyze`, `/results/{id}/analyze`, `/runs/{id}/analysis`, `/runs/{id}/recommendations` |
| Reports | `POST /runs/{id}/reports`, `/reports/{id}/download?format=pdf\|json`, `/projects/{id}/reports` |
| Integrations | `/webhooks` CRUD, test, deliveries; `/integrations` (Jira/GitHub/Slack listed as planned) |
| Usage/Billing | `/usage` (runs, AI usage, execution minutes, plan limits), `/usage/records`; limits enforced (HTTP 402) |

## §16 Data model

All 21 listed tables exist (`alembic/versions/0001_initial_schema.py`): users, organizations, projects, environments, targets, credentials, discovery_runs, application_pages, application_elements, requirements, test_cases, test_case_versions, test_runs, test_results, step_results, evidence_artifacts, ai_analyses, recommendations, reports, audit_logs, usage_records.

Supporting tables: memberships, project_members, refresh_tokens, api_keys, secrets, auth_sessions, ai_generations, jobs, webhooks, webhook_deliveries.

## §17 Queue / workflow

| Requirement | Implementation |
|---|---|
| Asynchronous jobs, never one synchronous HTTP request | API only creates and enqueues jobs |
| DISCOVERY → TEST_GENERATION → TEST_VALIDATION; TEST_EXECUTION → RESULT_NORMALIZATION → FAILURE_ANALYSIS → REPORT_GENERATION | `workers/handlers.py` (chained with correlation IDs) |
| Idempotent where practical | idempotency keys; handlers skip already-recorded work; `acks_late` redelivery safe |
| Status state machine | `JOB_TRANSITIONS` + `history` |
| Retry policy | per-type `max_attempts`, exponential backoff, non-retryable errors, watchdog |
| Correlation ID | request header → job → run → logs → audit |

## §18 MVP scope / §19 Definition of Done

| DoD item | Evidence |
|---|---|
| New client creates a project and submits an authorized URL | I, E2E, UI |
| Discovery within a configurable scope | B, E2E |
| Structured test cases with steps and expected results | I, E2E |
| Review/edit/approve | I (`test_edit_creates_version_and_resets_approval`), UI |
| Approved tests execute in an isolated browser | B, E2E |
| Step-level results and evidence | E2E, UI |
| Normalized test-run result | I |
| LLM analyzes failures with structured evidence | I (fake provider), U (client) |
| Report separates observed facts from AI hypotheses | I, PDF review |
| Run history and comparison | E2E (rerun + compare), UI |
| Secrets not exposed in logs/reports | I, U |
| A failed test can be re-run independently | `rerun mode=selected` (UI "Re-run this test") |
| Partial failure without losing completed results | I (`missing_filled`), per-attempt persistence |

## §20 Two modes

Mode A (discover and test) and Mode B (requirements + application context): `Project.mode` switches automatically when requirements are added. Requirements feed generation and conflict detection.

## §22 Development sequence

Followed in order: skeleton → targets/allowlist → discovery/App Map → Playwright execution → Test Case schema → LLM generation → review UI → wiring → evidence and normalization → failure analysis → report/history UI → hardening (audit, rate limits, usage). Step 25 (pilot projects compared with manual QA suites) is a client activity after delivery.

## §23 Example end-to-end run

Reproduced with the bundled demo shop. The steps match the spec's stages: input (URL, environment, secure auth) → discovery (login → dashboard → products → cart → checkout mapped) → generation → validation (duplicates removed, assumptions flagged) → execution (isolated Chromium) → evidence → analysis → report → regression re-run and comparison.

## §24 Engineering acceptance criteria

| Criterion | Enforcement | Verified |
|---|---|---|
| No run can escape the allowlist | request guard + validator + target validation | U, B |
| Stable test ID and version per generated test | `test_key` + immutable `test_case_versions` (DB trigger) | I |
| Every result traceable to a test-case version | `test_results.test_case_version_id` (NOT NULL FK), pinned per run | I |
| Every failed test has evidence or an explicit reason | `evidence_unavailable_reason`; normalization reports anomalies | I |
| AI analysis cannot overwrite raw results | separate tables + `protect_finalized_test_results` trigger | I |
| AI recommendations stored separately | `recommendations`, `ai_analyses` | I |
| Resume/retry without corrupting completed results | `resume` executes only missing tests with new attempt numbers | E2E (Docker: cancelled at 8/61 → resumed 53; completed results unchanged) |
| Client secrets never in normal logs | redacting formatter + secret registry | U |
| Cancel a running job safely | `cancel` → cooperative checks between steps/tests → remaining tests SKIPPED → normalized report | I |
| Dashboard shows progress for long jobs | `/runs/{id}/progress`, job progress for discovery/generation | UI |
| Report generation works when tests fail | report built from whatever exists; PDF failure still leaves JSON | I, E2E |
| All critical actions audit-logged | see §13 | I |

## §25 Future enhancements

Out of scope for this delivery. Partially available already: API test generation from OpenAPI/Postman, webhooks (Slack via incoming-webhook URL), cross-browser selection, regression tests derived from failures.
