# backend/omweb/automation/application/connections/start.py

"""Use case: start the connector process for a connection.

Resolves the connection's backing package, parses the stored
manifest, then delegates to ``ConnectorSupervisor.ensure_running``.

Supervisor responsibilities (do NOT duplicate here)
---------------------------------------------------
The supervisor already enforces:

  * ``api_contract`` membership in ``SUPPORTED_API_CONTRACTS``
  * source-hash equality (skipped when
    ``installed_source_hash=None``; see below)
  * permission grants (via its ``_approved`` dict)
  * restart backoff

This use case adds only the two checks the supervisor cannot
perform because it does not see the DB:

  1. The ``connections`` row exists and is ``status="active"``.
  2. The backing ``connector_packages`` row exists and is
     ``status="active"``.

Source-hash policy for Phase 11.1
---------------------------------
``installed_source_hash`` is passed as ``None`` -- the
supervisor skips the on-disk-vs-installed comparison. This is
a deliberate simplification: the on-disk hash lives in the
``ConnectorRegistry`` (disk scan), and wiring the registry into
``app.state`` is Phase 12 work. In Phase 11.1 the manifest we
pass is the one stored on the ``connector_packages`` row,
which was itself validated at install time and is the
authoritative source for what the connector declares. Phase 12
will wire the registry and pass a real ``installed_source_hash``
so an edited manifest is refused at start.

Idempotency
-----------
If the process is already running, this use case returns
``already_running=True`` without calling
``ensure_running``. That avoids the supervisor's restart
bookkeeping treating a benign "call start twice" as a crash
signal. The runtime's ``is_running`` probe is authoritative.
"""

from __future__ import annotations

from dataclasses import asdict, is_dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.connector_repo import (
    SqlConnectorRepository,
)
from omweb.automation.connectors.manifest import (
    Manifest,
    ManifestValidationError,
    parse_manifest,
)
from omweb.automation.connectors.supervisor import (
    ConnectorSupervisor,
)
from omweb.automation.shared.errors import ValidationError


def _process_info_to_dict(info: Any) -> dict[str, Any]:
    """Best-effort conversion of ``ProcessInfo`` to a JSON-safe dict.

    ``ProcessInfo``'s exact shape is not contractually part of
    the API response; we expose whatever fields it carries via
    ``dataclasses.asdict`` (it is a frozen dataclass per
    ``ports/connector_runtime.py``) and fall back to a defensive
    attribute extraction if the DTO evolves to a non-dataclass.
    """
    if info is None:
        return {}
    if is_dataclass(info):
        try:
            return asdict(info)
        except Exception:
            pass
    return {
        "package_key": getattr(info, "package_key", None),
        "version": getattr(info, "version", None),
        "pid": getattr(info, "pid", None),
        "state": getattr(info, "state", "running"),
    }


async def start_connection(
    *,
    session: AsyncSession,
    supervisor: ConnectorSupervisor,
    connection_id: str,
) -> dict[str, Any]:
    """Start (or confirm running) the connector for ``connection_id``.

    Args:
        session: Open ``AsyncSession``. Read-only from this use
            case's perspective; caller does not need to commit.
        supervisor: Live supervisor from ``app.state``.
        connection_id: The ``connections.id`` UUID.

    Returns:
        Response dict:
        ``{connection_id, package_key, version,
        already_running, process}``.

    Raises:
        ValidationError: connection missing / inactive, package
            missing / inactive, or stored manifest invalid.
        ContractMismatchError / PermissionDeniedError /
            RestartBackoffError: propagated from the supervisor
            unchanged; the endpoint layer maps each to an
            appropriate HTTP status.
    """
    repo = SqlConnectorRepository(session)

    conn = await repo.get_connection(connection_id)
    if conn is None:
        raise ValidationError(
            f"connection {connection_id} not found."
        )
    if conn.status != "active":
        raise ValidationError(
            f"connection {connection_id} is not active.",
            extra={"status": conn.status},
        )

    package = await repo.get_package(conn.package_id)
    if package is None:
        raise ValidationError(
            f"package {conn.package_id} (referenced by "
            f"connection {connection_id}) not found."
        )
    if package.status != "active":
        raise ValidationError(
            f"package {package.package_key} is not active.",
            extra={"status": package.status},
        )

    # Idempotency: a caller that invokes start twice (double-click,
    # retry after a transient network blip) must not be treated as
    # a crash signal by the supervisor's restart bookkeeping.
    if await supervisor.is_running(
        package_key=package.package_key,
        version=package.version,
    ):
        return {
            "connection_id": connection_id,
            "package_key": package.package_key,
            "version": package.version,
            "already_running": True,
            "process": {},
        }

    try:
        manifest: Manifest = parse_manifest(package.manifest)
    except ManifestValidationError as exc:
        # The stored manifest was validated at install time; a
        # failure here means the row was corrupted (or a schema
        # change invalidated a previously-valid manifest). Surface
        # the field-level reason so the operator can re-install.
        raise ValidationError(
            f"stored manifest is invalid: {exc}",
            extra={"field": exc.field, "reason": exc.reason},
        ) from exc

    info = await supervisor.ensure_running(
        manifest=manifest,
        source_hash=package.source_hash,
        installed_source_hash=None,  # Phase 11.1 skips on-disk check
        connection_config=conn.config,
    )

    return {
        "connection_id": connection_id,
        "package_key": package.package_key,
        "version": package.version,
        "already_running": False,
        "process": _process_info_to_dict(info),
    }


__all__ = ["start_connection"]
