# backend/omweb/automation/api/v1/health.py

"""Health and readiness endpoints for the automation module.

Endpoints:
  * GET /api/automation/v1/healthz   — liveness (process is up).
  * GET /api/automation/v1/readyz    — readiness (automation.db reachable).

Both are unauthenticated so that orchestrators and PELDRUN's own
`ServiceStatus` widget can probe them without a session. They expose
NO sensitive data: no DB path, no versions beyond the module's own,
no worker names.

Readiness checks:
  * DB file exists.
  * `SELECT 1` succeeds within the timeout.
  * `alembic_version` table exists (i.e., migrations have run).

If readiness fails, the endpoint returns 503 with a machine-readable
`reason` field so the frontend can display an actionable error.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request, Response, status
from sqlalchemy import text

from omweb.automation.shared.errors import AutomationError

router = APIRouter(tags=["health"])


# ---------------------------------------------------------------------------
# Liveness
# ---------------------------------------------------------------------------


@router.get("/healthz", summary="Liveness probe")
async def healthz() -> dict[str, str]:
    """Return 200 if the process is alive.

    This endpoint never touches the DB — it's meant to distinguish
    "process is running" from "process is running but unhealthy".
    """
    return {"status": "ok", "service": "automation"}


# ---------------------------------------------------------------------------
# Readiness
# ---------------------------------------------------------------------------


_READY_TIMEOUT_SECONDS = 2.0


@router.get("/readyz", summary="Readiness probe")
async def readyz(request: Request, response: Response) -> dict[str, Any]:
    """Return 200 if automation.db is reachable and migrated.

    The database config is retrieved from `request.app.state.automation`
    (set in `omweb/main.py` lifespan). If the container is missing,
    we consider the module unready — this catches partial startups.
    """
    db_config = getattr(request.app.state, "automation_db", None)
    if db_config is None:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {
            "status": "not_ready",
            "reason": "database_not_initialized",
        }

    try:
        await asyncio.wait_for(_check_database(db_config), timeout=_READY_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "not_ready", "reason": "db_timeout"}
    except _MigrationsNotApplied:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "not_ready", "reason": "migrations_not_applied"}
    except AutomationError as exc:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "not_ready", "reason": exc.code}
    except Exception as exc:  # noqa: BLE001 — never leak details
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {
            "status": "not_ready",
            "reason": "db_unreachable",
            "error_type": type(exc).__name__,
        }

    return {
        "status": "ready",
        "service": "automation",
        "schema": await _alembic_revision(db_config),
    }


# ---------------------------------------------------------------------------
# Internal checks
# ---------------------------------------------------------------------------


class _MigrationsNotApplied(Exception):
    """Internal marker: the alembic_version table is missing.

    Kept separate from AutomationError because the readiness endpoint
    needs to distinguish "not yet migrated" (a known transient state
    during first boot) from an arbitrary AutomationError.
    """


async def _check_database(db_config: Any) -> None:
    """Ping the DB and verify the Alembic version table exists."""
    async with db_config.session_factory() as session:
        await session.execute(text("SELECT 1"))
        result = await session.execute(
            text(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name='alembic_version'"
            )
        )
        if result.scalar() is None:
            raise _MigrationsNotApplied()


async def _alembic_revision(db_config: Any) -> str | None:
    """Return the currently applied Alembic revision (or None)."""
    async with db_config.session_factory() as session:
        result = await session.execute(
            text("SELECT version_num FROM alembic_version LIMIT 1")
        )
        row = result.scalar()
        return str(row) if row is not None else None
