# backend/omweb/automation/tests/integration/test_health_endpoints.py

"""Integration tests for the automation health endpoints.

Verifies:
  * `/healthz` returns 200 with the expected shape.
  * `/readyz` returns 200 when the DB is migrated.
  * `/readyz` returns 503 when the DB handle is missing.
  * `/readyz` returns 503 when migrations have not been applied.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from omweb.automation.shared.db.session import (
    DatabaseConfig,
    create_database,
    dispose_database,
)


pytestmark = pytest.mark.asyncio


async def test_healthz(client: AsyncClient) -> None:
    resp = await client.get("/api/automation/v1/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body == {"status": "ok", "service": "automation"}


async def test_readyz_when_migrated(client: AsyncClient) -> None:
    resp = await client.get("/api/automation/v1/readyz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ready"
    assert body["service"] == "automation"


@pytest_asyncio.fixture
async def unmigrated_client(
    tmp_path: Path,
) -> AsyncIterator[AsyncClient]:
    """Client bound to a DB that has NO alembic_version table."""
    db_path = tmp_path / "empty.db"
    cfg = create_database(db_path)
    app = FastAPI()
    app.state.automation_db = cfg
    from omweb.automation.api.v1.router import router as automation_router

    app.include_router(automation_router, prefix="/api/automation/v1")
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(
            transport=transport, base_url="http://test"
        ) as ac:
            yield ac
    finally:
        await dispose_database(cfg)


async def test_readyz_when_not_migrated(
    unmigrated_client: AsyncClient,
) -> None:
    resp = await unmigrated_client.get("/api/automation/v1/readyz")
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "not_ready"
    assert body["reason"] == "migrations_not_applied"


async def test_readyz_when_db_missing(
    db_config: DatabaseConfig,
) -> None:
    """Build an app WITHOUT automation_db on state -> 503."""
    from omweb.automation.api.v1.router import router as automation_router

    app = FastAPI()  # no state set
    app.include_router(automation_router, prefix="/api/automation/v1")
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://test"
    ) as ac:
        resp = await ac.get("/api/automation/v1/readyz")
    assert resp.status_code == 503
    assert resp.json()["reason"] == "database_not_initialized"
