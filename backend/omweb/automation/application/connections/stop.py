# backend/omweb/automation/application/connections/stop.py

"""Use case: stop the connector process for a connection.

Idempotent: stopping a connection whose process is not running
returns ``was_running=False`` without raising. This matches
operator expectations ("stop means stopped") and lets the UI
safely retry a stop after a transient network error.

Does NOT change the ``connections.status`` column. Status is a
declarative operator intent ("this connection is enabled");
process state is orthogonal. A stopped-but-active connection
will be restarted on the next outbox delivery (Phase 11.2+).
The distinction is deliberate: ``status="disabled"`` requires
an explicit ``PATCH /connections/{id}`` (Phase 11.2) and
triggers the ``soft_delete_connection`` audit trail.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.connector_repo import (
    SqlConnectorRepository,
)
from omweb.automation.connectors.supervisor import (
    ConnectorSupervisor,
)
from omweb.automation.shared.errors import ValidationError


async def stop_connection(
    *,
    session: AsyncSession,
    supervisor: ConnectorSupervisor,
    connection_id: str,
) -> dict[str, Any]:
    """Stop the connector process for ``connection_id`` if running.

    Args:
        session: Open ``AsyncSession``. Read-only from this use
            case's perspective.
        supervisor: Live supervisor from ``app.state``.
        connection_id: The ``connections.id`` UUID.

    Returns:
        Response dict:
        ``{connection_id, package_key, version, was_running}``.

    Raises:
        ValidationError: connection missing, package missing, or
            the runtime raises on ``stop`` (rare -- the runtime's
            ``stop`` is documented to be safe on non-running
            processes; this catches genuinely broken runtimes).
    """
    repo = SqlConnectorRepository(session)

    conn = await repo.get_connection(connection_id)
    if conn is None:
        raise ValidationError(
            f"connection {connection_id} not found."
        )

    package = await repo.get_package(conn.package_id)
    if package is None:
        raise ValidationError(
            f"package {conn.package_id} (referenced by "
            f"connection {connection_id}) not found."
        )

    was_running = await supervisor.is_running(
        package_key=package.package_key,
        version=package.version,
    )
    await supervisor.ensure_stopped(
        package_key=package.package_key,
        version=package.version,
    )

    return {
        "connection_id": connection_id,
        "package_key": package.package_key,
        "version": package.version,
        "was_running": was_running,
    }


__all__ = ["stop_connection"]
