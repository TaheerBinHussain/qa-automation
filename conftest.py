"""Tests run from backend/ only. Started from the project root, pytest imports the app before backend/tests/conftest.py
and the app's database settings are not the test database's: on 2026-10-04 this dropped the real database."""
import pytest


def pytest_configure(config):
    raise pytest.UsageError("Run the tests from backend/:  cd backend && pytest")
