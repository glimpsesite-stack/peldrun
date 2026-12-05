# backend/omweb/automation/application/connections/permissions.py

"""Use case: grant operator permissions to a connector package.

Semantics
---------
Permission grants are **per-package**, not per-connection. The
supervisor's ``_approved`` dict is keyed by ``package_key``, so a
grant made through one connection row is visible to every other
connection sharing the same package. This is the supervisor's
design (HANDOFF §11.1 note: "the supervisor's ``approved_permissions``
dict is empty, so every start raises ``PermissionDeniedError``"),
and the API surfaces it plainly rather than hiding it behind a
per-connection illusion.

The endpoint receives a ``connection_id`` (the natural REST
resource) but resolves it to a package and persists the grant at
the package level. The returned DTO reports the resolved
``package_key`` so the caller can see exactly which package was
affected.

Transaction semantics
---------------------
This use case performs TWO writes to two different backing
stores:

1. ``SqlConnectorRepository.set_package_permissions`` -- DB row
   (uses ``flush``, not ``commit``; caller owns the boundary).
2. ``ConnectorSupervisor.grant_permissions`` -- in-memory dict
   mutation. Not transactional; a crash between (1) and (2)
   leaves the DB ahead of memory, and the next service restart
   will rehydrate memory from the DB (block 0f bootstrap). This
   is the safe ordering: DB-first means the persisted state is
   always the authoritative one.

Never call ``grant_permissions`` BEFORE the DB write succeeds --
that would leave memory ahead of DB, and a crash would silently
revoke a grant the operator believed was saved.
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


async def grant_connection_permissions(
    *,
    session: AsyncSession,
    supervisor: ConnectorSupervisor,
    connection_id: str,
    network: bool,
    filesystem: bool,
    now_iso: str,
) -> dict[str, Any]:
    """Persist grants for the package that backs ``connection_id``.

    Steps (in this exact order):

      1. Resolve ``connection_id`` -> ``Connection`` DTO. Missing
         or soft-deleted row raises ``ValidationError``.
      2. Resolve ``connection.package_id`` -> ``ConnectorPackage``
         DTO. A dangling FK raises ``ValidationError`` -- this
         should never happen in practice, but the check keeps
         the error legible instead of leaking an
         ``AttributeError``.
      3. Persist the grant on ``connector_packages`` via the
         repository (``flush`` only; caller commits).
      4. Update the supervisor's in-memory grants. Only AFTER
         step 3 succeeds, so DB is authoritative on any crash.

    Args:
        session: Open ``AsyncSession``. Caller owns commit /
            rollback (HANDOFF §7.1: ``SqlConnectorRepository``
            uses ``flush`` only).
        supervisor: Live supervisor from ``app.state``. The
            endpoint passes the same instance the workers use,
            so grants take effect immediately for subsequent
            ``ensure_running`` calls.
        connection_id: The ``connections.id`` UUID.
        network: Whether the operator authorizes outbound
            network access for this package.
        filesystem: Whether the operator authorizes filesystem
            access outside the package dir.
        now_iso: ISO-8601 UTC timestamp for ``updated_at``.

    Returns:
        A dict shaped for the HTTP response:
        ``{"connection_id": str, "package_key": str,
        "granted": {"network": bool, "filesystem": bool}}``.

    Raises:
        ValidationError: connection not found, package not found,
            or the package row vanished between reads (extremely
            unlikely under a single-writer SQLite).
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

    # DB write first -- the persisted grant is authoritative.
    await repo.set_package_permissions(
        package_key=package.package_key,
        network=network,
        filesystem=filesystem,
        now_iso=now_iso,
    )

    # In-memory update second -- takes effect immediately for the
    # next ``ensure_running`` call without a service restart.
    supervisor.grant_permissions(
        package_key=package.package_key,
        network=network,
        filesystem=filesystem,
    )

    return {
        "connection_id": connection_id,
        "package_key": package.package_key,
        "granted": {
            "network": bool(network),
            "filesystem": bool(filesystem),
        },
    }


__all__ = ["grant_connection_permissions"]
