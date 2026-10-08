# AI-Powered QA Automation Platform

A SaaS platform that automates most of the manual QA lifecycle for web applications: it **discovers** an application inside an authorized scope, **generates** structured test cases with an LLM (validated against what was actually observed), **executes** them in isolated Playwright browsers, **collects evidence**, **analyzes failures** with an LLM, and produces a **final report** that keeps observed facts separate from AI hypotheses.

Built from `AI_QA_Automation_Product_Requirements.docx` (v1.0). Every requirement is mapped to its implementation and verification in [`docs/REQUIREMENTS_TRACEABILITY.md`](docs/REQUIREMENTS_TRACEABILITY.md).

---

## Quick start (Docker)

```bash
cp .env.example .env
# fill SECRET_KEY and ENCRYPTION_KEY (commands are in the file) and OPENAI_API_KEY
docker-compose up -d --build
```

| Service | URL |
|---|---|
| Dashboard | http://localhost:3000 |
| API + OpenAPI docs | http://localhost:8000/docs |
| Health / readiness / Prometheus metrics | `/health`, `/ready`, `/metrics` on :8000 |
| Demo target app (intentionally buggy shop) | http://localhost:8088 — use **`http://demo-app:8088/`** as the target URL inside Docker |

**Try it:** sign up → *New project* with URL `http://demo-app:8088/` → *Setup & scope*: confirm authorization and add a *Login form* credential (`demo@example.com` / `demo1234`, login URL `http://demo-app:8088/login`) → *Discovery* → *Start discovery* (with "Generate tests when done") → *Test cases*: select and approve → *Runs*: start a run → open the run for results, evidence, AI analysis and the PDF/JSON report.

Or run the whole flow from the command line:

```bash
cd backend && python scripts/e2e_demo.py --target http://demo-app:8088/
```

The demo shop contains five planted defects. The platform finds all five (a server 500 on registration, a 500 on search with quotes, a JavaScript error on Contact, a missing image on About, and a quantity field that accepts 0), with no false positives. The quantity one is reported as an *uncertain* hypothesis because its expected behaviour is inferred rather than observed.

### LLM configuration

The platform uses **OpenAI GPT-4o mini** by default. Set `OPENAI_API_KEY` in `.env`, then check it end to end:

```bash
cd backend && .venv/bin/python scripts/llm_smoke_test.py   # key + billing, JSON mode, a ~40k-token prompt, screenshot input
```

- **Full context, no trimming.** With `LLM_COMPACT_CONTEXT=false` (the default), the model receives the complete Application Map for each page batch, every requirement, all previous failures, and the complete failure evidence. That includes every element, state, heading, validation message and the page text at the point of failure. Trimming only happens if one request would overflow the 128k-token context window. When that happens it is logged and added to the generation's coverage notes, so it never happens silently.
- **Limits used:** 128,000-token context window, 16,384 output tokens. A rate limiter shared by all workers keeps calls under `LLM_REQUESTS_PER_MINUTE` / `LLM_TOKENS_PER_MINUTE`; 429s wait for OpenAI's retry hint, transient errors back off exponentially.
- **Per-stage models:** `LLM_MODEL` is the default; `LLM_MODEL_GENERATION`, `LLM_MODEL_DISCOVERY`, `LLM_MODEL_ANALYSIS`, `LLM_MODEL_RUN_ANALYSIS` override it per stage.
- **Structured outputs:** every stage sends its JSON schema and validates the answer (one repair round), cached for identical prompts (`LLM_CACHE_*`). Tokens and estimated cost are logged per call and shown per run in the report.
- **Cost controls (per project):** `ai_budget_usd_per_run` (default $0.25) caps a run's AI spend: its failure/run analysis plus the generation job that produced its tests, the first time those tests run. Before each paid call the worst-case cost (prompt + full output allowance) is checked against what is left; a call that might cross the limit is not made, and the report says what was skipped and why. `max_ai_tests_per_run` (default 30) caps AI-generated tests per generation. Cache hits are free: generation is cached by the discovered site (not by the changing list of existing tests), and failure analysis by the failure itself (not by timings, evidence ids or screenshots), so a repeat run on the same site with the same failures costs nothing. Stable prompt parts come first so OpenAI's automatic prompt caching bills them at half price. Models without a price in `LLM_PRICES`/built-in table cannot be budgeted and are not called.
- **No silent fallback:** there is no backup provider. A failed call is recorded and listed in the report; affected conclusions are marked "needs review".
- **Screenshots:** `LLM_VISION_MODEL=gpt-4o-mini` lets failure analysis look at the failure screenshot.

