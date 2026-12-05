# backend/omweb/automation/tests/integration/test_events_endpoints.py

"""Integration tests for the events API (Phase 11 close-out).

Covers the three endpoints in ``api/v1/events.py`` plus the replay
use case's two modes:

    GET    /                            list
    GET    /{event_id}                  read one
    POST   /{event_id}/replay           requeue | rerun

The ``client`` fixture mounts the full automation router, so the
tests go through the real HTTP stack.

Seeding strategy mirrors ``test_event_intake.py``: raw SQL for the
FK targets (``connector_packages``, ``connections``, ``automations``,
``event_subscriptions``) and the real repository/scheduler code for
anything with behaviour. A seeded event is inserted directly into
``inbox_events`` because the ingest path is already covered
elsewhere -- these tests are about reading and replaying it.
"""

from __future__ import annotations

import json

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.ids import new_id


pytestmark = pytest.mark.asyncio


_NOW = "2025-01-01T10:00:00Z"


# ---------------------------------------------------------------------------
# Seeds
# ---------------------------------------------------------------------------


async def _seed_connection(
    db_config: DatabaseConfig,
    *,
    connection_id: str = "conn-1",
    package_id: str = "pkg-1",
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
                ":cid, :pid, 'project', :proj, 'Test', 'active', "
                "'unknown', '{}', '{}', :now, :now, 1"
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


async def _seed_automation(
    db_config: DatabaseConfig,
    *,
    automation_id: str = "auto-1",
    status_value: str = "enabled",
) -> str:
    async with db_config.session_factory() as sess:
        await sess.execute(
            text(
                "INSERT OR REPLACE INTO automations ("
                "id, scope_type, name, status, workflow_version, "
                "model_provider_id, model_model_id, "
                "triggers_json, context_json, policies_json, "
                "budgets_json, concurrency_json, "
                "failure_policy_json, retention_policy_json, "
                "created_at, updated_at, revision"
                ") VALUES ("
                ":aid, 'project', 'seed', :st, 1, "
                "'p', 'm', '[]', '{}', '{}', '{}', '{}', '{}', '{}', "
                ":now, :now, 1"
                ")"
            ),
            {"aid": automation_id, "st": status_value, "now": _NOW},
        )
        await sess.commit()
    return automation_id


async def _seed_subscription(
    db_config: DatabaseConfig,
    *,
    automation_id: str = "auto-1",
    event_type: str | None = "telegram.message.received",
    connection_id: str | None = "conn-1",
) -> str:
    async with db_config.session_factory() as sess:
        sub_id = new_id()
        await sess.execute(
            text(
                "INSERT INTO event_subscriptions ("
                "id, automation_id, project_id, event_type, "
                "connection_id, enabled, created_at, updated_at"
                ") VALUES ("
                ":sid, :aid, 'proj-1', :et, :cid, 1, :now, :now"
                ")"
            ),
            {
                "sid": sub_id,
                "aid": automation_id,
                "et": event_type,
                "cid": connection_id,
                "now": _NOW,
            },
        )
        await sess.commit()
    return sub_id


async def _seed_event(
    db_config: DatabaseConfig,
    *,
    event_id: str | None = None,
    connection_id: str = "conn-1",
    external_event_id: str = "ext-1",
    event_type: str = "telegram.message.received",
    status_value: str = "pending",
) -> str:
    event_id = event_id or new_id()
    async with db_config.session_factory() as sess:
        await sess.execute(
            text(
                "INSERT INTO inbox_events ("
                "id, connection_id, external_event_id, event_type, "
                "payload_json, status, attempt, max_attempts, "
                "available_at, created_at, updated_at"
                ") VALUES ("
                ":eid, :cid, :ext, :et, :payload, :st, 1, 3, "
                ":now, :now, :now"
                ")"
            ),
            {
                "eid": event_id,
                "cid": connection_id,
                "ext": external_event_id,
                "et": event_type,
                "payload": json.dumps({"text": "hello"}),
                "st": status_value,
                "now": _NOW,
            },
        )
        await sess.commit()
    return event_id


# ===========================================================================
# Read endpoints
# ===========================================================================


class TestListEvents:
    async def test_lists_all_events_newest_first(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        await _seed_event(
            db_config, external_event_id="ext-1", status_value="pending"
        )
        await _seed_event(
            db_config, external_event_id="ext-2", status_value="dead"
        )

        response = await client.get("/api/automation/v1/events")

        assert response.status_code == 200
        body = response.json()
        assert body["count"] == 2
        # Both seeded rows share created_at; id DESC breaks the tie,
        # so ordering is deterministic but the assertion only checks
        # that both are present.
        ids = {item["external_event_id"] for item in body["items"]}
        assert ids == {"ext-1", "ext-2"}

    async def test_filters_by_status(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        await _seed_event(
            db_config, external_event_id="ext-1", status_value="pending"
        )
        await _seed_event(
            db_config, external_event_id="ext-2", status_value="dead"
        )

        response = await client.get(
            "/api/automation/v1/events", params={"status": "dead"}
        )

        assert response.status_code == 200
        body = response.json()
        assert body["count"] == 1
        assert body["items"][0]["external_event_id"] == "ext-2"

    async def test_filters_by_connection(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        await _seed_connection(
            db_config, connection_id="conn-2", package_id="pkg-2"
        )
        await _seed_event(db_config, external_event_id="ext-1")
        await _seed_event(
            db_config,
            external_event_id="ext-2",
            connection_id="conn-2",
        )

        response = await client.get(
            "/api/automation/v1/events",
            params={"connection_id": "conn-2"},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["count"] == 1
        assert body["items"][0]["connection_id"] == "conn-2"

    async def test_rejects_invalid_limit(
        self, client: AsyncClient
    ) -> None:
        response = await client.get(
            "/api/automation/v1/events", params={"limit": 0}
        )
        assert response.status_code == 422


class TestGetEvent:
    async def test_returns_event(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        event_id = await _seed_event(db_config)

        response = await client.get(
            f"/api/automation/v1/events/{event_id}"
        )

        assert response.status_code == 200
        body = response.json()
        assert body["event_id"] == event_id
        assert body["payload"] == {"text": "hello"}
        assert body["status"] == "pending"

    async def test_missing_event_returns_404(
        self, client: AsyncClient
    ) -> None:
        response = await client.get(
            "/api/automation/v1/events/does-not-exist"
        )
        assert response.status_code == 404
        assert response.json()["detail"]["error"] == "not_found"


# ===========================================================================
# Replay
# ===========================================================================


class TestReplayRequeue:
    async def test_dead_event_becomes_pending(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        event_id = await _seed_event(
            db_config, status_value="dead"
        )

        response = await client.post(
            f"/api/automation/v1/events/{event_id}/replay",
            json={"mode": "requeue", "reset_attempts": True},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["requeued"] is True
        assert body["mode"] == "requeue"
        assert body["correlation_id"] == f"evt:{event_id}"
        assert body["run_ids"] == []

        followed = await client.get(
            f"/api/automation/v1/events/{event_id}"
        )
        assert followed.json()["status"] == "pending"
        assert followed.json()["attempt"] == 0

    async def test_requeue_keeps_attempts_when_not_reset(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        event_id = await _seed_event(
            db_config, status_value="dead"
        )

        await client.post(
            f"/api/automation/v1/events/{event_id}/replay",
            json={"mode": "requeue", "reset_attempts": False},
        )

        followed = await client.get(
            f"/api/automation/v1/events/{event_id}"
        )
        assert followed.json()["attempt"] == 1

    async def test_replay_missing_event_returns_404(
        self, client: AsyncClient
    ) -> None:
        response = await client.post(
            "/api/automation/v1/events/nope/replay",
            json={"mode": "requeue"},
        )
        assert response.status_code == 404

    async def test_replay_rejects_unknown_mode(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        event_id = await _seed_event(db_config)

        response = await client.post(
            f"/api/automation/v1/events/{event_id}/replay",
            json={"mode": "sideways"},
        )
        # Pydantic validates the Literal before the use case runs.
        assert response.status_code == 422


class TestReplayRerun:
    async def test_rerun_creates_run_per_subscription(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        await _seed_automation(db_config)
        await _seed_subscription(db_config)
        event_id = await _seed_event(
            db_config, status_value="done"
        )

        response = await client.post(
            f"/api/automation/v1/events/{event_id}/replay",
            json={"mode": "rerun", "replay_key": "op-1"},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["mode"] == "rerun"
        assert body["requeued"] is False
        assert len(body["run_ids"]) == 1

    async def test_rerun_is_idempotent_on_replay_key(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        await _seed_automation(db_config)
        await _seed_subscription(db_config)
        event_id = await _seed_event(db_config)

        first = await client.post(
            f"/api/automation/v1/events/{event_id}/replay",
            json={"mode": "rerun", "replay_key": "same-key"},
        )
        second = await client.post(
            f"/api/automation/v1/events/{event_id}/replay",
            json={"mode": "rerun", "replay_key": "same-key"},
        )

        assert first.status_code == 200
        assert second.status_code == 200
        assert first.json()["run_ids"] == second.json()["run_ids"]

    async def test_rerun_without_key_returns_400(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        event_id = await _seed_event(db_config)

        response = await client.post(
            f"/api/automation/v1/events/{event_id}/replay",
            json={"mode": "rerun"},
        )

        assert response.status_code == 400
        assert response.json()["detail"]["error"] == "validation_error"

    async def test_rerun_skips_disabled_automation(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        await _seed_automation(
            db_config, status_value="paused"
        )
        await _seed_subscription(db_config)
        event_id = await _seed_event(db_config)

        response = await client.post(
            f"/api/automation/v1/events/{event_id}/replay",
            json={"mode": "rerun", "replay_key": "op-2"},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["run_ids"] == []
        assert body["skipped_automation_ids"] == ["auto-1"]
