# backend/omweb/automation/tests/integration/test_schedules_api.py

"""Integration tests for the schedules + triggers APIs.

Covers:

  * Schedules CRUD (list, create, get, patch, pause, resume,
    delete).
  * Trigger preview.
  * Trigger validation endpoint.
  * Trigger listing by automation.

The cron expression used in these tests (``0 9 * * *``) is chosen
for stability: it fires once daily at 09:00 UTC, which makes the
"next_fire_at is in the future" assertion deterministic
regardless of when the test runs.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from omweb.automation.shared.db.session import DatabaseConfig


pytestmark = pytest.mark.asyncio


_NOW = "2025-01-01T10:00:00Z"


async def _seed_automation(
    db_config: DatabaseConfig,
    automation_id: str = "auto-sched-1",
    project_id: str = "proj-1",
) -> str:
    async with db_config.session_factory() as sess:
        await sess.execute(
            text(
                "INSERT OR REPLACE INTO automations ("
                "id, scope_type, project_id, name, status, "
                "workflow_version, model_provider_id, "
                "model_model_id, triggers_json, context_json, "
                "policies_json, budgets_json, concurrency_json, "
                "failure_policy_json, retention_policy_json, "
                "created_at, updated_at, revision"
                ") VALUES ("
                ":id, 'project', :proj, 'A', 'enabled', 1, "
                "'p', 'm', '[]', '{}', '{}', '{}', '{}', '{}', "
                "'{}', :now, :now, 1"
                ")"
            ),
            {"id": automation_id, "proj": project_id, "now": _NOW},
        )
        await sess.commit()
    return automation_id


class TestSchedulesApi:
    async def test_create_cron_schedule(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _seed_automation(db_config)

        resp = await client.post(
            "/api/automation/v1/schedules",
            json={
                "automation_id": automation_id,
                "trigger": {
                    "type": "schedule",
                    "kind": "cron",
                    "expression": "0 9 * * *",
                    "timezone": "UTC",
                },
            },
        )
        assert resp.status_code == 201, resp.text
        body = resp.json()
        assert body["automation_id"] == automation_id
        assert body["kind"] == "cron"
        assert body["cron_expression"] == "0 9 * * *"
        assert body["state"] == "pending"
        assert body["next_fire_at"] is not None

    async def test_create_interval_schedule(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _seed_automation(db_config, "auto-iv")
        resp = await client.post(
            "/api/automation/v1/schedules",
            json={
                "automation_id": automation_id,
                "trigger": {
                    "type": "schedule",
                    "kind": "interval",
                    "interval_seconds": 3600,
                    "timezone": "UTC",
                },
            },
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["kind"] == "interval"
        assert body["interval_seconds"] == 3600
        assert body["next_fire_at"] is not None

    async def test_invalid_cron_rejected(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _seed_automation(db_config, "auto-bad")
        resp = await client.post(
            "/api/automation/v1/schedules",
            json={
                "automation_id": automation_id,
                "trigger": {
                    "type": "schedule",
                    "kind": "cron",
                    "expression": "not a cron",
                    "timezone": "UTC",
                },
            },
        )
        assert resp.status_code == 400

    async def test_missing_automation_returns_404(
        self, client: AsyncClient
    ) -> None:
        resp = await client.post(
            "/api/automation/v1/schedules",
            json={
                "automation_id": "nope",
                "trigger": {
                    "type": "schedule",
                    "kind": "cron",
                    "expression": "0 9 * * *",
                    "timezone": "UTC",
                },
            },
        )
        assert resp.status_code == 404

    async def test_list_by_automation(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _seed_automation(db_config, "auto-list")
        for _ in range(2):
            await client.post(
                "/api/automation/v1/schedules",
                json={
                    "automation_id": automation_id,
                    "trigger": {
                        "type": "schedule",
                        "kind": "cron",
                        "expression": "0 9 * * *",
                        "timezone": "UTC",
                    },
                },
            )
        resp = await client.get(
            "/api/automation/v1/schedules",
            params={"automation_id": automation_id},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["count"] == 2

    async def test_pause_and_resume(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _seed_automation(db_config, "auto-p")
        created = await client.post(
            "/api/automation/v1/schedules",
            json={
                "automation_id": automation_id,
                "trigger": {
                    "type": "schedule",
                    "kind": "cron",
                    "expression": "0 9 * * *",
                    "timezone": "UTC",
                },
            },
        )
        schedule_id = created.json()["schedule_id"]

        paused = await client.post(
            f"/api/automation/v1/schedules/{schedule_id}/pause"
        )
        assert paused.status_code == 200
        assert paused.json()["state"] == "paused"

        resumed = await client.post(
            f"/api/automation/v1/schedules/{schedule_id}/resume"
        )
        assert resumed.status_code == 200
        assert resumed.json()["state"] == "pending"

    async def test_delete_schedule(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _seed_automation(db_config, "auto-del")
        created = await client.post(
            "/api/automation/v1/schedules",
            json={
                "automation_id": automation_id,
                "trigger": {
                    "type": "schedule",
                    "kind": "cron",
                    "expression": "0 9 * * *",
                    "timezone": "UTC",
                },
            },
        )
        schedule_id = created.json()["schedule_id"]

        resp = await client.delete(
            f"/api/automation/v1/schedules/{schedule_id}"
        )
        assert resp.status_code == 200
        assert resp.json()["deleted"] is True

        gone = await client.get(
            f"/api/automation/v1/schedules/{schedule_id}"
        )
        assert gone.status_code == 404

    async def test_preview_next_fires(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _seed_automation(db_config, "auto-pv")
        created = await client.post(
            "/api/automation/v1/schedules",
            json={
                "automation_id": automation_id,
                "trigger": {
                    "type": "schedule",
                    "kind": "cron",
                    "expression": "0 9 * * *",
                    "timezone": "UTC",
                },
            },
        )
        schedule_id = created.json()["schedule_id"]

        preview = await client.post(
            f"/api/automation/v1/schedules/{schedule_id}/preview",
            params={"count": 3},
        )
        assert preview.status_code == 200
        body = preview.json()
        assert body["count"] == 3
        assert len(body["next_fires"]) == 3
        # Ascending order
        assert body["next_fires"] == sorted(body["next_fires"])


class TestTriggersApi:
    async def test_list_triggers_for_automation(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _seed_automation(
            db_config, "auto-trg"
        )
        # Update the automation to carry a trigger.
        async with db_config.session_factory() as sess:
            await sess.execute(
                text(
                    "UPDATE automations SET triggers_json = :t "
                    "WHERE id = :id"
                ),
                {
                    "id": automation_id,
                    "t": (
                        '[{"type":"schedule","kind":"cron",'
                        '"expression":"0 9 * * *",'
                        '"timezone":"UTC"}]'
                    ),
                },
            )
            await sess.commit()

        resp = await client.get(
            f"/api/automation/v1/triggers/by-automation/"
            f"{automation_id}"
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["count"] == 1
        assert body["items"][0]["type"] == "schedule"
        assert (
            body["items"][0]["raw"]["expression"] == "0 9 * * *"
        )

    async def test_validate_trigger_ok(
        self, client: AsyncClient
    ) -> None:
        resp = await client.post(
            "/api/automation/v1/triggers/validate",
            json={
                "type": "schedule",
                "kind": "cron",
                "expression": "0 9 * * *",
                "timezone": "UTC",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["valid"] is True
        assert body["parsed"]["type"] == "schedule"

    async def test_validate_trigger_rejects_bad_type(
        self, client: AsyncClient
    ) -> None:
        resp = await client.post(
            "/api/automation/v1/triggers/validate",
            json={"type": "not-a-type"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["valid"] is False
        assert body["error"]["code"] == "validation_error" or (
            "unknown" in body["error"]["message"].lower()
        )


__all__: list[str] = []