**Safe mode for live sites.** Every project has an environment type (Settings → Live-site safety; `production` by default). On production, tests that log in, send security probes or create data (subscriptions, messages, accounts) are skipped unless an admin opts in; forms submitted with invalid or empty data are still tested but nothing they send leaves the browser (opt-in to let it through, then capped at 5 per run); `{{unique.email}}` uses the configured test email (plus-addressed per execution); tests that submit a form are never retried; discovery is paced (1.5 s between page loads, 8 exploratory clicks per page). Skipped tests and their reasons are listed in the report.

**Without a key the platform still works end-to-end.** A deterministic rule-based generator and analyzer take over, and everything they produce is labelled `heuristic / rule-engine`, so nobody mistakes it for LLM output.

---

## Architecture

```
┌──────────────┐   HTTPS    ┌────────────────────────── API gateway (FastAPI) ─────────────────────────┐
│  Dashboard   │──────────▶ │ auth (JWT + rotating refresh cookie, API keys) · RBAC · rate limits ·    │
│  (Next.js)   │            │ correlation IDs · audit log · projects/targets/credentials/discovery/    │
└──────────────┘            │ tests/runs/results/analysis/reports/integrations/usage                   │
                            └──────────────┬───────────────────────────────────────────────────────────┘
                                           │ jobs (never run the workflow inside an HTTP request)
                         Redis ◀───────────┘
                           │  Celery workers (acks-late, idempotent handlers, retry w/ backoff, watchdog)
   DISCOVERY ─▶ TEST_GENERATION ─▶ TEST_VALIDATION          TEST_EXECUTION ─▶ RESULT_NORMALIZATION ─▶ FAILURE_ANALYSIS ─▶ REPORT_GENERATION
   (crawler)    (LLM + rules)      (map check, dedupe)      (Execution Adapter → Playwright)      (AI, separate tables)   (JSON + PDF)
                           │                                          │
            PostgreSQL (data model, immutability triggers)   Object storage (S3/SeaweedFS: screenshots, traces, video, logs, reports, AI context)
                                                            Secret store (encrypted table or HashiCorp Vault)
```

| Path | What it is |
|---|---|
| `backend/app/api/routes/` | REST modules: auth, org (members, API keys, usage, audit), projects (environments, targets, credentials), design (requirements, discovery, tests), runs (runs, results, evidence, analysis, reports, jobs), integrations |
| `backend/app/services/discovery/` | Discovery engine and in-page extraction that builds the Application Map |
| `backend/app/services/generation/` | LLM generator, rule-based generator, validator/deduplicator |
| `backend/app/services/execution/` | `ExecutionAdapter` interface, Playwright adapter, step DSL, browser isolation and scope guard, result normalizer |
| `backend/app/services/analysis/` | Failure and run analysis with guardrails |
| `backend/app/services/reports/` | Report data, HTML→PDF rendering, run comparison |
| `backend/app/services/llm/` | OpenAI-compatible client, versioned prompts, reproducibility records |
| `backend/app/services/inputs/` | Requirements docs, OpenAPI/Postman, manual test import, code-zip context |
| `backend/app/workers/` | Celery app, job runner (state machine and retries), pipeline handlers |
| `backend/alembic/` | Migrations, including DB triggers that make observed results immutable |
| `frontend/` | Next.js dashboard |
| `demo-app/` | Sample target application with planted defects |

