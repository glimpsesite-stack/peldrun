# backend/omweb/automation/api/v1/deps.py

"""Shared FastAPI dependencies for the automation v1 API.

Centralizes access to the objects stashed on ``app.state`` by the
lifespan bootstrap in ``omweb/main.py``. Each dependency returns
the live object (never a copy) and raises ``HTTPException(503)``
when the subsystem is unavailable, so endpoints do not repeat
the same null checks.

Design invariants:

* **Stateless.** Each dependency is a pure function of the
  ``Request``. Nothing is cached at module level -- that would
  survive across test apps and cause cross-test contamination.

* **Fail fast on missing state.** The lifespan bootstrap logs
  and continues when the automation platform cannot start
  (``main.py`` block 0f). The dependency layer converts that
  state into a structured 503 so the frontend can display an
  actionable error instead of a raw 500.

* **No auth dependency here.** Auth is provided by PELDRUN's
  session middleware at the outer app layer (see
  ``api/v1/router.py`` module docstring). Adding an endpoint-
  level auth dependency would duplicate the outer layer and
  break the test app that mounts only the automation router.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import HTTPException, Request, status

from omweb.automation.connectors.supervisor import ConnectorSupervisor
from omweb.automation.ports.channel import ChannelPort
from omweb.automation.shared.db.session import DatabaseConfig


def get_db_config(request: Request) -> DatabaseConfig:
    """Return the automation ``DatabaseConfig`` from ``app.state``.

    Raises 503 if the bootstrap block in ``main.py`` failed before
    assigning ``app.state.automation_db``.
    """
    db = getattr(request.app.state, "automation_db", None)
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "error": "database_not_initialized",
                "message": (
                    "Automation database is not initialized. "
                    "Check server logs for bootstrap errors."
                ),
            },
        )
    return db


def get_connector_supervisor(request: Request) -> ConnectorSupervisor:
    """Return the live ``ConnectorSupervisor`` from ``app.state``.

    The supervisor owns the permission gate and the restart
    backoff bookkeeping; the API never constructs one per
    request.
    """
    supervisor = getattr(
        request.app.state, "connector_supervisor", None
    )
    if supervisor is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "error": "connector_supervisor_unavailable",
                "message": (
                    "Connector supervisor is not initialized. "
                    "Check server logs for bootstrap errors."
                ),
            },
        )
    return supervisor


def get_channel_resolver(
    request: Request,
) -> Callable[[str], ChannelPort]:
    """Return the ``channel_kind -> ChannelPort`` resolver.

    The resolver is the closure built in ``main.py`` block 0f; it
    maps ``"telegram"`` / ``"email"`` to the corresponding
    channel adapter instance.
    """
    resolver: Any = getattr(
        request.app.state, "channel_resolver", None
    )
    if resolver is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "error": "channel_resolver_unavailable",
                "message": (
                    "Channel resolver is not initialized. "
                    "Check server logs for bootstrap errors."
                ),
            },
        )
    return resolver


__all__ = [
    "get_channel_resolver",
    "get_connector_supervisor",
    "get_db_config",
]
