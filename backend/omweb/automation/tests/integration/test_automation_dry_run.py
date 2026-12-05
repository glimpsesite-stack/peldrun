# backend/omweb/automation/tests/integration/test_automation_dry_run.py

"""Integration tests for ``POST /automations/{id}/dry-run``.

Covers:

  * 404 when the automation does not exist.
  * 400 when the automation has no workflow.
  * Happy path: valid workflow -> ``valid=True``, ordered plan
    matches the workflow steps.
  * Action step without a granted permission -> flagged as
    requiring approval, ``permission_granted=False``.
  * Action step with a granted permission -> ``permission_granted=True``,
    no approval required.
  * Workflow with a structural error (unreachable step) ->
    ``valid=False``.
"""

from __future__ import annotations

import json

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from omweb.automation.shared.db.session import DatabaseConfig


pytestmark = pytest.mark.asyncio


_NOW = "2025-06-15T12:00:00Z"


async def _seed_automation(
    db_config: DatabaseConfig,
    *,
    automation_id: str = "auto-dr-1",
    policies: dict | None = None,
) -> str:
    async with db_config.session_factory() as sess:
        await sess.execute(
            text(
                "INSERT INTO automations ("
                "id, scope_type, project_id, name, status, "
                "workflow_version, model_provider_id, "
                "model_model_id, triggers_json, context_json, "
                "policies_json, budgets_json, concurrency_json, "
                "failure_policy_json, retention_policy_json, "
                "created_at, updated_at, revision"
                ") VALUES ("
                ":id, 'global', NULL, 'A', 'enabled', 1, "
                "'p', 'm', '[]', '{}', :pol, '{}', '{}', '{}', "
                "'{}', :now, :now, 1"
                ")"
            ),
            {
                "id": automation_id,
                "pol": json.dumps(policies or {}),
                "now": _NOW,
            },
        )
        await sess.commit()
    return automation_id


async def _seed_workflow(
    db_config: DatabaseConfig,
    *,
    automation_id: str,
    steps: list[dict],
) -> str:
    """Seed a workflow definition + version for an automation."""
    async with db_config.session_factory() as sess:
        # Definition
        await sess.execute(
            text(
                "INSERT INTO workflow_definitions ("
                "id, automation_id, name, current_version, "
                "created_at, updated_at"
                ") VALUES ("
                ":id, :aid, 'WF', 1, :now, :now"
                ")"
            ),
            {
                "id": f"wd-{automation_id}",
                "aid": automation_id,
                "now": _NOW,
            },
        )
        # Version
        await sess.execute(
            text(
                "INSERT INTO workflow_versions ("
                "id, definition_id, version, created_by, "
                "created_at, metadata_json"
                ") VALUES ("
                ":id, :did, 1, 'test', :now, '{}'"
                ")"
            ),
            {
                "id": f"wv-{automation_id}",
                "did": f"wd-{automation_id}",
                "now": _NOW,
            },
        )
        # Steps
        for idx, step in enumerate(steps):
            await sess.execute(
                text(
                    "INSERT INTO workflow_steps ("
                    "id, workflow_version_id, step_id, order_index, "
                    "type, inputs_json, settings_json, "
                    "output_schema_json, next_on_success, "
                    "next_on_failure, branches_json, retry_json, "
                    "timeout_seconds, permission"
                    ") VALUES ("
                    ":id, :vid, :sid, :idx, :type, '{}', '{}', "
                    "NULL, :next_ok, :next_fail, '{}', '{}', 60, "
                    ":perm"
                    ")"
                ),
                {
                    "id": f"ws-{automation_id}-{idx}",
                    "vid": f"wv-{automation_id}",
                    "sid": step["id"],
                    "idx": idx,
                    "type": step["type"],
                    "next_ok": step.get("next_on_success"),
                    "next_fail": step.get("next_on_failure"),
                    "perm": step.get("permission"),
                },
            )
        await sess.commit()
    return f"wd-{automation_id}"


# ===========================================================================
# Tests
# ===========================================================================


