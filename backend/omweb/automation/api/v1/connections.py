# backend/omweb/automation/api/v1/connections.py

"""HTTP endpoints for the connection lifecycle.

Seven endpoints, all mounted under
``/api/automation/v1/connections`` (auto-registered by
``api/v1/router.py`` once this module exists):

    GET    /                            list connections
    POST   /                            create a connection
    GET    /{connection_id}             fetch one connection
    POST   /{connection_id}/test        probe the channel
    POST   /{connection_id}/start       spawn the connector process
    POST   /{connection_id}/stop        terminate the connector process
    POST   /{connection_id}/permissions grant per-package permissions

Design invariants
-----------------

* **No secrets in responses.** ``ConnectionSecret`` (ciphertext,
  storage_ref) is never serialized -- this module never touches
  the ``connection_secrets`` table.

* **Transaction boundary is per-endpoint.** Each write endpoint
  opens one session, runs the use case, and commits exactly
  once (ADR-005 + HANDOFF §7.1: ``SqlConnectorRepository`` uses
  ``flush``, so the caller owns ``commit``). Read endpoints
  close without committing.

* **Error mapping is explicit and centralized.**
  ``_http_from_error`` translates ``AutomationError`` subclasses
  and supervisor errors into HTTP exceptions with a stable
  ``error`` code. This keeps every endpoint's ``except`` block
  to two lines while preserving structured errors for the UI.

* **Pagination deferred.** Phase 11.1 returns the full filtered
  set. Cursor pagination via ``shared/pagination.py`` lands in
  a follow-up batch once the frontend needs it (per HANDOFF
  §11.1: the UI filters client-side for the expected small
  connection counts).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any, Literal

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    status,
)
from pydantic import BaseModel, ConfigDict, Field

from omweb.automation.adapters.persistence.repositories.connector_repo import (
    Connection,
    SqlConnectorRepository,
)
from omweb.automation.api.v1.deps import (
    get_channel_resolver,
    get_connector_supervisor,
    get_db_config,
)
from omweb.automation.application.connections.create import (
    create_connection as create_connection_usecase,
)
from omweb.automation.application.connections.list import (
    list_connections as list_connections_usecase,
)
from omweb.automation.application.connections.permissions import (
    grant_connection_permissions,
)
from omweb.automation.application.connections.start import (
    start_connection as start_connection_usecase,
)
from omweb.automation.application.connections.stop import (
    stop_connection as stop_connection_usecase,
)
from omweb.automation.application.connections.test import (
    test_connection as test_connection_usecase,
)
from omweb.automation.application.connections.set_secret import (
    set_connection_secret,
)
from omweb.automation.application.connections.delete_secret import (
    delete_connection_secret,
)
from omweb.automation.adapters.secrets.os_keyring import (
    build_default_secret_store,
)
from omweb.automation.ports.secret_store import (
    SecretStoreError,
)
from omweb.automation.connectors.supervisor import (
    ConnectorSupervisor,
    ContractMismatchError,
    PermissionDeniedError,
    RestartBackoffError,
    SourceHashMismatchError,
)
from omweb.automation.ports.connector_runtime import (
    ConnectorStartupError,
)
from omweb.automation.connectors.manifest import (
    ManifestValidationError,
)
from omweb.automation.ports.channel import ChannelPort
from omweb.automation.shared.clock import SystemClock, to_iso
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import (
    ConcurrencyError,
    NotFoundError,
    ValidationError,
)


router = APIRouter(tags=["connections"])


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class CreateConnectionRequest(BaseModel):
    """Body for ``POST /``."""

    model_config = ConfigDict(extra="forbid")

    package_id: str = Field(..., min_length=1)
    scope_type: Literal["global", "project"]
    project_id: str | None = None
    name: str = Field(..., min_length=1, max_length=200)
    config: dict[str, Any] = Field(default_factory=dict)
    rate_limit: dict[str, Any] | None = None


class ConnectionResponse(BaseModel):
    """Read-side view of a ``connections`` row.

    Deliberately excludes everything from ``connection_secrets``
    -- the API never returns ciphertext, nonce, algorithm, or
    ``storage_ref``.
    """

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
    # NEW: real-time state from the ConnectorSupervisor. Unlike
    # ``status`` (a persisted enable/disable flag) and ``health``
    # (last probe result), these describe the CURRENT runtime:
    #
    #   * ``is_running`` — a live connector process exists for
    #     this connection's package. ``False`` when the server
    #     was just restarted and nothing has started it yet.
    #
    #   * ``auto_start`` — should the poller restart this
    #     connection automatically on the next server boot?
    #     Set to True on manual Start, False on manual Stop.
    is_running: bool = False
    auto_start: bool = True


class ConnectionListResponse(BaseModel):
    """Body for ``GET /``."""

    items: list[ConnectionResponse]
    count: int


class TestConnectionRequest(BaseModel):
    """Body for ``POST /{id}/test`` (optional; may be omitted)."""

    model_config = ConfigDict(extra="forbid")

    channel_kind: (
        Literal["telegram", "email", "webhook", "fake"] | None
    ) = None


class TestConnectionResponse(BaseModel):
    """Body for ``POST /{id}/test``."""

    connection_id: str
    ok: bool
    error_code: str | None = None
    error_message: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class StartConnectionResponse(BaseModel):
    """Body for ``POST /{id}/start``."""

    connection_id: str
    package_key: str
    version: str
    already_running: bool
    process: dict[str, Any] = Field(default_factory=dict)


class StopConnectionResponse(BaseModel):
    """Body for ``POST /{id}/stop``."""

    connection_id: str
    package_key: str
    version: str
    was_running: bool


class GrantPermissionsRequest(BaseModel):
    """Body for ``POST /{id}/permissions``."""

    model_config = ConfigDict(extra="forbid")

    network: bool
    filesystem: bool


class GrantPermissionsResponse(BaseModel):
    """Body for ``POST /{id}/permissions``."""

    connection_id: str
    package_key: str
    granted: dict[str, bool]


class SetSecretRequest(BaseModel):
    """Body for ``POST /{id}/secrets/{secret_key}``."""

    model_config = ConfigDict(extra="forbid")

    plaintext: str = Field(..., min_length=1, max_length=8192)


class SetSecretResponse(BaseModel):
    """Body for ``POST /{id}/secrets/{secret_key}``.

    Deliberately omits ``plaintext``, ``ciphertext``, ``nonce``.
    Only storage metadata is returned.
    """

    connection_id: str
    secret_key: str
    backend: str
    algorithm: str | None = None


class DeleteSecretResponse(BaseModel):
    """Body for ``DELETE /{id}/secrets/{secret_key}``."""

    connection_id: str
    secret_key: str
    deleted: bool


# ---------------------------------------------------------------------------
# Error mapping
# ---------------------------------------------------------------------------


def _http_from_error(exc: Exception) -> HTTPException:
    """Translate a domain / supervisor exception into an HTTP one.

    Every branch produces a stable ``error`` code so the
    frontend can switch on it without parsing prose. Unknown
    exceptions become 500 with a generic code -- they are
    unexpected and the traceback lives in the server log.
    """
    if isinstance(exc, ManifestValidationError):
        return HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": "manifest_invalid",
                "field": exc.field,
                "message": exc.reason,
            },
        )
    if isinstance(exc, ValidationError):
        return HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": exc.code,
                "message": str(exc),
                "extra": exc.extra,
            },
        )
    if isinstance(exc, ConcurrencyError):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "error": exc.code,
                "message": str(exc),
                "extra": exc.extra,
            },
        )
    if isinstance(exc, PermissionDeniedError):
        return HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error": "permission_denied",
                "message": str(exc),
                "denied": list(exc.denied),
                "package_key": exc.package_key,
                "version": exc.version,
            },
        )
    if isinstance(
        exc, (ContractMismatchError, SourceHashMismatchError)
    ):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "error": "connector_contract_mismatch",
                "message": str(exc),
                "package_key": exc.package_key,
                "version": exc.version,
            },
        )
    if isinstance(exc, RestartBackoffError):
        return HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "error": "restart_backoff",
                "message": str(exc),
                "package_key": exc.package_key,
                "version": exc.version,
                "restart_count": exc.restart_count,
                "backoff_seconds": exc.backoff_seconds,
            },
        )
    if isinstance(exc, ConnectorStartupError):
        # A connector failed to start (spawn, initialize, or the
        # child exited before responding). The operator needs the
        # ``reason`` to diagnose; check the server log for the
        # child's stderr lines (logged at WARNING by
        # ``subprocess_runtime._log_stderr_line``).
        return HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "error": "connector_startup_failed",
                "message": exc.reason,
                "package_key": exc.package_key,
                "version": exc.version,
            },
        )
    if isinstance(exc, NotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "error": exc.code,
                "message": str(exc),
                "extra": exc.extra or {},
            },
        )
    if isinstance(exc, SecretStoreError):
        # Infrastructure failure -- master key missing, keyring
        # broken, ciphertext tampered. 500 (not 400): nothing
        # the caller did is wrong.
        return HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "error": "secret_store_error",
                "message": str(exc),
                "extra": exc.extra,
            },
        )
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail={
            "error": "internal_error",
            "message": str(exc),
        },
    )


# ---------------------------------------------------------------------------
# Response conversion
# ---------------------------------------------------------------------------


def _to_conn_response(
    c: Connection,
    *,
    is_running: bool = False,
) -> ConnectionResponse:
    return ConnectionResponse(
        connection_id=c.connection_id,
        package_id=c.package_id,
        scope_type=c.scope_type,
        project_id=c.project_id,
        name=c.name,
        status=c.status,
        health=c.health,
        config=dict(c.config or {}),
        rate_limit=dict(c.rate_limit or {}),
        last_tested_at=c.last_tested_at,
        last_tested_result=(
            dict(c.last_tested_result)
            if c.last_tested_result is not None
            else None
        ),
        revision=c.revision,
        is_running=is_running,
        auto_start=getattr(c, "auto_start", True),
    )


async def _compute_is_running(
    conn: Connection,
    session: Any,
    supervisor: ConnectorSupervisor | None,
) -> bool:
    """Return True iff the connector process for this connection
    is currently alive.

    Since the runtime hosts at most one process per
    ``(package_key, version)``, multiple connections backed by the
    same package share the process — a fact worth surfacing via
    the UI later, but harmless for now.
    """
    if supervisor is None:
        return False
    runtime = getattr(supervisor, "_runtime", None)
    if runtime is None:
        return False
    repo = SqlConnectorRepository(session)
    package = await repo.get_package(conn.package_id)
    if package is None or package.status != "active":
        return False
    try:
        return await runtime.is_running(
            package_key=package.package_key,
            version=package.version,
        )
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=ConnectionListResponse,
    summary="List connections",
)
async def list_connections_endpoint(
    db: DatabaseConfig = Depends(get_db_config),
    supervisor: ConnectorSupervisor = Depends(
        get_connector_supervisor
    ),
    scope_type: Annotated[
        Literal["global", "project"] | None, Query()
    ] = None,
    project_id: Annotated[str | None, Query()] = None,
    status_filter: Annotated[
        Literal["active", "disabled", "all"],
        Query(alias="status"),
    ] = "active",
) -> ConnectionListResponse:
    """Return connections matching the supplied filters.

    Every row carries ``is_running`` (live process state) and
    ``auto_start`` (persisted restart preference) in addition to
    the persisted ``status`` — the UI needs all three to render
    the card state unambiguously.
    """
    usecase_status = (
        None if status_filter == "all" else status_filter
    )
    async with db.session_factory() as sess:
        try:
            items = await list_connections_usecase(
                session=sess,
                scope_type=scope_type,
                project_id=project_id,
                status=usecase_status,
            )
        except Exception as exc:
            raise _http_from_error(exc) from exc

        responses: list[ConnectionResponse] = []
        for c in items:
            is_running = await _compute_is_running(
                c, sess, supervisor
            )
            responses.append(
                _to_conn_response(c, is_running=is_running)
            )

    return ConnectionListResponse(
        items=responses,
        count=len(responses),
    )


@router.post(
    "",
    response_model=ConnectionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a connection",
)
async def create_connection_endpoint(
    payload: CreateConnectionRequest,
    db: DatabaseConfig = Depends(get_db_config),
) -> ConnectionResponse:
    """Insert a new connection row.

    The referenced ``package_id`` must point to an ``active``
    package; otherwise the use case raises ``ValidationError``
    (400) with a stable code.
    """
    now_iso = to_iso(SystemClock().now())
    async with db.session_factory() as sess:
        try:
            conn = await create_connection_usecase(
                session=sess,
                package_id=payload.package_id,
                scope_type=payload.scope_type,
                project_id=payload.project_id,
                name=payload.name,
                config=payload.config,
                rate_limit=payload.rate_limit,
                now_iso=now_iso,
            )
            await sess.commit()
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return _to_conn_response(conn)


@router.get(
    "/{connection_id}",
    response_model=ConnectionResponse,
    summary="Get a connection",
)
async def get_connection_endpoint(
    connection_id: str,
    db: DatabaseConfig = Depends(get_db_config),
    supervisor: ConnectorSupervisor = Depends(
        get_connector_supervisor
    ),
) -> ConnectionResponse:
    """Fetch one connection by ID."""
    async with db.session_factory() as sess:
        try:
            repo = SqlConnectorRepository(sess)
            conn = await repo.get_connection(connection_id)
            is_running = (
                await _compute_is_running(conn, sess, supervisor)
                if conn is not None
                else False
            )
        except Exception as exc:
            raise _http_from_error(exc) from exc

    if conn is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "error": "not_found",
                "message": f"connection {connection_id} not found",
            },
        )
    return _to_conn_response(conn, is_running=is_running)


@router.post(
    "/{connection_id}/test",
    response_model=TestConnectionResponse,
    summary="Test a connection",
)
async def test_connection_endpoint(
    connection_id: str,
    payload: TestConnectionRequest | None = None,
    db: DatabaseConfig = Depends(get_db_config),
    channel_resolver: Callable[
        [str], ChannelPort
    ] = Depends(get_channel_resolver),
) -> TestConnectionResponse:
    """Run the channel's connectivity probe and persist the result.

    The body is optional; omit it to let the use case infer the
    channel kind from the package_key. Supply
    ``{"channel_kind": "..."}`` to override the inference.
    """
    now_iso = to_iso(SystemClock().now())
    explicit_kind = payload.channel_kind if payload else None

    async with db.session_factory() as sess:
        try:
            result = await test_connection_usecase(
                session=sess,
                channel_resolver=channel_resolver,
                connection_id=connection_id,
                channel_kind=explicit_kind,
                now_iso=now_iso,
            )
            await sess.commit()
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return TestConnectionResponse(**result)


@router.post(
    "/{connection_id}/start",
    response_model=StartConnectionResponse,
    summary="Start a connection",
)
async def start_connection_endpoint(
    connection_id: str,
    request: Request,
    db: DatabaseConfig = Depends(get_db_config),
    supervisor: ConnectorSupervisor = Depends(
        get_connector_supervisor
    ),
) -> StartConnectionResponse:
    """Spawn the connector process for this connection.

    Idempotent: calling start on an already-running connection
    returns ``already_running=True`` without side effects.

    Errors:

      * 400 -- connection or package inactive / missing; stored
        manifest invalid.
      * 403 -- the operator has not granted the permissions the
        manifest requires.
      * 409 -- contract mismatch (manifest declares an
        unsupported ``api_contract``).
      * 503 -- restart backoff active (the connector has
        crashed repeatedly within the backoff window).
    """
    async with db.session_factory() as sess:
        try:
            # Build the SecretStore bound to THIS session so it can
            # decrypt keyring / encrypted_db secrets for the merge in
            # `start_connection`. This is the SAME helper the
            # /secrets endpoints use — one code path, one behavior.
            store = _build_store_for_request(request, sess)
            result = await start_connection_usecase(
                session=sess,
                supervisor=supervisor,
                connection_id=connection_id,
                secret_store=store,
            )

            # Manual start implicitly sets auto_start=True: the
            # user's intent is "keep this running from now on,
            # including across server restarts". Stop does the
            # opposite (see stop_connection_endpoint).
            repo = SqlConnectorRepository(sess)
            conn = await repo.get_connection(connection_id)
            if conn is not None and not getattr(
                conn, "auto_start", True
            ):
                await repo.set_auto_start(
                    connection_id, auto_start=True
                )
            await sess.commit()
        except Exception as exc:
            await sess.rollback()
            raise _http_from_error(exc) from exc

    return StartConnectionResponse(**result)


@router.post(
    "/{connection_id}/stop",
    response_model=StopConnectionResponse,
    summary="Stop a connection",
)
async def stop_connection_endpoint(
    connection_id: str,
    db: DatabaseConfig = Depends(get_db_config),
    supervisor: ConnectorSupervisor = Depends(
        get_connector_supervisor
    ),
) -> StopConnectionResponse:
    """Terminate the connector process for this connection.

    Idempotent: stopping an already-stopped connection returns
    ``was_running=False`` and 200 OK.
    """
    async with db.session_factory() as sess:
        try:
            result = await stop_connection_usecase(
                session=sess,
                supervisor=supervisor,
                connection_id=connection_id,
            )

            # Manual stop implicitly clears auto_start: the user
            # explicitly wants this connection OFF, so it must
            # not silently restart on the next server boot. To
            # re-enable auto-restart later, the user clicks Start
            # again (which sets auto_start=True).
            repo = SqlConnectorRepository(sess)
            conn = await repo.get_connection(connection_id)
            if conn is not None and getattr(
                conn, "auto_start", True
            ):
                await repo.set_auto_start(
                    connection_id, auto_start=False
                )
            await sess.commit()
        except Exception as exc:
            await sess.rollback()
            raise _http_from_error(exc) from exc

    return StopConnectionResponse(**result)


@router.post(
    "/{connection_id}/permissions",
    response_model=GrantPermissionsResponse,
    summary="Grant connector permissions",
)
async def grant_permissions_endpoint(
    connection_id: str,
    payload: GrantPermissionsRequest,
    db: DatabaseConfig = Depends(get_db_config),
    supervisor: ConnectorSupervisor = Depends(
        get_connector_supervisor
    ),
) -> GrantPermissionsResponse:
    """Record the operator's permission decision for the package.

    Grants are **per-package**, not per-connection: two
    connections backed by the same package share the grant. The
    response's ``package_key`` field reports which package the
    grant was applied to, so callers are never surprised by
    this scoping.

    The grant is persisted on ``connector_packages`` (so it
    survives restarts) AND mirrored into the supervisor's
    in-memory state (so the next ``start`` sees it immediately,
    without waiting for a bootstrap reload).

    Order is DB-first, memory-second -- a crash between the two
    leaves the DB ahead, and the next bootstrap rehydrates the
    supervisor from the DB. The reverse order would silently
    revoke a grant the operator believed was saved.
    """
    now_iso = to_iso(SystemClock().now())
    async with db.session_factory() as sess:
        try:
            result = await grant_connection_permissions(
                session=sess,
                supervisor=supervisor,
                connection_id=connection_id,
                network=payload.network,
                filesystem=payload.filesystem,
                now_iso=now_iso,
            )
            await sess.commit()
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return GrantPermissionsResponse(**result)



@router.delete(
    "/{connection_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a connection",
)
async def delete_connection_endpoint(
    connection_id: str,
    expected_revision: Annotated[int, Query(...)],
    db: DatabaseConfig = Depends(get_db_config),
    supervisor: ConnectorSupervisor = Depends(
        get_connector_supervisor
    ),
) -> None:
    """Soft-delete a connection.

    If the connection is running, it is stopped first to prevent
    orphaned subprocesses. The row is then soft-deleted
    (``deleted_at`` set, ``status`` forced to 'disabled').

    Requires the exact current revision to prevent accidental
    deletion if the connection was modified concurrently.
    """
    now_iso = to_iso(SystemClock().now())
    async with db.session_factory() as sess:
        try:
            repo = SqlConnectorRepository(sess)
            conn = await repo.get_connection(connection_id)
            if conn is None:
                raise NotFoundError(
                    f"connection {connection_id} not found."
                )

            # Stop the connector process if it is currently alive.
            # A deleted connection must not leave a zombie process.
            is_running = await _compute_is_running(
                conn, sess, supervisor
            )
            if is_running:
                await stop_connection_usecase(
                    session=sess,
                    supervisor=supervisor,
                    connection_id=connection_id,
                )

            # Soft-delete the row (sets deleted_at, status=disabled).
            await repo.soft_delete_connection(
                connection_id=connection_id,
                expected_revision=expected_revision,
                now_iso=now_iso,
            )
            await sess.commit()
        except Exception as exc:
            await sess.rollback()
            raise _http_from_error(exc) from exc

# ---------------------------------------------------------------------------
# Secrets (encrypted-at-rest storage)
# ---------------------------------------------------------------------------
#
# Secrets are stored via ``SecretStore`` which prefers the OS
# keyring and falls back to AES-256-GCM ciphertext in the
# ``connection_secrets`` table. The plaintext NEVER lives in
# ``connections.config_json`` -- a channel adapter that needs a
# secret calls ``store.get_secret`` at runtime instead of reading
# from config.
#
# The endpoints take the ``SecretStore`` per-request rather than
# as a singleton dependency because the store is bound to a
# specific session. Sharing a store across requests would leak
# the session through the store, violating the session-per-request
# model the rest of the API follows.


def _build_store_for_request(
    request: Request, session,
):
    """Build a ``SecretStore`` bound to ``session`` for this call."""
    paths = getattr(request.app.state, "automation_paths", None)
    data_dir = paths.root if paths is not None else None
    return build_default_secret_store(
        session=session, data_dir=data_dir
    )


@router.post(
    "/{connection_id}/secrets/{secret_key}",
    response_model=SetSecretResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Set a secret for a connection",
)
async def set_connection_secret_endpoint(
    connection_id: str,
    secret_key: str,
    payload: SetSecretRequest,
    request: Request,
    db: DatabaseConfig = Depends(get_db_config),
) -> SetSecretResponse:
    """Encrypt ``plaintext`` and store it under ``secret_key``.

    Idempotent: setting the same key twice overwrites in place.
    Use ``backend`` in the response to see whether the OS keyring
    or the encrypted-DB fallback was used (depends on the host).
    """
    now_iso = to_iso(SystemClock().now())

    async with db.session_factory() as sess:
        try:
            store = _build_store_for_request(request, sess)
            secret = await set_connection_secret(
                session=sess,
                store=store,
                connection_id=connection_id,
                secret_key=secret_key,
                plaintext=payload.plaintext,
                now_iso=now_iso,
            )
            await sess.commit()
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return SetSecretResponse(
        connection_id=connection_id,
        secret_key=secret_key,
        backend=secret.backend,
        algorithm=secret.algorithm,
    )


@router.delete(
    "/{connection_id}/secrets/{secret_key}",
    response_model=DeleteSecretResponse,
    summary="Delete a secret for a connection",
)
async def delete_connection_secret_endpoint(
    connection_id: str,
    secret_key: str,
    request: Request,
    db: DatabaseConfig = Depends(get_db_config),
) -> DeleteSecretResponse:
    """Remove ``(connection_id, secret_key)`` from the store.

    Idempotent: deleting a nonexistent key returns
    ``deleted=False`` with 200 OK.
    """
    async with db.session_factory() as sess:
        try:
            store = _build_store_for_request(request, sess)
            removed = await delete_connection_secret(
                session=sess,
                store=store,
                connection_id=connection_id,
                secret_key=secret_key,
            )
            await sess.commit()
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return DeleteSecretResponse(
        connection_id=connection_id,
        secret_key=secret_key,
        deleted=removed,
    )


# ---------------------------------------------------------------------------
# DEBUG: manual fetch_inbound trigger
# ---------------------------------------------------------------------------
#
# TEMPORARY endpoint used during initial connector bring-up to
# verify that `fetch_inbound` works end-to-end. Remove (or gate
# behind a feature flag / admin check) before production.
#
# The production poller will invoke the same RPC method on a
# timer; this endpoint just lets an operator trigger one call
# by hand and inspect the raw messages that Telegram returned.
# It does NOT insert into `inbox_events`.


@router.post(
    "/{connection_id}/debug/fetch-inbound",
    summary="(DEBUG) Manually trigger one fetch_inbound call",
)
async def debug_fetch_inbound_endpoint(
    connection_id: str,
    db: DatabaseConfig = Depends(get_db_config),
    supervisor: ConnectorSupervisor = Depends(
        get_connector_supervisor
    ),
) -> dict:
    async with db.session_factory() as sess:
        repo = SqlConnectorRepository(sess)
        conn = await repo.get_connection(connection_id)
        if conn is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"error": "not_found", "message": "connection not found"},
            )
        package = await repo.get_package(conn.package_id)
        if package is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"error": "not_found", "message": "package not found"},
            )

    runtime = getattr(supervisor, "_runtime", None)
    if runtime is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "error": "no_runtime",
                "message": "supervisor has no runtime reference",
            },
        )

    if not await runtime.is_running(
        package_key=package.package_key,
        version=package.version,
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": "not_running",
                "message": "connector process is not running",
            },
        )

    try:
        response = await runtime.call(
            package_key=package.package_key,
            version=package.version,
            method="connector.fetch_inbound",
            params={"limit": 100},
            timeout_seconds=10,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "error": "fetch_failed",
                "message": str(exc),
            },
        )

    return {
        "connection_id": connection_id,
        "package_key": package.package_key,
        "version": package.version,
        "raw_result": response.result if response.result else {},
    }


@router.post(
    "/{connection_id}/debug/reset-runtime",
    summary="(DEBUG) Force-kill any stale process for this package",
)
async def debug_reset_runtime_endpoint(
    connection_id: str,
    db: DatabaseConfig = Depends(get_db_config),
    supervisor: ConnectorSupervisor = Depends(
        get_connector_supervisor
    ),
) -> dict:
    """Clean up zombie processes for this connection's package.

    Bring-up helper. A crashed connector can leave its
    ``_processes[(package_key, version)]`` handle in the runtime's
    dict with ``returncode=None`` (never reaped), causing
    ``is_running()`` to return True even though no OS process
    exists. This endpoint force-terminates and removes that entry.

    Safe to call any time -- no-op when the process is already
    clean. Idempotent.
    """
    async with db.session_factory() as sess:
        repo = SqlConnectorRepository(sess)
        conn = await repo.get_connection(connection_id)
        if conn is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"error": "not_found"},
            )
        package = await repo.get_package(conn.package_id)
        if package is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"error": "not_found"},
            )

    runtime = getattr(supervisor, "_runtime", None)
    if runtime is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "error": "no_runtime",
                "message": "supervisor has no _runtime attribute",
                "supervisor_attrs": [
                    a for a in dir(supervisor) if not a.startswith("__")
                ],
            },
        )

    # Best-effort: call runtime.stop() which force-terminates and
    # reaps the process. This is a no-op if the process is gone.
    stop_ok = True
    stop_error: str | None = None
    try:
        await runtime.stop(
            package_key=package.package_key,
            version=package.version,
        )
    except Exception as exc:
        stop_ok = False
        stop_error = f"{type(exc).__name__}: {exc}"

    # After stop(), also clear the dict entry in case stop() left it.
    processes = getattr(runtime, "_processes", None)
    cleared = 0
    if isinstance(processes, dict):
        key = (package.package_key, package.version)
        if key in processes:
            processes.pop(key, None)
            cleared = 1

    return {
        "connection_id": connection_id,
        "package_key": package.package_key,
        "version": package.version,
        "stop_ok": stop_ok,
        "stop_error": stop_error,
        "cleared_entries": cleared,
    }


__all__ = ["router"]
