"""Execution Adapter interface.

The rest of the platform talks only to this interface, so another engine
(e.g. a hosted browser grid, Selenium Grid, or a vendor cloud) can be added
later without changing orchestration, storage, analysis or reporting.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from app.services.execution.browser import AuthConfig
from app.services.scope import Scope


@dataclass
class ExecutableTest:
    test_case_id: str
    version_id: str
    test_key: str
    version: int
    title: str
    category: str
    priority: str
    steps: list[dict]
    test_data: dict
    expected_result: str
    target_url: str
    requires_auth: bool
    is_destructive: bool
    start_attempt: int = 1  # >1 when resuming a run where earlier attempts are already recorded
    tags: list[str] = field(default_factory=list)
    safety_skip: str = ""  # safe mode decided this test must not run on the target (reason)
    block_writes: bool = False  # safe mode: runs, but no data-sending request may leave the browser
    no_retry: bool = False  # submits a form: a retry would submit it again


@dataclass
class ExecutionSettings:
    browser: str = "chromium"
    viewport: tuple[int, int] = (1366, 768)
    workers: int = 2
    retries: int = 1
    retry_on: list[str] = field(default_factory=lambda: ["Timeout", "Environment"])
    step_timeout_ms: int = 10000
    test_timeout_ms: int = 120000
    navigation_timeout_ms: int = 30000
    screenshot_every_step: bool = False
    trace_on_failure: bool = True
    video_enabled: bool = False
    allow_destructive: bool = False
    origin_rules: dict = field(default_factory=dict)  # project.settings["origin_rules"], see execution/origin.py
    # Minimum gap between starting two browser sessions in a run. Many fresh sessions in a burst look like a bot
    # and get rate limited (e.g. Shopify answering its own telemetry with 503), so sessions are paced.
    session_spacing_ms: int = 1500
    user_agent_suffix: str = ""  # optional identifier appended to the user agent, e.g. for allowlisting
    locale: str = "en-US"
    test_email: str = ""  # safe mode: {{unique.email}} uses this address (plus-addressed per execution)
    # How cookie banners, popups and age gates are handled (execution/overlays.py), same as discovery.
    overlays: dict = field(default_factory=dict)
    # Re-run a failing test once before a failure can be confirmed (never for tests that must not repeat).
    confirm_failures: bool = True
    # "production": a test that sends data is never repeated, even to confirm a failure (it stays "not checked").
    environment_type: str = "production"
    # Errors each page had before any test acted, learned during discovery (execution/baseline.py).
    baseline: dict = field(default_factory=dict)


# Evidence sink: (test_key, attempt, kind, data, content_type, step_index, meta) -> {"artifact_id", "kind", "object_key"}
EvidenceSink = Callable[[str, int, str, bytes, str, int | None, dict], Awaitable[dict]]
# Result sink: persists a finished attempt immediately (partial-failure safe).
ResultSink = Callable[[ExecutableTest, dict], Awaitable[None]]


@dataclass
class ExecutionContext:
    run_id: str
    run_key: str
    base_url: str
    scope: Scope
    settings: ExecutionSettings
    evidence_sink: EvidenceSink
    result_sink: ResultSink
    is_cancelled: Callable[[], bool]
    auth: AuthConfig | None = None
    auth_storage_state: dict | None = None
    auth_error: str = ""
    env_vars: dict[str, Any] = field(default_factory=dict)
    progress: Callable[[str], Awaitable[None]] | None = None
    profile: str = ""  # browser x screen-size profile of this pass ('' = the run's single default profile)
    # Record login: what happened to the signed-in session during the run (renewed / lost), for the run's validity.
    session_log: list[dict] = field(default_factory=list)
    session_lost: bool = False


class ExecutionAdapter(ABC):
    name: str = "abstract"

    @abstractmethod
    async def execute(self, tests: list[ExecutableTest], ctx: ExecutionContext) -> None:
        """Execute tests, calling ctx.result_sink for every attempt as soon as it finishes."""


def get_adapter(name: str = "playwright") -> ExecutionAdapter:
    if name == "playwright":
        from app.services.execution.playwright_adapter import PlaywrightAdapter

        return PlaywrightAdapter()
    raise ValueError(f"Unknown execution adapter: {name}")