### Key design decisions

- **AI output is never trusted blindly.**
  - Every LLM response must be JSON and pass a Pydantic schema before it is stored. Invalid tests are rejected and counted.
  - Elements the AI references but the Application Map does not contain are labelled `inferred`.
  - Tests stay drafts until a human approves them.
  - Each generation stores its prompt version and hash, model, context hash, and the exact redacted context and raw output.
- **Facts and hypotheses are separated in storage.**
  - `test_results` and `step_results` are observed facts. PostgreSQL triggers block any change once they are finalized.
  - AI conclusions live only in `ai_analyses` and `recommendations`.
- **Scope cannot be escaped.** Every browser request goes through an allowlist guard. It blocks other hosts, cloud-metadata IPs, non-HTTP schemes and excluded paths, and records each blocked request. API test requests are scope-checked, including their redirects.
- **The LLM has no tools.** It receives redacted text (and optionally a screenshot) and can only return JSON. Tests can only use a closed set of about 40 actions: no JavaScript evaluation, no shell, no filesystem.
- **Partial failure is safe.**
  - Each test attempt is persisted the moment it finishes.
  - Jobs are acknowledged late and are idempotent, so redelivery never duplicates results.
  - Resume runs only the tests that are missing a result.
  - Missing results become `BLOCKED` with an explicit reason, and a report is still produced.

---

## How testing is organised (test conditions → test cases → checks)

| Term | Meaning | Example |
|---|---|---|
| **Test condition** | *What* is verified | "Verify email format validation" |
| **Test case** | A specific scenario with input and expected result | "Invalid email — input `ali@` — expect 'Invalid email format'" |
| **Check** | One verification performed inside a test case | "the error message is shown", "no server error", "WCAG rule `color-contrast` passes" |

- **Every check runs.** A failed check does not stop the other checks in the same test case, so one run shows every problem. Only a failed *action* (for example, a button that cannot be clicked) stops a test case.
- **Every result is counted per test case:** checks performed, passed, failed and not reached, plus exactly which checks failed and why.
- **Audits count their individual checks.** Every WCAG rule, SEO item, security header, link and image is its own check.
- **Coverage per site includes:**
  - interactive behaviour learned during discovery (dialogs, filters, carts, calls-to-action)
  - forms and validation
  - navigation and in-page links
  - contact links
  - access control and sessions
  - layout on 4 screen sizes
  - accessibility (WCAG 2.1 AA, using axe-core)
  - keyboard access
  - performance budget
  - SEO
  - security headers
  - broken links and images
  - error pages

  On top of those, the AI writes additional test cases from three angles: user journeys, edge cases, and content/mobile.

**Requirements vs. existing test cases.**
- **Requirements** (PRDs, user stories, acceptance criteria) describe what the app *should* do. The AI designs test conditions and test cases from them.
- **Test cases you already have** go in as *Existing test cases*: a CSV/JSON with the columns `Test Condition, Test Case, Input, Expected Result` (a template is on the Requirements page). Each row is imported, and the AI converts it into executable browser steps against the discovered site.

**Testing a site that is not deployed yet.** Choose *Website code (.zip)* when creating a project, or use *Setup → Website code*.
- **What works:** static sites and front-end build output (`dist/`, `build/`, `out/`). They are hosted in an isolated preview sandbox (`preview` service, ports 9100–9139), and every test runs against the preview.
- **What is refused:** un-built source and server applications. Uploaded code is never executed; the upload explains why and suggests deploying to a staging URL instead.

**Which AI model?** The default is GPT-4o mini ($0.15 input / $0.60 output per million tokens). With full context, a test-plan generation for a 25-page site is roughly 6–10 calls at 15–40k input tokens each, which comes to a few cents. A failure analysis with a screenshot costs well under a cent. Test quality scales with the model, and any OpenAI-compatible model can be configured through `LLM_BASE_URL` / `LLM_MODEL`.