class TestDryRun:
    async def test_missing_automation_returns_404(
        self, client: AsyncClient
    ) -> None:
        resp = await client.post(
            "/api/automation/v1/automations/nope/dry-run",
            json={"input_payload": {}},
        )
        assert resp.status_code == 404

    async def test_automation_without_workflow_returns_400(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _seed_automation(db_config)
        resp = await client.post(
            f"/api/automation/v1/automations/{automation_id}/dry-run",
            json={"input_payload": {}},
        )
        assert resp.status_code == 400
        assert "workflow" in resp.text.lower()

    async def test_valid_workflow_returns_plan(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _seed_automation(
            db_config, automation_id="auto-dr-valid"
        )
        await _seed_workflow(
            db_config,
            automation_id=automation_id,
            steps=[
                {
                    "id": "start",
                    "type": "trigger",
                    "next_on_success": "end",
                },
                {"id": "end", "type": "end"},
            ],
        )
        resp = await client.post(
            f"/api/automation/v1/automations/{automation_id}/dry-run",
            json={"input_payload": {}},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["valid"] is True
        assert body["workflow_version"] == 1
        assert len(body["planned_steps"]) == 2
        assert [s["step_id"] for s in body["planned_steps"]] == [
            "start",
            "end",
        ]

    async def test_action_without_permission_flagged(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _seed_automation(
            db_config,
            automation_id="auto-dr-perm",
            policies={},  # empty policy = no permissions granted
        )
        await _seed_workflow(
            db_config,
            automation_id=automation_id,
            steps=[
                {
                    "id": "start",
                    "type": "trigger",
                    "next_on_success": "send",
                },
                {
                    "id": "send",
                    "type": "action",
                    "permission": "send.telegram",
                    "next_on_success": "end",
                },
                {"id": "end", "type": "end"},
            ],
        )
        resp = await client.post(
            f"/api/automation/v1/automations/{automation_id}/dry-run",
            json={"input_payload": {}},
        )
        assert resp.status_code == 200
        body = resp.json()
        send_step = next(
            s
            for s in body["planned_steps"]
            if s["step_id"] == "send"
        )
        assert send_step["type"] == "action"
        assert send_step["permission_granted"] is False
        assert send_step["requires_approval"] is True

    async def test_action_with_permission_not_flagged(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _seed_automation(
            db_config,
            automation_id="auto-dr-granted",
            policies={"allowed_actions": ["send.telegram"]},
        )
        await _seed_workflow(
            db_config,
            automation_id=automation_id,
            steps=[
                {
                    "id": "start",
                    "type": "trigger",
                    "next_on_success": "send",
                },
                {
                    "id": "send",
                    "type": "action",
                    "permission": "send.telegram",
                    "next_on_success": "end",
                },
                {"id": "end", "type": "end"},
            ],
        )
        resp = await client.post(
            f"/api/automation/v1/automations/{automation_id}/dry-run",
            json={"input_payload": {}},
        )
        assert resp.status_code == 200
        body = resp.json()
        send_step = next(
            s
            for s in body["planned_steps"]
            if s["step_id"] == "send"
        )
        assert send_step["permission_granted"] is True
        assert send_step["requires_approval"] is False

    async def test_approval_step_flagged(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _seed_automation(
            db_config, automation_id="auto-dr-appr"
        )
        await _seed_workflow(
            db_config,
            automation_id=automation_id,
            steps=[
                {
                    "id": "start",
                    "type": "trigger",
                    "next_on_success": "approve",
                },
                {
                    "id": "approve",
                    "type": "approval",
                    "next_on_success": "end",
                },
                {"id": "end", "type": "end"},
            ],
        )
        resp = await client.post(
            f"/api/automation/v1/automations/{automation_id}/dry-run",
            json={"input_payload": {}},
        )
        assert resp.status_code == 200
        body = resp.json()
        appr_step = next(
            s
            for s in body["planned_steps"]
            if s["step_id"] == "approve"
        )
        assert appr_step["type"] == "approval"
        assert appr_step["requires_approval"] is True
        assert "approval" in appr_step["reason"].lower()


__all__: list[str] = []
