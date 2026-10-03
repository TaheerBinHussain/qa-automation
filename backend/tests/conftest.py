import json
import os
from pathlib import Path

import pytest

# Tests use a dedicated database and local object storage; never the dev/prod stores.
os.environ.setdefault("DATABASE_URL", os.environ.get("TEST_DATABASE_URL", "postgresql+psycopg://qa:qa@localhost:5433/qa_test"))
os.environ.setdefault("STORAGE_BACKEND", "local")
os.environ.setdefault("STORAGE_LOCAL_PATH", "/tmp/qa-platform-test-objects")
os.environ.setdefault("LLM_PROVIDER", "heuristic")
os.environ.setdefault("SECRET_KEY", "test-secret-key-please-change-0123456789")
os.environ.setdefault("CELERY_ALWAYS_EAGER", "false")
os.environ.setdefault("RATE_LIMIT_AUTH_PER_MINUTE", "1000")

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session")
def app_map() -> dict:
    return json.loads((FIXTURES / "demo_app_map.json").read_text())
