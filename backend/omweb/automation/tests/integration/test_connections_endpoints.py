# backend/omweb/automation/tests/integration/test_connections_endpoints.py

"""Integration tests for the connection lifecycle API.

Covers the seven endpoints mounted by ``api/v1/connections.py``:

    GET    /                         list
    POST   /                         create
    GET    /{id}                     read one
    POST   /{id}/test                channel probe
    POST   /{id}/start               spawn connector process
    POST   /{id}/stop                terminate connector process
    POST   /{id}/permissions         grant package permissions

Each class exercises ONE concern (HANDOFF §6.5). The
``connections_client`` fixture builds a per-test FastAPI app with
a controllable fake runtime and a controllable fake channel, so
every test can assert on ``runtime.start_calls``,
``channel.calls``, and ``supervisor._approved`` without monkey-
patching global state.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from omweb.automation.adapters.persistence.repositories.connector_repo import (
    SqlConnectorRepository,
)
from omweb.automation.connectors.supervisor import (
    ConnectorSupervisor,
)
from omweb.automation.ports.channel import ConnectionTestResult
from omweb.automation.shared.clock import SystemClock, to_iso
from omweb.automation.shared.db.session import DatabaseConfig


pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# Valid manifest used by all seeds
# ---------------------------------------------------------------------------


_VALID_MANIFEST: dict = {
    "id": "telegram",
    "version": "1.0.0",
    "name": "Telegram",
    "api_contract": "peldrun.connector.v1",
    "runtime": {
        "type": "python",
        "entry_point": "mypkg:Connector",
    },
    "auth": {"type": "bot_token"},
    "capabilities": {
        "inbound_events": ["message"],
        "outbound_actions": ["send_message"],
        "modes": ["polling"],
    },
    "permissions": {"network": True, "filesystem": False},
}


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _FakeRuntime:
    """Controllable ``ConnectorRuntimePort`` implementation."""

    def __init__(self) -> None:
        self._running: set[tuple[str, str]] = set()
        self.fail_start: bool = False
        self.start_calls: list[dict] = []
        self.stop_calls: list[dict] = []

    async def start(
        self,
        *,
        package_key: str,
        version: str,
        entry_point: str,
        connection_config: dict,
    ):
        self.start_calls.append(
            {
                "package_key": package_key,
                "version": version,
                "entry_point": entry_point,
                "connection_config": connection_config,
            }
        )
        if self.fail_start:
            raise RuntimeError("simulated start failure")
        self._running.add((package_key, version))
        return SimpleNamespace(
            package_key=package_key,
            version=version,
            pid=9999,
            state="running",
        )

    async def stop(self, *, package_key: str, version: str) -> None:
        self.stop_calls.append(
            {"package_key": package_key, "version": version}
        )
        self._running.discard((package_key, version))

    async def health(
        self, *, package_key: str, version: str
    ) -> bool:
        return (package_key, version) in self._running

    async def is_running(
        self, *, package_key: str, version: str
    ) -> bool:
        return (package_key, version) in self._running

    async def stop_all(self) -> None:
        self._running.clear()


class _FakeChannel:
    """Controllable ``ChannelPort`` test double."""

    def __init__(self) -> None:
        self.ok: bool = True
        self.error_code: str | None = None
        self.error_message: str | None = None
        self.details: dict = {}
        self.test_calls: list[str] = []

    async def send(self, request):  # pragma: no cover - unused
        raise NotImplementedError

    async def fetch_inbound(
        self, *, connection_id: str, limit: int = 100
    ):  # pragma: no cover - unused
        return []

    async def test_connection(
        self, *, connection_id: str
    ) -> ConnectionTestResult:
        self.test_calls.append(connection_id)
        return ConnectionTestResult(
            ok=self.ok,
            error_code=self.error_code,
            error_message=self.error_message,
            details=dict(self.details),
        )


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_runtime() -> _FakeRuntime:
    return _FakeRuntime()


@pytest.fixture
def fake_channel() -> _FakeChannel:
    return _FakeChannel()


@pytest.fixture
def fake_supervisor(
    fake_runtime: _FakeRuntime,
) -> ConnectorSupervisor:
    return ConnectorSupervisor(runtime=fake_runtime)


@pytest_asyncio.fixture
async def connections_client(
    db_config: DatabaseConfig,
    fake_runtime: _FakeRuntime,
    fake_channel: _FakeChannel,
    fake_supervisor: ConnectorSupervisor,
) -> AsyncClient:
    """Per-test client bound to a FastAPI app with fakes wired in."""
    from omweb.automation.api.v1.router import (
        router as automation_router,
    )

    def _resolver(kind: str):
        if kind in {"telegram", "email", "webhook", "fake"}:
            return fake_channel
        raise ValueError(f"unknown channel kind {kind!r}")

    test_app = FastAPI()
    test_app.state.automation_db = db_config
    test_app.state.automation_paths = None
    test_app.state.connector_supervisor = fake_supervisor
    test_app.state.channel_resolver = _resolver
    test_app.include_router(
        automation_router, prefix="/api/automation/v1"
    )

    transport = ASGITransport(app=test_app)
    async with AsyncClient(
        transport=transport, base_url="http://test"
    ) as ac:
        yield ac


# ---------------------------------------------------------------------------
# Seed helpers
# ---------------------------------------------------------------------------


async def _seed_package(
    db_config: DatabaseConfig,
    *,
    manifest_overrides: dict | None = None,
    package_key: str = "telegram",
    version: str = "1.0.0",
    source_hash: str = "a" * 32,
    status: str | None = None,
):
    """Persist one ``connector_packages`` row and return its DTO."""
    manifest = {**_VALID_MANIFEST, **(manifest_overrides or {})}
    now_iso = to_iso(SystemClock().now())
    async with db_config.session_factory() as sess:
        repo = SqlConnectorRepository(sess)
        pkg = await repo.add_package(
            package_key=package_key,
            version=version,
            name=manifest.get("name", package_key),
            manifest=manifest,
            source="bundled",
            source_hash=source_hash,
            now_iso=now_iso,
        )
        if status and status != "active":
            await repo.set_package_status(
                package_id=pkg.package_id,
                status=status,
                now_iso=now_iso,
            )
            # Refresh DTO after status change.
            pkg = await repo.get_package(pkg.package_id)
        await sess.commit()
    return pkg


async def _seed_connection(
    db_config: DatabaseConfig,
    package_id: str,
    *,
    scope_type: str = "global",
    project_id: str | None = None,
    name: str = "Default Telegram",
    config: dict | None = None,
    rate_limit: dict | None = None,
):
    """Persist one ``connections`` row and return its DTO."""
    now_iso = to_iso(SystemClock().now())
    async with db_config.session_factory() as sess:
        repo = SqlConnectorRepository(sess)
        conn = await repo.add_connection(
            package_id=package_id,
            scope_type=scope_type,
            project_id=project_id,
            name=name,
            config=config or {},
            rate_limit=rate_limit,
            now_iso=now_iso,
        )
        await sess.commit()
    return conn


# ===========================================================================
# GET /connections  -- list
# ===========================================================================


class TestListConnections:
    async def test_empty_returns_empty_list(
        self, connections_client: AsyncClient
    ) -> None:
        r = await connections_client.get(
            "/api/automation/v1/connections"
        )
        assert r.status_code == 200
        assert r.json() == {"items": [], "count": 0}

    async def test_returns_created_rows(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        pkg = await _seed_package(db_config)
        await _seed_connection(
            db_config, pkg.package_id, name="A"
        )
        await _seed_connection(
            db_config, pkg.package_id, name="B"
        )
        r = await connections_client.get(
            "/api/automation/v1/connections"
        )
        assert r.status_code == 200
        body = r.json()
        assert body["count"] == 2
        names = {c["name"] for c in body["items"]}
        assert names == {"A", "B"}

    async def test_filter_by_scope_type(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        pkg = await _seed_package(db_config)
        await _seed_connection(
            db_config, pkg.package_id, name="global-a"
        )
        await _seed_connection(
            db_config,
            pkg.package_id,
            name="project-a",
            scope_type="project",
            project_id="proj-1",
        )
        r = await connections_client.get(
            "/api/automation/v1/connections",
            params={"scope_type": "project"},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["count"] == 1
        assert body["items"][0]["scope_type"] == "project"
        assert body["items"][0]["project_id"] == "proj-1"

    async def test_filter_by_project_id(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        pkg = await _seed_package(db_config)
        await _seed_connection(
            db_config,
            pkg.package_id,
            scope_type="project",
            project_id="proj-1",
            name="p1",
        )
        await _seed_connection(
            db_config,
            pkg.package_id,
            scope_type="project",
            project_id="proj-2",
            name="p2",
        )
        r = await connections_client.get(
            "/api/automation/v1/connections",
            params={"project_id": "proj-2"},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["count"] == 1
        assert body["items"][0]["name"] == "p2"

    async def test_filter_status_all_returns_both(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        pkg = await _seed_package(db_config)
        conn = await _seed_connection(
            db_config, pkg.package_id, name="to-disable"
        )
        # Soft-disable by direct DB mutation -- no PATCH endpoint
        # exists in Phase 11.1.
        now_iso = to_iso(SystemClock().now())
        async with db_config.session_factory() as sess:
            repo = SqlConnectorRepository(sess)
            await repo.update_connection(
                connection_id=conn.connection_id,
                expected_revision=conn.revision,
                status="disabled",
                now_iso=now_iso,
            )
            await sess.commit()

        r_active = await connections_client.get(
            "/api/automation/v1/connections",
            params={"status": "active"},
        )
        assert r_active.json()["count"] == 0

        r_all = await connections_client.get(
            "/api/automation/v1/connections",
            params={"status": "all"},
        )
        assert r_all.json()["count"] == 1


# ===========================================================================
# POST /connections  -- create
# ===========================================================================


class TestCreateConnection:
    async def test_happy_path(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        pkg = await _seed_package(db_config)
        body = {
            "package_id": pkg.package_id,
            "scope_type": "global",
            "name": "My Telegram",
            "config": {"bot_token_ref": "keyring:tg"},
        }
        r = await connections_client.post(
            "/api/automation/v1/connections", json=body
        )
        assert r.status_code == 201, r.text
        data = r.json()
        assert data["name"] == "My Telegram"
        assert data["status"] == "active"
        assert data["health"] == "unknown"
        assert data["revision"] == 1
        assert data["scope_type"] == "global"
        assert data["project_id"] is None
        # Never leak secrets.
        assert "ciphertext" not in data
        assert "storage_ref" not in data

    async def test_missing_package_returns_400(
        self, connections_client: AsyncClient
    ) -> None:
        body = {
            "package_id": "nonexistent",
            "scope_type": "global",
            "name": "X",
        }
        r = await connections_client.post(
            "/api/automation/v1/connections", json=body
        )
        assert r.status_code == 400
        assert r.json()["detail"]["error"] == "validation_error"

    async def test_inactive_package_returns_400(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        pkg = await _seed_package(
            db_config, status="disabled"
        )
        body = {
            "package_id": pkg.package_id,
            "scope_type": "global",
            "name": "X",
        }
        r = await connections_client.post(
            "/api/automation/v1/connections", json=body
        )
        assert r.status_code == 400

    async def test_global_with_project_id_returns_400(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        pkg = await _seed_package(db_config)
        body = {
            "package_id": pkg.package_id,
            "scope_type": "global",
            "project_id": "proj-1",
            "name": "X",
        }
        r = await connections_client.post(
            "/api/automation/v1/connections", json=body
        )
        assert r.status_code == 400

    async def test_project_without_project_id_returns_400(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        pkg = await _seed_package(db_config)
        body = {
            "package_id": pkg.package_id,
            "scope_type": "project",
            "name": "X",
        }
        r = await connections_client.post(
            "/api/automation/v1/connections", json=body
        )
        assert r.status_code == 400

    async def test_empty_name_returns_422(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        # Pydantic enforces min_length=1 -> 400 (per the app-level
        # RequestValidationError normalizer in main.py; here the
        # test app does not register it, so FastAPI's default 422
        # is returned. Either is acceptable -- the assertion is
        # only that the request is rejected before the DB layer).
        pkg = await _seed_package(db_config)
        body = {
            "package_id": pkg.package_id,
            "scope_type": "global",
            "name": "",
        }
        r = await connections_client.post(
            "/api/automation/v1/connections", json=body
        )
        assert r.status_code in {400, 422}


# ===========================================================================
# GET /connections/{id}
# ===========================================================================


class TestGetConnection:
    async def test_found(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        pkg = await _seed_package(db_config)
        conn = await _seed_connection(
            db_config, pkg.package_id, name="Target"
        )
        r = await connections_client.get(
            f"/api/automation/v1/connections/{conn.connection_id}"
        )
        assert r.status_code == 200
        assert r.json()["connection_id"] == conn.connection_id
        assert r.json()["name"] == "Target"

    async def test_not_found_returns_404(
        self, connections_client: AsyncClient
    ) -> None:
        r = await connections_client.get(
            "/api/automation/v1/connections/does-not-exist"
        )
        assert r.status_code == 404
        assert r.json()["detail"]["error"] == "not_found"


# ===========================================================================
# POST /connections/{id}/test
# ===========================================================================


class TestTestConnection:
    async def test_happy_path_persists_result(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
        fake_channel: _FakeChannel,
    ) -> None:
        pkg = await _seed_package(db_config)
        conn = await _seed_connection(
            db_config, pkg.package_id
        )
        fake_channel.details = {"latency_ms": 42}

        r = await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/test"
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["ok"] is True
        assert data["details"] == {"latency_ms": 42}
        assert fake_channel.test_calls == [conn.connection_id]

        # Persistence check.
        async with db_config.session_factory() as sess:
            repo = SqlConnectorRepository(sess)
            refreshed = await repo.get_connection(
                conn.connection_id
            )
        assert refreshed.health == "healthy"
        assert refreshed.last_tested_at is not None
        assert (
            refreshed.last_tested_result
            and refreshed.last_tested_result["ok"] is True
        )

    async def test_channel_failure_is_persisted(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
        fake_channel: _FakeChannel,
    ) -> None:
        pkg = await _seed_package(db_config)
        conn = await _seed_connection(
            db_config, pkg.package_id
        )
        fake_channel.ok = False
        fake_channel.error_code = "auth_failed"
        fake_channel.error_message = "bad token"

        r = await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/test"
        )
        assert r.status_code == 200
        data = r.json()
        assert data["ok"] is False
        assert data["error_code"] == "auth_failed"

        async with db_config.session_factory() as sess:
            repo = SqlConnectorRepository(sess)
            refreshed = await repo.get_connection(
                conn.connection_id
            )
        assert refreshed.health == "unhealthy"

    async def test_unknown_channel_kind_returns_400(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        # Package key with no recognizable channel name.
        pkg = await _seed_package(
            db_config, package_key="opaque", version="0.0.1"
        )
        conn = await _seed_connection(
            db_config, pkg.package_id
        )
        r = await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/test"
        )
        assert r.status_code == 400
        assert "channel_kind" in r.json()["detail"]["message"].lower()

    async def test_explicit_channel_kind_overrides_inference(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
        fake_channel: _FakeChannel,
    ) -> None:
        pkg = await _seed_package(
            db_config, package_key="opaque", version="0.0.1"
        )
        conn = await _seed_connection(
            db_config, pkg.package_id
        )
        r = await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/test",
            json={"channel_kind": "telegram"},
        )
        assert r.status_code == 200
        assert fake_channel.test_calls == [conn.connection_id]


# ===========================================================================
# POST /connections/{id}/start
# ===========================================================================


class TestStartConnection:
    async def test_happy_path_after_grant(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
        fake_runtime: _FakeRuntime,
    ) -> None:
        pkg = await _seed_package(db_config)
        conn = await _seed_connection(
            db_config, pkg.package_id
        )
        # Grant network permission first.
        g = await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/permissions",
            json={"network": True, "filesystem": False},
        )
        assert g.status_code == 200

        r = await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/start"
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["already_running"] is False
        assert data["package_key"] == "telegram"
        assert data["version"] == "1.0.0"
        # Runtime was actually asked to start.
        assert len(fake_runtime.start_calls) == 1
        call = fake_runtime.start_calls[0]
        assert call["entry_point"] == "mypkg:Connector"
        assert call["package_key"] == "telegram"

    async def test_already_running_is_idempotent(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
        fake_runtime: _FakeRuntime,
    ) -> None:
        pkg = await _seed_package(db_config)
        conn = await _seed_connection(
            db_config, pkg.package_id
        )
        await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/permissions",
            json={"network": True, "filesystem": False},
        )

        r1 = await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/start"
        )
        assert r1.status_code == 200

        r2 = await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/start"
        )
        assert r2.status_code == 200
        assert r2.json()["already_running"] is True
        # Second call must NOT trigger a second spawn.
        assert len(fake_runtime.start_calls) == 1

    async def test_permission_denied_returns_403(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        # Package requires network=True (default manifest);
        # operator has not granted it -> supervisor refuses.
        pkg = await _seed_package(db_config)
        conn = await _seed_connection(
            db_config, pkg.package_id
        )
        r = await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/start"
        )
        assert r.status_code == 403, r.text
        body = r.json()["detail"]
        assert body["error"] == "permission_denied"
        assert "network" in body["denied"]

    async def test_inactive_connection_returns_400(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        pkg = await _seed_package(db_config)
        conn = await _seed_connection(
            db_config, pkg.package_id
        )
        # Grant first so we get past the permission gate, then
        # disable the connection.
        await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/permissions",
            json={"network": True, "filesystem": False},
        )
        now_iso = to_iso(SystemClock().now())
        async with db_config.session_factory() as sess:
            repo = SqlConnectorRepository(sess)
            await repo.update_connection(
                connection_id=conn.connection_id,
                expected_revision=conn.revision,
                status="disabled",
                now_iso=now_iso,
            )
            await sess.commit()

        r = await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/start"
        )
        assert r.status_code == 400

    async def test_invalid_stored_manifest_returns_400(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        # Seed with an unsupported api_contract; the row is
        # accepted by the repo (it only checks dict-ness) but
        # parse_manifest refuses it at start time.
        pkg = await _seed_package(
            db_config,
            manifest_overrides={"api_contract": "unsupported.v9"},
        )
        conn = await _seed_connection(
            db_config, pkg.package_id
        )
        await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/permissions",
            json={"network": True, "filesystem": False},
        )
        r = await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/start"
        )
        assert r.status_code in {400, 409}

    async def test_runtime_start_failure_propagates(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
        fake_runtime: _FakeRuntime,
    ) -> None:
        pkg = await _seed_package(db_config)
        conn = await _seed_connection(
            db_config, pkg.package_id
        )
        await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/permissions",
            json={"network": True, "filesystem": False},
        )
        fake_runtime.fail_start = True
        r = await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/start"
        )
        # The runtime error is a programming / environment failure;
        # the error mapper turns it into 500 with a generic code.
        assert r.status_code == 500
        assert r.json()["detail"]["error"] == "internal_error"


# ===========================================================================
# POST /connections/{id}/stop
# ===========================================================================


class TestStopConnection:
    async def test_happy_path_was_running(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
        fake_runtime: _FakeRuntime,
    ) -> None:
        pkg = await _seed_package(db_config)
        conn = await _seed_connection(
            db_config, pkg.package_id
        )
        await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/permissions",
            json={"network": True, "filesystem": False},
        )
        await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/start"
        )

        r = await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/stop"
        )
        assert r.status_code == 200
        assert r.json()["was_running"] is True
        assert len(fake_runtime.stop_calls) == 1

    async def test_stop_when_not_running_is_idempotent(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        pkg = await _seed_package(db_config)
        conn = await _seed_connection(
            db_config, pkg.package_id
        )
        r = await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/stop"
        )
        assert r.status_code == 200
        assert r.json()["was_running"] is False

    async def test_stop_unknown_connection_returns_400(
        self, connections_client: AsyncClient
    ) -> None:
        r = await connections_client.post(
            "/api/automation/v1/connections/does-not-exist/stop"
        )
        assert r.status_code == 400


# ===========================================================================
# POST /connections/{id}/permissions
# ===========================================================================


class TestGrantPermissions:
    async def test_happy_path_persists_and_updates_supervisor(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
        fake_supervisor: ConnectorSupervisor,
    ) -> None:
        pkg = await _seed_package(db_config)
        conn = await _seed_connection(
            db_config, pkg.package_id
        )
        r = await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/permissions",
            json={"network": True, "filesystem": True},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["package_key"] == "telegram"
        assert body["granted"] == {
            "network": True,
            "filesystem": True,
        }

        # 1. Supervisor memory is updated.
        assert fake_supervisor._approved["telegram"] == {
            "network": True,
            "filesystem": True,
        }

        # 2. DB row is updated.
        async with db_config.session_factory() as sess:
            repo = SqlConnectorRepository(sess)
            refreshed = await repo.get_package(pkg.package_id)
        assert refreshed.approved_permissions == {
            "network": True,
            "filesystem": True,
        }

    async def test_grant_enables_start_then_revoke_blocks_it(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        pkg = await _seed_package(db_config)
        conn = await _seed_connection(
            db_config, pkg.package_id
        )

        # No grant -> 403
        r0 = await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/start"
        )
        assert r0.status_code == 403

        # Grant -> start succeeds
        await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/permissions",
            json={"network": True, "filesystem": False},
        )
        r1 = await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/start"
        )
        assert r1.status_code == 200

        # Explicit revoke (network=False)
        await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/permissions",
            json={"network": False, "filesystem": False},
        )
        # Stop so we are not blocked by is_running early return.
        await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/stop"
        )
        r2 = await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/start"
        )
        assert r2.status_code == 403

    async def test_unknown_connection_returns_400(
        self, connections_client: AsyncClient
    ) -> None:
        r = await connections_client.post(
            "/api/automation/v1/connections/does-not-exist/permissions",
            json={"network": True, "filesystem": False},
        )
        assert r.status_code == 400

    async def test_pydantic_rejects_missing_field(
        self,
        connections_client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        pkg = await _seed_package(db_config)
        conn = await _seed_connection(
            db_config, pkg.package_id
        )
        r = await connections_client.post(
            f"/api/automation/v1/connections/{conn.connection_id}/permissions",
            json={"network": True},  # missing filesystem
        )
        assert r.status_code in {400, 422}
