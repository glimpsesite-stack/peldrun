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

import logging
from dataclasses import asdict, is_dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.connector_repo import (
    Connection,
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
from omweb.automation.ports.secret_store import (
    SecretStore,
    SecretStoreError,
)
from omweb.automation.shared.errors import ValidationError


logger = logging.getLogger(
    "omweb.automation.application.connections.start"
)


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


def _extract_secret_keys_from_manifest(
    manifest: dict[str, Any],
) -> list[str]:
    """Return the ``secret: true`` field keys declared by the manifest.

    Reads ``manifest["auth"]["fields"]`` -- the same declaration the
    connection form renders. Each entry with ``secret: true`` names a
    value that MUST come from ``SecretStore`` (never from
    ``config_json``).

    Returns an empty list when:
      * the manifest declares no ``auth`` block (e.g. a connector
        that needs no credentials),
      * the ``auth`` block has no ``fields`` (legacy manifests before
        the field-declaration contract; Telegram used to be like
        this),
      * the shape is anything unexpected (defensive -- a malformed
        manifest was already caught at install time, but this helper
        must not raise on the start path).
    """
    if not isinstance(manifest, dict):
        return []
    auth = manifest.get("auth")
    if not isinstance(auth, dict):
        return []
    fields = auth.get("fields")
    if not isinstance(fields, list):
        return []

    keys: list[str] = []
    for field in fields:
        if not isinstance(field, dict):
            continue
        if field.get("secret") is not True:
            continue
        key = field.get("key")
        if isinstance(key, str) and key.strip():
            keys.append(key.strip())
    return keys


async def _build_merged_config(
    *,
    conn: Connection,
    package_manifest: dict[str, Any],
    secret_store: SecretStore | None,
) -> dict[str, Any]:
    """Combine ``config_json`` with decrypted secrets for the connector.

    The ``config_json`` column holds non-secret settings (bot_username,
    imap_host, ...). Secret material (bot_token, imap_password, ...)
    lives in ``connection_secrets`` and is fetched per start request.

    Merge rules
    -----------
    * Non-secret values pass through from ``config_json`` verbatim.
    * Secret values OVERRIDE any same-key value in ``config_json``.
      This is deliberate: a stale value written to ``config_json`` by
      an old migration or a manual SQL workaround must NOT shadow the
      authoritative secret in the keyring.
    * A missing secret (``get_secret`` returns ``None``) does not
      overwrite -- the connector sees whatever the config carried. If
      the secret is required, the connector's own ``initialize`` will
      raise with a clear error; surfacing that to the operator is
      better than silently injecting an empty string.
    * A ``SecretStoreError`` (keyring unreachable, ciphertext
      tampered) is logged at WARNING and skipped for that one key.
      The start continues -- a broken keyring on one field must not
      block a connector that does not strictly need it, and the
      connector will fail with its own message if the field is truly
      required.
    """
    merged: dict[str, Any] = dict(conn.config or {})

    if secret_store is None:
        # Caller did not supply a store (e.g. an older direct-import
        # test path). Preserve the pre-existing behavior: config-only.
        return merged

    secret_keys = _extract_secret_keys_from_manifest(package_manifest)
    if not secret_keys:
        return merged

    for key in secret_keys:
        try:
            value = await secret_store.get_secret(
                connection_id=conn.connection_id,
                secret_key=key,
                project_id=conn.project_id,
            )
        except SecretStoreError as exc:
            logger.warning(
                "start.merge_secret_failed",
                extra={
                    "connection_id": conn.connection_id,
                    "secret_key": key,
                    "error": str(exc),
                },
            )
            continue
        except Exception as exc:
            logger.warning(
                "start.merge_secret_unexpected",
                extra={
                    "connection_id": conn.connection_id,
                    "secret_key": key,
                    "error": str(exc),
                },
            )
            continue

        if value is not None:
            merged[key] = value
            logger.debug(
                "start.merged_secret",
                extra={
                    "connection_id": conn.connection_id,
                    "secret_key": key,
                },
            )

    return merged


async def start_connection(
    *,
    session: AsyncSession,
    supervisor: ConnectorSupervisor,
    connection_id: str,
    secret_store: SecretStore | None = None,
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

    # Merge secrets into the runtime config BEFORE handing it to the
    # supervisor. Without this step, a connector whose auth is a
    # secret field (Telegram bot_token, IMAP password, ...) receives
    # an empty ``config`` dict and fails ``initialize`` with a
    # message that does not point at the real problem.
    #
    # The merge is best-effort per key (see ``_build_merged_config``
    # for the rationale). A keyring-wide outage produces a connector
    # whose initialization fails at the connector's own validation
    # step, not a hard 500 from this use case.
    merged_config = await _build_merged_config(
        conn=conn,
        package_manifest=package.manifest,
        secret_store=secret_store,
    )

    info = await supervisor.ensure_running(
        manifest=manifest,
        source_hash=package.source_hash,
        installed_source_hash=None,  # Phase 11.1 skips on-disk check
        connection_config=merged_config,
    )

    return {
        "connection_id": connection_id,
        "package_key": package.package_key,
        "version": package.version,
        "already_running": False,
        "process": _process_info_to_dict(info),
    }


__all__ = ["start_connection"]
