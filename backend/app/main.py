"""FastAPI application: API gateway with auth, RBAC, rate limiting, correlation IDs, metrics and security headers."""
from __future__ import annotations

import logging
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest
from sqlalchemy import text

from app.api.deps import client_ip, hit_rate_limit
from app.api.routes import auth, design, integrations, org, projects, recordings, runs
from app.core.config import settings
from app.core.logging import configure_logging, correlation_id_var
from app.db.session import SessionLocal

configure_logging(settings.log_level)
logger = logging.getLogger("api")

REQUESTS = Counter("qa_http_requests_total", "HTTP requests", ["method", "route", "status"])
LATENCY = Histogram("qa_http_request_seconds", "HTTP request latency", ["method", "route"])

app = FastAPI(
    title="AI QA Automation Platform API",
    version="1.0.0",
    description="Discovery, AI test generation, Playwright execution, failure analysis and reporting.",
    docs_url="/docs",
    openapi_url="/openapi.json",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["Authorization", "Content-Type", "X-API-Key", "X-Correlation-ID", "Idempotency-Key"],
    expose_headers=["X-Correlation-ID", "Content-Disposition", "X-Page-Url", "X-Steps"],
)


@app.middleware("http")
async def request_context(request: Request, call_next):
    cid = request.headers.get("x-correlation-id") or uuid.uuid4().hex
    if not all(c.isalnum() or c in "-_" for c in cid) or len(cid) > 64:
        cid = uuid.uuid4().hex
    correlation_id_var.set(cid)
    path = request.url.path
    if path.startswith(settings.api_prefix) and not path.startswith(f"{settings.api_prefix}/auth"):
        who = request.headers.get("x-api-key", "")[:12] or request.headers.get("authorization", "")[-16:] or client_ip(request)
        if hit_rate_limit(f"api:{who}", settings.rate_limit_api_per_minute):
            return JSONResponse({"detail": "Rate limit exceeded"}, status_code=429, headers={"Retry-After": "60",
                                                                                              "X-Correlation-ID": cid})
    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        logger.exception("unhandled error on %s %s", request.method, path)
        response = JSONResponse({"detail": "Internal server error", "correlation_id": cid}, status_code=500)
    route = request.scope.get("route")
    route_path = getattr(route, "path", "unmatched")
    REQUESTS.labels(request.method, route_path, response.status_code).inc()
    LATENCY.labels(request.method, route_path).observe(time.perf_counter() - start)
    response.headers["X-Correlation-ID"] = cid
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    if settings.environment == "production":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


for r in (auth.router, org.router, projects.router, design.router, runs.router, integrations.router,
          recordings.router):
    app.include_router(r, prefix=settings.api_prefix)


@app.get("/health", include_in_schema=False)
def health():
    return {"status": "ok"}


@app.get("/ready", include_in_schema=False)
def ready():
    checks = {}
    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as exc:
        checks["database"] = f"error: {type(exc).__name__}"
    try:
        import redis

        redis.Redis.from_url(settings.redis_url, socket_timeout=1).ping()
        checks["queue"] = "ok"
    except Exception as exc:
        checks["queue"] = f"error: {type(exc).__name__}"
    ok = all(v == "ok" for v in checks.values())
    return JSONResponse({"status": "ok" if ok else "degraded", "checks": checks}, status_code=200 if ok else 503)


JOBS = Gauge("qa_jobs_last_24h", "Pipeline jobs in the last 24h", ["job_type", "status"])
JOB_SECONDS = Gauge("qa_job_avg_duration_seconds_24h", "Average job duration (24h)", ["job_type"])
AI_TOKENS = Gauge("qa_ai_tokens_24h", "LLM tokens used in the last 24h")
EXEC_MS = Gauge("qa_execution_ms_24h", "Browser execution time in the last 24h (ms)")


def _collect_pipeline_metrics() -> None:
    from sqlalchemy import func, select

    from app.models import Job, UsageRecord

    since = text("now() - interval '24 hours'")
    with SessionLocal() as db:
        JOBS.clear()
        for jt, st, n in db.execute(select(Job.job_type, Job.status, func.count()).where(Job.created_at >= since)
                                    .group_by(Job.job_type, Job.status)):
            JOBS.labels(jt, st).set(n)
        for jt, avg in db.execute(select(Job.job_type, func.avg(func.extract("epoch", Job.finished_at - Job.started_at)))
                                  .where(Job.created_at >= since, Job.finished_at.is_not(None)).group_by(Job.job_type)):
            JOB_SECONDS.labels(jt).set(float(avg or 0))
        usage = dict(db.execute(select(UsageRecord.kind, func.sum(UsageRecord.quantity))
                                .where(UsageRecord.created_at >= since).group_by(UsageRecord.kind)).all())
        AI_TOKENS.set(int(usage.get("ai_tokens") or 0))
        EXEC_MS.set(int(usage.get("execution_ms") or 0))


@app.get("/metrics", include_in_schema=False)
def metrics():
    try:
        _collect_pipeline_metrics()
    except Exception as exc:  # metrics must never take the endpoint down
        logger.warning("pipeline metrics unavailable: %s", exc)
    return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get(f"{settings.api_prefix}/meta")
def meta():
    from app.services.llm.client import get_llm

    llm = get_llm()
    return {"version": app.version, "execution_adapter": "playwright",
            "browsers": ["chromium", "firefox", "webkit"],
            "llm": {"provider": llm.provider if llm.is_available() else "heuristic", "model": llm.model if llm.is_available() else "rule-engine",
                    "configured": llm.is_available(), "vision": llm.supports_vision},
            "secret_backend": settings.secret_backend, "storage_backend": settings.storage_backend}
