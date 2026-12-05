# backend/omweb/automation/tests/conftest.py

"""Shared pytest fixtures for automation tests.

Provides:
  * `tmp_db` — a throwaway SQLite file with migrations applied.
  * `db_config` — a DatabaseConfig bound to the temp file.
  * `uow` — a fresh UnitOfWork per test.
  * `fake_clock` — deterministic time for scheduling/lease tests.
  * `client` — an httpx AsyncClient wired to a FastAPI app with only
    the automation router (no dependency on the full omweb app).

Design notes:
  * Every fixture is async or sync-friendly; no test relies on module
    globals.
  * `tmp_db` runs Alembic migrations so tests exercise the real schema
    — this catches migration drift early, before Phase 2 adds real
    tables.
  * The app used by `client` contains ONLY the automation router so
    tests are fast and hermetic. Full-stack integration tests use the
    `full_app_client` fixture (Phase 2+).
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from omweb.automation.shared.clock import FakeClock
from omweb.automation.shared.db.session import (
    DatabaseConfig,
    create_database,
    dispose_database,
)


# ---------------------------------------------------------------------------
# Paths / env
# ---------------------------------------------------------------------------


_ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


@pytest.fixture
def tmp_db_path(tmp_path: Path) -> Path:
    """Return a fresh on-disk SQLite path for a single test."""
    return tmp_path / "automation_test.db"


@pytest.fixture
def fake_clock() -> FakeClock:
    """Deterministic clock starting at 2026-01-01T00:00:00Z."""
    return FakeClock()


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------


def _run_migrations(db_path: Path) -> None:
    """Apply Alembic migrations to a throwaway database.

    Kept synchronous because Alembic's command API is synchronous and
    this fixture runs in pytest's setup phase, not inside the event
    loop under test.
    """
    import alembic.command as alembic_command
    import alembic.config as alembic_config

    prev = os.environ.get("AUTOMATION_DB_PATH")
    os.environ["AUTOMATION_DB_PATH"] = str(db_path)
    try:
        cfg = alembic_config.Config(str(_ALEMBIC_INI))
        alembic_command.upgrade(cfg, "head")
    finally:
        if prev is None:
            os.environ.pop("AUTOMATION_DB_PATH", None)
        else:
            os.environ["AUTOMATION_DB_PATH"] = prev


@pytest_asyncio.fixture
async def db_config(tmp_db_path: Path) -> AsyncIterator[DatabaseConfig]:
    """Fully-migrated DB config bound to a temp file."""
    _run_migrations(tmp_db_path)
    cfg = create_database(tmp_db_path)
    try:
        yield cfg
    finally:
        await dispose_database(cfg)


# ---------------------------------------------------------------------------
# HTTP client (automation-only app)
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def client(db_config: DatabaseConfig) -> AsyncIterator[AsyncClient]:
    """Async HTTP client bound to a FastAPI app that mounts only automation.

    The app intentionally excludes the full omweb middleware stack so
    tests do not exercise unrelated routers. `app.state.automation_db`
    is set so the readiness endpoint can find its handle.
    """
    from omweb.automation.api.v1.router import router as automation_router

    from omweb.automation.connectors.supervisor import (
        ConnectorSupervisor,
    )

    class _NoopRuntime:
        """Runtime that refuses to start any process.

        Keeps the standard ``client`` fixture usable for endpoints
        that inject the supervisor (connections API) without
        requiring a real connector process. Tests that need to
        observe start/stop behavior build their own app with a
        controllable runtime -- see
        ``tests/integration/test_connections_endpoints.py``.
        """

        async def start(
            self,
            *,
            package_key,
            version,
            entry_point,
            connection_config,
        ):
            raise NotImplementedError(
                "noop runtime: cannot start a connector in tests"
            )

        async def stop(self, *, package_key, version):
            return None

        async def health(self, *, package_key, version):
            return False

        async def is_running(self, *, package_key, version):
            return False

        async def stop_all(self):
            return None

    def _default_resolver(kind: str):
        raise ValueError(
            f"no channel registered for {kind!r} in test client"
        )

    test_app = FastAPI()
    test_app.state.automation_db = db_config
    test_app.state.automation_paths = None
    test_app.state.connector_supervisor = ConnectorSupervisor(
        runtime=_NoopRuntime()
    )
    test_app.state.channel_resolver = _default_resolver
    test_app.include_router(automation_router, prefix="/api/automation/v1")

    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


# ---------------------------------------------------------------------------
# pytest-asyncio mode marker
# ---------------------------------------------------------------------------


def pytest_configure(config: pytest.Config) -> None:
    """Register the asyncio marker to silence pytest warnings."""
    config.addinivalue_line(
        "markers",
        "asyncio: mark a test as an asyncio coroutine",
    )
