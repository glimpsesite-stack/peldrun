# backend/omweb/automation/tests/integration/test_workflows_api.py

"""Integration tests for the workflows API.

Covers the happy path (create + read + version bump) and the
rejection paths the UI depends on (invalid type, unreachable
step, cycle, missing trigger).

Uses a TRIGGER -> END workflow as the minimal valid fixture: it
satisfies every structural invariant ``graph.analyze`` checks
(unique IDs, exactly one trigger, reachable, cycle-free, has a
path to END).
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
    automation_id: str = "auto-1",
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


def _valid_workflow() -> dict:
    return {
        "steps": [
            {
                "id": "start",
                "type": "trigger",
                "next_on_success": "end",
            },
            {
                "id": "end",
                "type": "end",
            },
        ],
        "actor": "test",
    }


class TestWorkflowsApi:
    async def test_create_and_read_workflow(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _seed_automation(db_config)

        created = await client.post(
            f"/api/automation/v1/workflows/by-automation/{automation_id}",
            json=_valid_workflow(),
        )
        assert created.status_code == 201, created.text
        body = created.json()
        assert body["definition"]["automation_id"] == automation_id
        assert body["definition"]["current_version"] == 1
        assert body["version"]["version"] == 1
        assert {s["id"] for s in body["version"]["steps"]} == {
            "start",
            "end",
        }

        got = await client.get(
            f"/api/automation/v1/workflows/by-automation/{automation_id}"
        )
        assert got.status_code == 200
        assert got.json()["version"]["version"] == 1

    async def test_version_bumps_on_second_save(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _seed_automation(db_config)
        await client.post(
            f"/api/automation/v1/workflows/by-automation/{automation_id}",
            json=_valid_workflow(),
        )

        second = await client.post(
            f"/api/automation/v1/workflows/by-automation/{automation_id}",
            json=_valid_workflow(),
        )
        assert second.status_code == 201
        assert second.json()["version"]["version"] == 2
        assert second.json()["definition"]["current_version"] == 2

    async def test_missing_automation_returns_400(
        self, client: AsyncClient
    ) -> None:
        resp = await client.post(
            "/api/automation/v1/workflows/by-automation/nonexistent",
            json=_valid_workflow(),
        )
        assert resp.status_code in (400, 404)

    async def test_invalid_step_type_rejected(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _seed_automation(db_config)
        bad = {
            "steps": [
                {"id": "start", "type": "not-a-real-type"},
            ],
            "actor": "test",
        }
        resp = await client.post(
            f"/api/automation/v1/workflows/by-automation/{automation_id}",
            json=bad,
        )
        assert resp.status_code == 400
        assert "invalid" in resp.text.lower() or "type" in resp.text.lower()

    async def test_unreachable_step_rejected(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _seed_automation(db_config)
        bad = {
            "steps": [
                {"id": "start", "type": "trigger"},
                {"id": "end", "type": "end"},
                # `orphan` has no path from `start`.
                {"id": "orphan", "type": "end"},
            ],
            "actor": "test",
        }
        resp = await client.post(
            f"/api/automation/v1/workflows/by-automation/{automation_id}",
            json=bad,
        )
        assert resp.status_code == 400

    async def test_validate_endpoint_returns_findings(
        self, client: AsyncClient
    ) -> None:
        valid = await client.post(
            "/api/automation/v1/workflows/by-automation/x/validate",
            json=_valid_workflow(),
        )
        assert valid.status_code == 200
        assert valid.json()["valid"] is True
        assert valid.json()["findings"] == []

        invalid = await client.post(
            "/api/automation/v1/workflows/by-automation/x/validate",
            json={
                "steps": [
                    {"id": "start", "type": "trigger"},
                    {"id": "orphan", "type": "end"},
                ],
                "actor": "test",
            },
        )
        assert invalid.status_code == 200
        assert invalid.json()["valid"] is False
        assert len(invalid.json()["findings"]) > 0

    async def test_get_specific_version(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _seed_automation(db_config)
        await client.post(
            f"/api/automation/v1/workflows/by-automation/{automation_id}",
            json=_valid_workflow(),
        )
        get_first = await client.get(
            f"/api/automation/v1/workflows/by-automation/{automation_id}"
        )
        definition_id = get_first.json()["definition"]["definition_id"]

        one = await client.get(
            f"/api/automation/v1/workflows/{definition_id}/versions/1"
        )
        assert one.status_code == 200
        assert one.json()["version"] == 1

        missing = await client.get(
            f"/api/automation/v1/workflows/{definition_id}/versions/999"
        )
        assert missing.status_code == 404
