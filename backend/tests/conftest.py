import json
import os
from pathlib import Path

import pytest

# Tests use a dedicated database and local object storage; never the dev/prod stores.
# Always the test database: never inherit DATABASE_URL (a shell, a .env or a container may point it at real data).
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "postgresql+psycopg://qa:qa@localhost:5433/qa_test")
if not os.environ["DATABASE_URL"].rsplit("/", 1)[-1].split("?")[0].endswith("_test"):
    raise RuntimeError("Refusing to run tests: the test database name must end in _test")
os.environ.setdefault("STORAGE_BACKEND", "local")
os.environ.setdefault("STORAGE_LOCAL_PATH", "/tmp/qa-platform-test-objects")
os.environ.setdefault("LLM_PROVIDER", "heuristic")
os.environ.setdefault("SECRET_KEY", "test-secret-key-please-change-0123456789")
os.environ.setdefault("CELERY_ALWAYS_EAGER", "false")
os.environ.setdefault("RATE_LIMIT_AUTH_PER_MINUTE", "1000")
# Tests never wait on the LLM rate limiter (it has its own tests with a fake clock).
os.environ.setdefault("LLM_REQUESTS_PER_MINUTE", "0")
os.environ.setdefault("LLM_TOKENS_PER_MINUTE", "0")
# The prompt cache persists in the test database; tests that need it enable it explicitly.
os.environ.setdefault("LLM_CACHE_ENABLED", "false")

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session")
def app_map() -> dict:
    return json.loads((FIXTURES / "demo_app_map.json").read_text())
