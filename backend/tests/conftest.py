import json
import os
from pathlib import Path

import pytest

# Tests use a dedicated database and local object storage; never the dev/prod stores.
# Always the test database: never inherit DATABASE_URL (a shell, a .env or a container may point it at real data).
# The test role (qa_test_runner, infra/postgres/init) owns only qa_test and cannot connect to the real database.
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL",
                                            "postgresql+psycopg://qa_test_runner:qa_test_runner@localhost:5433/qa_test")
if not os.environ["DATABASE_URL"].rsplit("/", 1)[-1].split("?")[0].endswith("_test"):
    raise RuntimeError("Refusing to run tests: the test database name must end in _test")
if "app.core.config" in __import__("sys").modules:
    # Something imported the app before this file (pytest started outside backend/): its engine may be the real one.
    raise RuntimeError("Refusing to run tests: the app was imported before tests/conftest.py; run pytest from backend/")
os.environ.setdefault("STORAGE_BACKEND", "local")
os.environ.setdefault("STORAGE_LOCAL_PATH", "/tmp/qa-platform-test-objects")
os.environ.setdefault("LLM_PROVIDER", "heuristic")
os.environ.setdefault("SECRET_KEY", "test-secret-key-please-change-0123456789")
os.environ.setdefault("CELERY_ALWAYS_EAGER", "false")
os.environ.setdefault("RATE_LIMIT_AUTH_PER_MINUTE", "1000")
# Tests create an organization per test by signing up; invite-only sign-up has its own test.
os.environ.setdefault("OPEN_SIGNUP", "true")
# Tests never wait on the LLM rate limiter (it has its own tests with a fake clock).
os.environ.setdefault("LLM_REQUESTS_PER_MINUTE", "0")
os.environ.setdefault("LLM_TOKENS_PER_MINUTE", "0")
# The prompt cache persists in the test database; tests that need it enable it explicitly.
os.environ.setdefault("LLM_CACHE_ENABLED", "false")

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session")
def app_map() -> dict:
    return json.loads((FIXTURES / "demo_app_map.json").read_text())


# ---------------------------------------------------------------- a backup of the real database before every test run
def pytest_sessionstart(session):
    """Dump the real database (qa) to <project>/backups before any test runs; refuse to run if that fails.
    QA_SKIP_PRETEST_BACKUP=1 skips it (machines without the platform's Docker stack, e.g. CI)."""
    if os.environ.get("QA_SKIP_PRETEST_BACKUP") == "1":
        return
    import subprocess
    from datetime import datetime

    root = Path(__file__).resolve().parents[2]
    out = root / "backups" / f"qa-pretest-{datetime.now():%Y%m%d-%H%M%S}.dump"
    out.parent.mkdir(exist_ok=True)
    with open(out, "wb") as fh:
        r = subprocess.run(["docker-compose", "-f", str(root / "docker-compose.yml"), "exec", "-T", "postgres",
                            "pg_dump", "-U", "qa", "-Fc", "qa"], stdout=fh, stderr=subprocess.PIPE, timeout=600)
    if r.returncode != 0 or out.stat().st_size == 0:
        out.unlink(missing_ok=True)
        raise pytest.UsageError("Pre-test backup of the real database failed: "
                                f"{r.stderr.decode(errors='replace')[:300]} (set QA_SKIP_PRETEST_BACKUP=1 only where no real database exists)")
    keep = sorted(out.parent.glob("qa-pretest-*.dump"))[:-20]  # the last 20 test-run backups
    for old in keep:
        old.unlink()