## Using the platform

1. **Setup & scope.** Add environments (base URL, browser, viewport), the target URL, allowed domains, excluded paths and crawl limits.
   - An admin must **confirm authorization**; the confirmation is audit-logged with user, time and IP. Changing the scope clears it.
   - Optionally verify domain ownership with a `/.well-known/qa-platform-verification.txt` token.
2. **Credentials** are write-only. Supported types: login form, HTTP Basic, bearer/API token, cookies, Playwright storage state.
   - *Test login* creates a short-lived (30 min) encrypted session.
   - Tests reference credentials only as `{{credential.username}}` / `{{credential.password}}`.
3. **Requirements (Mode B).** Upload PRDs or user stories (PDF, DOCX, MD, TXT, HTML, JSON), OpenAPI/Swagger/Postman specs (turned into API tests), manual test cases (CSV/JSON, converted into executable drafts), or a source-code `.zip` (routes, fields and validation rules are extracted read-only). Conflicts between requirements and observed behaviour are surfaced, never resolved silently.
4. **Discovery** runs in two phases (anonymous, then authenticated), respects robots.txt, probes form validation inside the browser without submitting, skips destructive controls and logout links, and verifies which pages really require login.
5. **Generate the test plan.** The LLM produces tests in page batches (full context per batch), plus optional rule-based baseline coverage. Validation, deduplication and prioritization follow automatically.
6. **Review:** edit steps visually or as JSON (each save is a new immutable version and returns the test to draft), approve in bulk, and enable destructive tests (admins only).
7. **Run.** Tests execute in parallel, each in its own isolated browser context.
   - Transient failures are retried, and every attempt is kept.
   - Evidence: a screenshot on failure (password fields masked), a trace, console and network logs, and a DOM snapshot. Optional: a screenshot per step and video.
   - Live progress, cancel and resume are available.
8. **Results:** a table with an evidence viewer, AI analysis, grouped recommendations, re-run of failed, selected or all tests, run-to-run comparison, and PDF/JSON export.

### API / CI usage

```bash
# create an API key under Organization → API keys, then:
curl -H "X-API-Key: $KEY" -X POST http://localhost:8000/api/v1/projects/$PROJECT/runs -H 'Content-Type: application/json' -d '{}'
curl -H "X-API-Key: $KEY" http://localhost:8000/api/v1/runs/$RUN/progress
```

Webhooks (`run.completed`, `report.ready`, and others) are signed with `X-QA-Signature: sha256=HMAC(body)`.

---

## Local development

```bash
docker-compose up -d postgres redis objectstore          # infra on ports 5433 / 6380 / 9000
cd backend && python3.12 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/playwright install chromium
cp ../.env.example .env   # fill SECRET_KEY / ENCRYPTION_KEY; DATABASE_URL=postgresql+psycopg://qa:qa@localhost:5433/qa, REDIS_URL=redis://localhost:6380/0
.venv/bin/alembic upgrade head
.venv/bin/uvicorn app.main:app --reload --port 8000
.venv/bin/celery -A app.workers.celery_app worker -Q default,execution --loglevel=INFO
.venv/bin/celery -A app.workers.celery_app beat          # retention, session expiry, watchdog
cd ../frontend && npm install && npm run dev             # http://localhost:3000
```

### Tests

```bash
cd backend
.venv/bin/python -m pytest -q -m "not integration and not browser"   # unit
.venv/bin/python -m pytest -q -m integration   # needs Postgres (TEST_DATABASE_URL, default …:5433/qa_test)
.venv/bin/python -m pytest -q -m browser       # real Chromium against the demo app
cd ../frontend && npm run typecheck && npm run lint && npm run build
```

