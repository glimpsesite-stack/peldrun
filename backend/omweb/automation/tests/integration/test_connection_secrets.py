# backend/omweb/automation/tests/integration/test_connection_secrets.py

"""Integration tests for the connection secrets endpoints.

Covers the round-trip (set -> read via store -> matches), the
idempotency contract (set twice overwrites), the delete contract
(idempotent), and the error surface (missing connection).

A session-scoped fixture sets ``AUTOMATION_MASTER_KEY`` so the
``SecretStore`` can build without needing ``data_dir`` on the
app state (which the test fixture does not populate).
"""

from __future__ import annotations

import base64
import secrets as _secrets

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text

from omweb.automation.adapters.persistence.models.connector import (
    ConnectionSecretModel,
)
from omweb.automation.adapters.secrets.os_keyring import (
    build_default_secret_store,
)
from omweb.automation.shared.db.session import DatabaseConfig


pytestmark = pytest.mark.asyncio


_NOW = "2025-01-01T10:00:00Z"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _master_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Provide a fresh AES-256 key for every test."""
    key = _secrets.token_bytes(32)
    encoded = (
        base64.urlsafe_b64encode(key).decode("ascii").rstrip("=")
    )
    monkeypatch.setenv("AUTOMATION_MASTER_KEY", encoded)


async def _seed_connection(
    db_config: DatabaseConfig,
    *,
    connection_id: str = "conn-secret-1",
    package_id: str = "pkg-secret-1",
    project_id: str = "proj-1",
) -> str:
    async with db_config.session_factory() as sess:
        await sess.execute(
            text(
                "INSERT OR IGNORE INTO connector_packages ("
                "id, package_key, version, name, manifest_json, "
                "source, source_hash, status, created_at, updated_at"
                ") VALUES ("
                ":pid, 'telegram', '1.0.0', 'Telegram', '{}', "
                "'bundled', 'aaaaaaaaaaaaaaaa', 'active', :now, :now"
                ")"
            ),
            {"pid": package_id, "now": _NOW},
        )
        await sess.execute(
            text(
                "INSERT OR IGNORE INTO connections ("
                "id, package_id, scope_type, project_id, name, "
                "status, health, config_json, rate_limit_json, "
                "created_at, updated_at, revision"
                ") VALUES ("
                ":cid, :pid, 'project', :proj, 'Secret Test', "
                "'active', 'unknown', '{}', '{}', :now, :now, 1"
                ")"
            ),
            {
                "cid": connection_id,
                "pid": package_id,
                "proj": project_id,
                "now": _NOW,
            },
        )
        await sess.commit()
    return connection_id


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestSetSecret:
    async def test_set_and_round_trip(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        connection_id = await _seed_connection(db_config)

        resp = await client.post(
            f"/api/automation/v1/connections/{connection_id}/secrets/bot_token",
            json={"plaintext": "my-bot-token-value"},
        )
        assert resp.status_code == 201, resp.text
        body = resp.json()
        assert body["connection_id"] == connection_id
        assert body["secret_key"] == "bot_token"
        # Either keyring (when available in the test env) or
        # encrypted_db. Both are valid.
        assert body["backend"] in ("keyring", "encrypted_db")
        assert "plaintext" not in body
        assert "ciphertext" not in body

        # Verify the plaintext round-trips through the store.
        async with db_config.session_factory() as sess:
            store = build_default_secret_store(
                session=sess, data_dir=None
            )
            plain = await store.get_secret(
                connection_id=connection_id,
                secret_key="bot_token",
                project_id="proj-1",
            )
        assert plain == "my-bot-token-value"

    async def test_set_overwrites_in_place(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        connection_id = await _seed_connection(db_config)

        r1 = await client.post(
            f"/api/automation/v1/connections/{connection_id}/secrets/tok",
            json={"plaintext": "first-value"},
        )
        assert r1.status_code == 201

        r2 = await client.post(
            f"/api/automation/v1/connections/{connection_id}/secrets/tok",
            json={"plaintext": "second-value"},
        )
        assert r2.status_code == 201

        async with db_config.session_factory() as sess:
            store = build_default_secret_store(
                session=sess, data_dir=None
            )
            plain = await store.get_secret(
                connection_id=connection_id,
                secret_key="tok",
                project_id="proj-1",
            )
            # Row count is 1, not 2.
            stmt = select(ConnectionSecretModel).where(
                ConnectionSecretModel.connection_id
                == connection_id,
                ConnectionSecretModel.secret_key == "tok",
            )
            rows = (
                (await sess.execute(stmt)).scalars().all()
            )
        assert plain == "second-value"
        assert len(rows) == 1

    async def test_missing_connection_404(
        self, client: AsyncClient
    ) -> None:
        resp = await client.post(
            "/api/automation/v1/connections/nope/secrets/k",
            json={"plaintext": "v"},
        )
        assert resp.status_code == 404

    async def test_empty_plaintext_rejected(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        connection_id = await _seed_connection(db_config)
        resp = await client.post(
            f"/api/automation/v1/connections/{connection_id}/secrets/k",
            json={"plaintext": ""},
        )
        # Pydantic rejects min_length=1 -> 422 or 400 depending
        # on the app-level handler. The default RequestValidationError
        # normalizer in main.py maps to 400.
        assert resp.status_code in (400, 422)


class TestDeleteSecret:
    async def test_delete_existing(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        connection_id = await _seed_connection(db_config)

        await client.post(
            f"/api/automation/v1/connections/{connection_id}/secrets/k",
            json={"plaintext": "v"},
        )

        resp = await client.delete(
            f"/api/automation/v1/connections/{connection_id}/secrets/k"
        )
        assert resp.status_code == 200
        assert resp.json()["deleted"] is True

        # Second delete is idempotent.
        again = await client.delete(
            f"/api/automation/v1/connections/{connection_id}/secrets/k"
        )
        assert again.status_code == 200
        assert again.json()["deleted"] is False

    async def test_delete_missing_connection_404(
        self, client: AsyncClient
    ) -> None:
        resp = await client.delete(
            "/api/automation/v1/connections/nope/secrets/k"
        )
        assert resp.status_code == 404


__all__: list[str] = []
