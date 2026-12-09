# backend/omweb/automation/adapters/persistence/repositories/connector_repo.py

"""SQLAlchemy implementation of the Connector repository.

Manages four tables that together form the Connector Platform
persistence layer:

  * ``connector_packages``   -- installed / bundled package versions.
  * ``connections``          -- configured connection instances.
  * ``connection_secrets``   -- secret material (keyring ref OR
                                encrypted-blob, never plaintext).
  * ``connection_state``     -- small runtime state (offset, UID).

Design notes
------------

1. **Soft-delete is the delete path for connections.**
   ``soft_delete_connection`` sets ``deleted_at`` and bumps
   ``revision``. Reads exclude soft-deleted rows by default;
   ``include_deleted=True`` is opt-in for retention workers.

2. **Secrets are stored as-is.** Encryption happens *before* the
   repository is called (in the ``ConnectionManager`` use case,
   Phase 10 batch 3). The repository's job is to persist whatever
   the caller supplies -- it does not know the plaintext.

3. **``connection_state`` is last-write-wins.** Upsert via
   ``insert(...).on_conflict_do_update(...)`` keyed on
   ``(connection_id, state_key)``. No revision check.

4. **``connector_packages`` update path is ``set_package_status``
   only.** Installed packages are not edited in place -- a new
   version is a new row. The only meaningful mutation is
   ``active <-> disabled``.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from omweb.automation.adapters.persistence.models.connector import (
    ConnectionModel,
    ConnectionSecretModel,
    ConnectionStateModel,
    ConnectorPackageModel,
)
from omweb.automation.shared.errors import (
    ConcurrencyError,
    ValidationError,
)
from omweb.automation.shared.ids import new_id


logger = logging.getLogger(
    "omweb.automation.adapters.persistence.repositories.connector"
)


# ---------------------------------------------------------------------------
# DTOs
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ConnectorPackage:
    """Read-side snapshot of a ``connector_packages`` row."""

    package_id: str
    package_key: str
    version: str
    name: str
    manifest: dict[str, Any]
    source: str
    source_hash: str
    status: str
    # Operator grants for this package. Empty dict == nothing
    # granted (matches supervisor fail-closed default). Shape:
    # {"network": bool, "filesystem": bool}.
    approved_permissions: dict[str, bool] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Connection:
    """Read-side snapshot of a ``connections`` row."""

    connection_id: str
    package_id: str
    scope_type: str
    project_id: str | None
    name: str
    status: str
    health: str
    config: dict[str, Any]
    rate_limit: dict[str, Any]
    last_tested_at: str | None
    last_tested_result: dict[str, Any] | None
    revision: int
    deleted_at: str | None
    # When True, ConnectorPoller restarts this connection at
    # server boot. Manual Start flips it to True; manual Stop
    # flips it to False. Disabling the connection
    # (status='disabled') is the permanent off switch.
    auto_start: bool = True


@dataclass(frozen=True, slots=True)
class ConnectionSecret:
    """Read-side snapshot of a ``connection_secrets`` row.

    The secret material (``ciphertext`` / ``nonce`` / ``algorithm``
    OR ``storage_ref``) is returned verbatim -- the caller is
    responsible for decryption / keyring lookup.
    """

    secret_id: str
    connection_id: str
    secret_key: str
    backend: str
    storage_ref: str | None = None
    ciphertext: str | None = None
    nonce: str | None = None
    algorithm: str | None = None


# ---------------------------------------------------------------------------
# Repository
# ---------------------------------------------------------------------------


class SqlConnectorRepository:
    """SQLAlchemy-backed connector persistence layer."""

    def __init__(self, session) -> None:
        self._session = session

    # ------------------------------------------------------------------
    # Packages
    # ------------------------------------------------------------------

    async def add_package(
        self,
        *,
        package_key: str,
        version: str,
        name: str,
        manifest: dict[str, Any],
        source: str,
        source_hash: str,
        now_iso: str,
    ) -> ConnectorPackage:
        """Insert a new package row.

        Raises ``ValidationError`` on empty required fields and
        ``ConcurrencyError`` on a duplicate ``(package_key, version)``.
        """
        if not package_key or not package_key.strip():
            raise ValidationError(
                "package_key must be non-empty."
            )
        if not version or not version.strip():
            raise ValidationError("version must be non-empty.")
        if not isinstance(manifest, dict):
            raise ValidationError(
                "manifest must be a dict.",
                extra={"type": type(manifest).__name__},
            )
        if not source_hash or len(source_hash) < 16:
            raise ValidationError(
                "source_hash must be at least 16 characters."
            )

        existing = await self.find_package_by_key_version(
            package_key=package_key, version=version
        )
        if existing is not None:
            raise ConcurrencyError(
                f"package {package_key}@{version} already exists.",
                extra={
                    "package_key": package_key,
                    "version": version,
                },
            )

        row = ConnectorPackageModel(
            id=new_id(),
            package_key=package_key.strip(),
            version=version.strip(),
            name=name.strip(),
            manifest_json=json.dumps(
                manifest, ensure_ascii=False, sort_keys=True
            ),
            source=source,
            source_hash=source_hash,
            status="active",
            created_at=now_iso,
            updated_at=now_iso,
        )
        self._session.add(row)
        await self._session.flush()
        return self._to_package_dto(row)

    async def find_package_by_key_version(
        self, *, package_key: str, version: str
    ) -> ConnectorPackage | None:
        stmt = select(ConnectorPackageModel).where(
            ConnectorPackageModel.package_key == package_key,
            ConnectorPackageModel.version == version,
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return self._to_package_dto(row) if row else None

    async def get_package(
        self, package_id: str
    ) -> ConnectorPackage | None:
        row = await self._session.get(
            ConnectorPackageModel, package_id
        )
        return self._to_package_dto(row) if row else None

    async def list_packages(
        self, *, status: str | None = "active"
    ) -> list[ConnectorPackage]:
        stmt = select(ConnectorPackageModel).order_by(
            ConnectorPackageModel.package_key.asc(),
            ConnectorPackageModel.version.desc(),
        )
        if status is not None:
            stmt = stmt.where(
                ConnectorPackageModel.status == status
            )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._to_package_dto(r) for r in rows]

    async def set_package_status(
        self,
        *,
        package_id: str,
        status: str,
        now_iso: str,
    ) -> ConnectorPackage:
        valid = {"active", "disabled"}
        if status not in valid:
            raise ValidationError(
                f"invalid package status {status!r}.",
                extra={"valid": sorted(valid)},
            )
        row = await self._session.get(
            ConnectorPackageModel, package_id
        )
        if row is None:
            raise ValidationError(
                f"package {package_id} not found."
            )
        row.status = status
        row.updated_at = now_iso
        await self._session.flush()
        return self._to_package_dto(row)

    async def load_all_package_permissions(
        self,
    ) -> dict[str, dict[str, bool]]:
        """Return every stored permission grant, keyed by package_key.

        Used once during bootstrap (``main.py`` block 0f) to
        hydrate ``ConnectorSupervisor(approved_permissions=...)``
        before any connector can be started. The shape returned
        is exactly what the supervisor expects:
        ``{package_key: {"network": bool, "filesystem": bool}}``.

        Rows with ``approved_permissions_json IS NULL`` or an
        unparseable payload are simply omitted from the result --
        an omitted package is treated as "nothing granted" by the
        supervisor (its default), which is the correct fail-closed
        behavior for corrupted or unset grants.
        """
        stmt = select(ConnectorPackageModel).where(
            ConnectorPackageModel.approved_permissions_json.is_not(
                None
            )
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        result: dict[str, dict[str, bool]] = {}
        for row in rows:
            grants = self._parse_permissions(
                row.approved_permissions_json
            )
            if grants is None:
                # Corrupt payload: log and skip. Operator will see
                # the package start failing with PermissionDenied,
                # which is the signal to re-grant via the API.
                logger.warning(
                    "connector_package.permissions.parse_failed",
                    extra={
                        "package_key": row.package_key,
                        "version": row.version,
                    },
                )
                continue
            result[row.package_key] = grants
        return result

    async def set_package_permissions(
        self,
        *,
        package_key: str,
        network: bool,
        filesystem: bool,
        now_iso: str,
    ) -> ConnectorPackage:
        """Persist the operator's permission grants for a package.

        The supervisor's in-memory copy is NOT updated by this
        method -- the use case
        (``application/connections/permissions.py``) is
        responsible for calling
        ``ConnectorSupervisor.grant_permissions`` after this
        returns successfully. That separation keeps the
        repository as pure persistence and the supervisor as
        pure in-memory state.

        Only the latest ``(package_key, version)`` row is
        updated. Historical versions retain their old grants --
        this is deliberate: a package upgrade should be a fresh
        permission decision, not an inheritance of the previous
        version's trust.

        Uses ``populate_existing=True`` per ADR-001 / HANDOFF §7.2
        so the returned DTO reflects the just-written value even
        under ``expire_on_commit=False`` sessions.

        Raises ``ValidationError`` when no row matches
        ``(package_key, max_version)``.
        """
        # Resolve the newest version for this package. The
        # supervisor never runs two versions concurrently, and a
        # future multi-version scenario would need its own
        # explicit version argument.
        stmt = (
            select(ConnectorPackageModel)
            .where(ConnectorPackageModel.package_key == package_key)
            .order_by(ConnectorPackageModel.version.desc())
            .limit(1)
            .execution_options(populate_existing=True)
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        if row is None:
            raise ValidationError(
                f"package {package_key!r} not found."
            )

        payload = {
            "network": bool(network),
            "filesystem": bool(filesystem),
        }
        row.approved_permissions_json = json.dumps(
            payload, ensure_ascii=False, sort_keys=True
        )
        row.updated_at = now_iso
        await self._session.flush()
        return self._to_package_dto(row)

    # ------------------------------------------------------------------
    # Connections
    # ------------------------------------------------------------------

    async def add_connection(
        self,
        *,
        package_id: str,
        scope_type: str,
        project_id: str | None,
        name: str,
        config: dict[str, Any],
        rate_limit: dict[str, Any] | None,
        now_iso: str,
    ) -> Connection:
        if scope_type not in {"global", "project"}:
            raise ValidationError(
                f"invalid scope_type {scope_type!r}.",
                extra={"scope_type": scope_type},
            )
        if scope_type == "global" and project_id is not None:
            raise ValidationError(
                "global connection must not carry a project_id."
            )
        if scope_type == "project" and (
            not project_id or not project_id.strip()
        ):
            raise ValidationError(
                "project connection requires project_id."
            )
        if not name or not name.strip():
            raise ValidationError("name must be non-empty.")

        package = await self._session.get(
            ConnectorPackageModel, package_id
        )
        if package is None:
            raise ValidationError(
                f"package {package_id} not found."
            )
        if package.status != "active":
            raise ValidationError(
                f"package {package_id} is not active.",
                extra={"status": package.status},
            )

        row = ConnectionModel(
            id=new_id(),
            package_id=package_id,
            scope_type=scope_type,
            project_id=(
                project_id.strip() if project_id else None
            ),
            name=name.strip(),
            status="active",
            health="unknown",
            config_json=json.dumps(
                config, ensure_ascii=False, sort_keys=True
            ),
            rate_limit_json=json.dumps(
                rate_limit or {},
                ensure_ascii=False,
                sort_keys=True,
            ),
            created_at=now_iso,
            updated_at=now_iso,
            revision=1,
        )
        self._session.add(row)
        await self._session.flush()
        return self._to_connection_dto(row)

    async def get_connection(
        self,
        connection_id: str,
        *,
        include_deleted: bool = False,
    ) -> Connection | None:
        stmt = select(ConnectionModel).where(
            ConnectionModel.id == connection_id
        )
        if not include_deleted:
            stmt = stmt.where(
                ConnectionModel.deleted_at.is_(None)
            )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return self._to_connection_dto(row) if row else None

    async def list_connections(
        self,
        *,
        scope_type: str | None = None,
        project_id: str | None = None,
        status: str | None = "active",
        include_deleted: bool = False,
    ) -> list[Connection]:
        stmt = select(ConnectionModel)
        if scope_type is not None:
            stmt = stmt.where(
                ConnectionModel.scope_type == scope_type
            )
        if project_id is not None:
            stmt = stmt.where(
                ConnectionModel.project_id == project_id
            )
        if status is not None:
            stmt = stmt.where(ConnectionModel.status == status)
        if not include_deleted:
            stmt = stmt.where(
                ConnectionModel.deleted_at.is_(None)
            )
        stmt = stmt.order_by(ConnectionModel.created_at.desc())
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._to_connection_dto(r) for r in rows]

    async def update_connection(
        self,
        *,
        connection_id: str,
        expected_revision: int,
        name: str | None = None,
        config: dict[str, Any] | None = None,
        rate_limit: dict[str, Any] | None = None,
        status: str | None = None,
        health: str | None = None,
        last_tested_at: str | None = None,
        last_tested_result: dict[str, Any] | None = None,
        now_iso: str,
    ) -> Connection:
        """Optimistic-concurrency update.

        Raises ``ConcurrencyError`` when ``expected_revision`` does
        not match the row's current ``revision``.
        """
        stmt = select(ConnectionModel).where(
            ConnectionModel.id == connection_id
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        if row is None:
            raise ValidationError(
                f"connection {connection_id} not found."
            )
        if row.deleted_at is not None:
            raise ValidationError(
                f"connection {connection_id} is deleted."
            )
        if row.revision != expected_revision:
            raise ConcurrencyError(
                "connection revision mismatch.",
                extra={
                    "connection_id": connection_id,
                    "expected": expected_revision,
                    "actual": row.revision,
                },
            )

        if name is not None:
            if not name.strip():
                raise ValidationError("name must be non-empty.")
            row.name = name.strip()
        if config is not None:
            row.config_json = json.dumps(
                config, ensure_ascii=False, sort_keys=True
            )
        if rate_limit is not None:
            row.rate_limit_json = json.dumps(
                rate_limit, ensure_ascii=False, sort_keys=True
            )
        if status is not None:
            if status not in {"active", "disabled"}:
                raise ValidationError(
                    f"invalid status {status!r}."
                )
            row.status = status
        if health is not None:
            row.health = health
        if last_tested_at is not None:
            row.last_tested_at = last_tested_at
        if last_tested_result is not None:
            row.last_tested_result_json = json.dumps(
                last_tested_result,
                ensure_ascii=False,
                sort_keys=True,
            )

        row.revision = row.revision + 1
        row.updated_at = now_iso
        await self._session.flush()
        return self._to_connection_dto(row)

    async def soft_delete_connection(
        self,
        *,
        connection_id: str,
        expected_revision: int,
        now_iso: str,
    ) -> Connection:
        stmt = select(ConnectionModel).where(
            ConnectionModel.id == connection_id
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        if row is None:
            raise ValidationError(
                f"connection {connection_id} not found."
            )
        if row.deleted_at is not None:
            raise ValidationError(
                f"connection {connection_id} already deleted."
            )
        if row.revision != expected_revision:
            raise ConcurrencyError(
                "connection revision mismatch.",
                extra={
                    "connection_id": connection_id,
                    "expected": expected_revision,
                    "actual": row.revision,
                },
            )
        row.deleted_at = now_iso
        row.status = "disabled"
        row.revision = row.revision + 1
        row.updated_at = now_iso
        await self._session.flush()
        return self._to_connection_dto(row)

    async def set_auto_start(
        self, connection_id: str, *, auto_start: bool
    ) -> None:
        """Update the ``auto_start`` flag on a connection.

        Bypasses the optimistic-concurrency path on purpose: this
        flag reflects manual user intent (Start=True, Stop=False),
        not a state transition that races against other writers.
        The ``revision`` column is intentionally left untouched so
        an in-flight edit started before this flip does not
        trigger a spurious ConcurrencyError.

        Uses a targeted UPDATE rather than the full ORM load path
        because the callers (start_connection_endpoint /
        stop_connection_endpoint) already hold a live session and
        only need the single column changed.
        """
        from sqlalchemy import update as _update

        stmt = (
            _update(ConnectionModel)
            .where(ConnectionModel.id == connection_id)
            .values(auto_start=bool(auto_start))
        )
        await self._session.execute(stmt)
        await self._session.flush()

    # ------------------------------------------------------------------
    # Secrets
    # ------------------------------------------------------------------

    async def set_secret(
        self,
        *,
        connection_id: str,
        secret_key: str,
        backend: str,
        storage_ref: str | None,
        ciphertext: str | None,
        nonce: str | None,
        algorithm: str | None,
        now_iso: str,
    ) -> ConnectionSecret:
        """Upsert a secret row for ``(connection_id, secret_key)``.

        Exactly one of the two backends must be supplied:

        * ``backend="keyring"``      -> ``storage_ref`` required,
                                        ``ciphertext``/``nonce``/
                                        ``algorithm`` must be None.
        * ``backend="encrypted_db"`` -> ``ciphertext``/``nonce``/
                                        ``algorithm`` required,
                                        ``storage_ref`` must be None.
        """
        if backend not in {"keyring", "encrypted_db"}:
            raise ValidationError(
                f"invalid secret backend {backend!r}.",
                extra={"backend": backend},
            )
        if backend == "keyring":
            if not storage_ref:
                raise ValidationError(
                    "keyring backend requires storage_ref."
                )
            if ciphertext or nonce or algorithm:
                raise ValidationError(
                    "keyring backend must not carry ciphertext."
                )
        else:
            if not ciphertext or not nonce or not algorithm:
                raise ValidationError(
                    "encrypted_db backend requires ciphertext, "
                    "nonce, and algorithm."
                )
            if storage_ref:
                raise ValidationError(
                    "encrypted_db backend must not carry "
                    "storage_ref."
                )

        existing_stmt = select(ConnectionSecretModel).where(
            and_(
                ConnectionSecretModel.connection_id
                == connection_id,
                ConnectionSecretModel.secret_key == secret_key,
            )
        )
        row = (
            await self._session.execute(existing_stmt)
        ).scalar_one_or_none()

        if row is None:
            row = ConnectionSecretModel(
                id=new_id(),
                connection_id=connection_id,
                secret_key=secret_key,
                backend=backend,
                storage_ref=storage_ref,
                ciphertext=ciphertext,
                nonce=nonce,
                algorithm=algorithm,
                created_at=now_iso,
                updated_at=now_iso,
            )
            self._session.add(row)
        else:
            row.backend = backend
            row.storage_ref = storage_ref
            row.ciphertext = ciphertext
            row.nonce = nonce
            row.algorithm = algorithm
            row.updated_at = now_iso

        await self._session.flush()
        return self._to_secret_dto(row)

    async def get_secret(
        self, *, connection_id: str, secret_key: str
    ) -> ConnectionSecret | None:
        stmt = select(ConnectionSecretModel).where(
            and_(
                ConnectionSecretModel.connection_id
                == connection_id,
                ConnectionSecretModel.secret_key == secret_key,
            )
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return self._to_secret_dto(row) if row else None

    async def delete_secret(
        self, *, connection_id: str, secret_key: str
    ) -> bool:
        stmt = select(ConnectionSecretModel).where(
            and_(
                ConnectionSecretModel.connection_id
                == connection_id,
                ConnectionSecretModel.secret_key == secret_key,
            )
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        if row is None:
            return False
        await self._session.delete(row)
        await self._session.flush()
        return True

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------

    async def get_state(
        self, *, connection_id: str, state_key: str
    ) -> Any | None:
        stmt = select(ConnectionStateModel).where(
            and_(
                ConnectionStateModel.connection_id
                == connection_id,
                ConnectionStateModel.state_key == state_key,
            )
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        if row is None:
            return None
        try:
            return json.loads(row.value_json)
        except Exception as exc:
            logger.warning(
                "connection_state.parse_failed",
                extra={
                    "connection_id": connection_id,
                    "state_key": state_key,
                    "error": str(exc),
                },
            )
            return None

    async def set_state(
        self,
        *,
        connection_id: str,
        state_key: str,
        value: Any,
        now_iso: str,
    ) -> None:
        """Upsert one ``connection_state`` row.

        Uses SQLite's native UPSERT via ``sqlite_insert``. Portable
        to any SQLite >= 3.24 (all supported builds).
        """
        value_json = json.dumps(
            value, ensure_ascii=False, sort_keys=True
        )
        stmt = sqlite_insert(ConnectionStateModel).values(
            id=new_id(),
            connection_id=connection_id,
            state_key=state_key,
            value_json=value_json,
            created_at=now_iso,
            updated_at=now_iso,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["connection_id", "state_key"],
            set_={
                "value_json": value_json,
                "updated_at": now_iso,
            },
        )
        await self._session.execute(stmt)
        await self._session.flush()

    # ------------------------------------------------------------------
    # DTO conversion
    # ------------------------------------------------------------------

    @staticmethod
    def _to_package_dto(
        row: ConnectorPackageModel,
    ) -> ConnectorPackage:
        try:
            manifest = json.loads(row.manifest_json)
        except Exception:
            manifest = {}
        if not isinstance(manifest, dict):
            manifest = {}
        grants = SqlConnectorRepository._parse_permissions(
            row.approved_permissions_json
        ) or {}
        return ConnectorPackage(
            package_id=row.id,
            package_key=row.package_key,
            version=row.version,
            name=row.name,
            manifest=manifest,
            source=row.source,
            source_hash=row.source_hash,
            status=row.status,
            approved_permissions=grants,
        )

    @staticmethod
    def _parse_permissions(
        raw: str | None,
    ) -> dict[str, bool] | None:
        """Parse ``approved_permissions_json`` into the canonical shape.

        Returns ``None`` when the payload is missing or corrupt so
        the caller can decide whether to skip (bootstrap) or fall
        back to empty (DTO). Returns a normalized dict with BOTH
        keys present (defaulting to ``False``) when the payload
        is a valid JSON object.
        """
        if not raw:
            return None
        try:
            parsed = json.loads(raw)
        except Exception:
            return None
        if not isinstance(parsed, dict):
            return None
        return {
            "network": bool(parsed.get("network", False)),
            "filesystem": bool(parsed.get("filesystem", False)),
        }

    @staticmethod
    def _to_connection_dto(
        row: ConnectionModel,
    ) -> Connection:
        try:
            config = json.loads(row.config_json)
        except Exception:
            config = {}
        if not isinstance(config, dict):
            config = {}
        try:
            rate_limit = json.loads(row.rate_limit_json)
        except Exception:
            rate_limit = {}
        if not isinstance(rate_limit, dict):
            rate_limit = {}
        last_tested_result: dict[str, Any] | None = None
        if row.last_tested_result_json:
            try:
                parsed = json.loads(row.last_tested_result_json)
                if isinstance(parsed, dict):
                    last_tested_result = parsed
            except Exception:
                last_tested_result = None
        return Connection(
            connection_id=row.id,
            package_id=row.package_id,
            scope_type=row.scope_type,
            project_id=row.project_id,
            name=row.name,
            status=row.status,
            health=row.health,
            config=config,
            rate_limit=rate_limit,
            last_tested_at=row.last_tested_at,
            last_tested_result=last_tested_result,
            revision=row.revision,
            deleted_at=row.deleted_at,
            auto_start=getattr(row, "auto_start", True),
        )

    @staticmethod
    def _to_secret_dto(
        row: ConnectionSecretModel,
    ) -> ConnectionSecret:
        return ConnectionSecret(
            secret_id=row.id,
            connection_id=row.connection_id,
            secret_key=row.secret_key,
            backend=row.backend,
            storage_ref=row.storage_ref,
            ciphertext=row.ciphertext,
            nonce=row.nonce,
            algorithm=row.algorithm,
        )


__all__ = [
    "Connection",
    "ConnectionSecret",
    "ConnectorPackage",
    "SqlConnectorRepository",
]