There are 73 backend tests (58 unit, 9 integration, 6 browser). The unit tests cover redaction, scope/SSRF protection, the schemas and step DSL, error classification, the generators and validator, input parsers, and the LLM client (retries, JSON repair, redaction at the boundary, no tools, GPT-4o mini limits, quota errors, full vs compact context). The integration tests cover auth rotation and reuse detection, RBAC, secrets never being exposed, authorization gating, the AI pipeline (invalid output rejected, inferred items labelled), the immutability triggers, partial-failure normalization, reports, versioning and cancellation. The browser tests cover async XHR 500 detection, scope blocking, parallel session isolation and the crawler. CI is in `.github/workflows/ci.yml`.

---

## Production deployment notes

- **TLS** terminates at your ingress or load balancer. Set `ENVIRONMENT=production`, which enables secure cookies, HSTS and HTTPS-only webhooks. `ENCRYPTION_KEY` is mandatory in production.
- **Secrets:** set `SECRET_BACKEND=vault` with `VAULT_ADDR` and `VAULT_TOKEN` (KV v2) to use a dedicated secret manager. Evidence at rest: use an encrypted bucket or set `S3_SSE`.
- **Object storage:** any S3 API works (AWS S3, GCS interop, MinIO, SeaweedFS). Compose ships SeaweedFS because MinIO no longer publishes public images.
- **Scaling:** add `worker` replicas. The `execution` queue can run on dedicated browser nodes (`-Q execution`). For strict per-tenant isolation, run one execution worker pool per tenant queue. Each run already gets its own browser process and each test its own context.
- **Scheduled jobs:** exactly one `scheduler` (Celery beat) instance runs retention cleanup, auth-session expiry and the stuck-job watchdog.
- **Plans and limits** are in `app/services/usage.py` (`PLAN_LIMITS`). Usage is metered per organization (runs, discovery, AI tokens and calls, execution time, tests), but there is no payment processor.

## Execution engine choice: is anything better than Playwright?

The spec (§8) asks for a recommendation. **Playwright is the right choice for this product, and there is no stronger alternative today.**

| Option | Verdict |
|---|---|
| **Playwright** (chosen) | Chromium, Firefox and WebKit from one API. Isolated contexts are cheap enough for one per test. Built-in tracing, screenshots, video, network interception (which is how the domain allowlist is enforced), storage-state auth, auto-waiting, and role/label/test-id locators that match the Application Map. Apache-2.0 licensed. |
| Selenium / WebDriver BiDi | Mature, with the largest grid and farm ecosystem, but no native tracing or network interception and slower, flakier waits. Worth adding only as a second adapter for customers who require a Selenium Grid or device farm. |
| Cypress | Single tab and same-origin constraints, and parallelism is paid. Poorly suited to arbitrary third-party apps and multi-domain login flows. |
| Puppeteer | Chromium-focused, and a subset of Playwright's capabilities. |
| WebdriverIO / TestCafe | Wrappers with smaller ecosystems. They add nothing this platform needs. |
| Hosted clouds (BrowserStack, Sauce Labs, LambdaTest) | These are infrastructure, not a different engine, and most can run Playwright. Adopt later for the device and browser matrix. |

Playwright is wrapped behind `ExecutionAdapter` (`app/services/execution/adapter.py`), so a Selenium-Grid or cloud adapter can be added later without changing orchestration, storage, analysis or reporting.

## Known limitations (per spec §18 / §20)

- A URL alone cannot reveal every business rule. Expected results that were not observed are labelled `inferred` and carry lower confidence. Uploading requirements (Mode B) is how to get higher coverage.
- Deferred by the spec: deep source-code analysis (the code zip gives lightweight context only), database/schema validation, native mobile, load testing, visual regression, autonomous code patching, full Jira/Linear/Azure integrations, and enterprise SSO/SCIM.
- The optional vector store from §3 is not included. Historical context (previous failures, existing tests) comes from PostgreSQL.
- Traces are suppressed for tests that type stored credentials, because Playwright traces record typed values. The report states this as the reason the evidence is unavailable.
