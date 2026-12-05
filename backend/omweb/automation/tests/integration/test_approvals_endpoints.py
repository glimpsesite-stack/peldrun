# backend/omweb/automation/tests/integration/test_approvals_endpoints.py

"""Integration tests for the approvals API.

Covers the three endpoints mounted by ``api/v1/approvals.py``:

    GET    /                            list
    GET    /{id}                        read one
    POST   /{id}/decision               approve or deny

The ``client`` fixture from ``conftest.py`` mounts the full
automation router (all sub-routers auto-registered), so these
tests exercise the real HTTP stack without additional app wiring.

Seeding strategy
----------------
Every test that needs a paused run goes through
``_seed_paused_run`` which produces the exact DB state that
``WorkflowExecutor._pause_run`` would leave behind:

  * ``automations`` row (FK target for ``runs`` and ``decisions``)
  * ``workflow_*`` rows (so the run has a real workflow to load)
  * ``runs`` row in ``waiting_approval`` with ``error_json``
    carrying ``approval_id`` / ``decision_id`` / ``action_type`` /
    ``step_id`` -- exactly what ``RunPausedForApproval.as_error_payload``
    emits.
  * ``decisions`` row (satisfies the ``approvals.decision_id`` FK).
  * ``approvals`` row in ``pending`` via the real repository
    (exercises ``create_pending`` in the test setup, catching
    serialization drift early).
  * The ``run_queue`` item is DELETED -- the worker would have
    marked it ``done`` when the pause was processed; leaving a
    ``done`` item behind would make the resume's ``enqueue``
    collide on the ``run_id`` UNIQUE constraint. Deleting it
    simulates the state after queue recycling.
"""

from __future__ import annotations

import json
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text

from omweb.automation.adapters.persistence.repositories.approval_repo import (
    SqlApprovalRepository,
)
from omweb.automation.shared.db.session import DatabaseConfig


pytestmark = pytest.mark.asyncio


_NOW = "2025-01-01T10:00:00Z"
_LONG_EXPIRY = "2030-01-01T00:00:00Z"


# ---------------------------------------------------------------------------
# Seeds
# ---------------------------------------------------------------------------


async def _seed_automation_and_workflow(
    db_config: DatabaseConfig,
) -> None:
    """Insert an automation row + a workflow version with one END step.

    Idempotent: safe to call multiple times per test. Callers that
    need multiple independent runs share the same automation and
    workflow -- only the ``runs`` and ``approvals`` rows differ.
    A second call is a no-op thanks to the ``INSERT OR IGNORE``
    and the presence check on the workflow definition.
    """
    from omweb.automation.adapters.persistence.mappers.workflow_mapper import (
        workflow_definition_to_orm,
        workflow_version_to_orm_parts,
    )
    from omweb.automation.adapters.persistence.models.workflow import (
        WorkflowDefinitionModel,
    )
    from omweb.automation.domain.workflow.definition import (
        new_workflow_definition,
        new_workflow_version,
    )
    from omweb.automation.domain.workflow.step import (
        StepType,
        WorkflowStep,
    )

    async with db_config.session_factory() as sess:
        # OR IGNORE: harmless on first call, no-op on repeat.
        await sess.execute(
            text(
                "INSERT OR IGNORE INTO automations ("
                "id, scope_type, name, status, workflow_version, "
                "model_provider_id, model_model_id, "
                "triggers_json, context_json, policies_json, "
                "budgets_json, concurrency_json, "
                "failure_policy_json, retention_policy_json, "
                "created_at, updated_at, revision"
                ") VALUES ("
                "'auto-1', 'global', 'seed', 'enabled', 1, "
                "'p', 'm', '[]', '{}', '{}', '{}', '{}', '{}', '{}', "
                ":now, :now, 1"
                ")"
            ),
            {"now": _NOW},
        )
        await sess.commit()

        # Skip the workflow creation if it already exists. The
        # definition table has a UNIQUE on automation_id (one
        # definition per automation), so the presence check is a
        # single indexed lookup.
        existing = (
            await sess.execute(
                select(WorkflowDefinitionModel).where(
                    WorkflowDefinitionModel.automation_id == "auto-1"
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            return

        defn = new_workflow_definition(
            automation_id="auto-1",
            name="test-wf",
            now_iso=_NOW,
        )
        sess.add(workflow_definition_to_orm(defn))
        await sess.flush()

        version = new_workflow_version(
            definition_id=defn.id,
            version=1,
            steps=[WorkflowStep(id="end", type=StepType.END)],
            created_by="test",
            now_iso=_NOW,
        )
        version_row, step_rows = workflow_version_to_orm_parts(version)
        sess.add(version_row)
        await sess.flush()  # ADR-005: parent before child
        for s in step_rows:
            sess.add(s)
        await sess.commit()


async def _seed_paused_run(
    db_config: DatabaseConfig,
    *,
    run_status: str = "waiting_approval",
    approval_status: str = "pending",
) -> dict:
    """Create a run in WAITING_APPROVAL with a pending approval.

    Returns a dict with the ids needed by the tests:
    ``{"run_id": ..., "approval_id": ..., "decision_id": ...}``.

    Parameters override the terminal state for guard tests:
    ``run_status`` and ``approval_status`` change the seeded
    values without changing the seed structure.
    """
    from omweb.automation.adapters.persistence.repositories.run_repo import (
        SqlRunRepository,
    )
    from omweb.automation.adapters.queue.sqlite_queue import (
        SqliteDurableQueue,
    )
    from omweb.automation.application.runs.create import create_run

    await _seed_automation_and_workflow(db_config)

    idem_key = f"e2e-{uuid.uuid4()}"
    async with db_config.session_factory() as sess:
        run = await create_run(
            automation_id="auto-1",
            workflow_version=1,
            trigger_kind="manual",
            idempotency_key=idem_key,
            now_iso=_NOW,
            run_repo=SqlRunRepository(sess),
            queue=SqliteDurableQueue(sess),
        )

    decision_id = f"dec-{uuid.uuid4()}"

    # Insert decision row (FK target for approvals.decision_id).
    async with db_config.session_factory() as sess:
        await sess.execute(
            text(
                "INSERT INTO decisions ("
                "id, run_id, automation_id, action_type, action_ref, "
                "decision, reason_code, reason_detail_json, "
                "policy_id, created_at"
                ") VALUES ("
                ":did, :rid, 'auto-1', 'send_email', NULL, "
                "'require_approval', 'policy_matched', '{}', NULL, :now"
                ")"
            ),
            {"did": decision_id, "rid": run.id, "now": _NOW},
        )
        await sess.commit()

    # Create approval via the real repo -- exercises create_pending.
    async with db_config.session_factory() as sess:
        approval_repo = SqlApprovalRepository(sess)
        approval = await approval_repo.create_pending(
            decision_id=decision_id,
            run_id=run.id,
            automation_id="auto-1",
            action_type="send_email",
            action_ref=None,
            payload={"to": "operator@example.com"},
            requested_at=_NOW,
            expires_at=_LONG_EXPIRY,
        )
        await sess.commit()

    # Transition run to WAITING_APPROVAL, delete queue item, and
    # optionally mutate the approval status for guard tests.
    error_payload = {
        "code": "waiting_approval",
        "approval_id": approval.approval_id,
        "decision_id": decision_id,
        "action_type": "send_email",
        "step_id": "step-1",
    }
    async with db_config.session_factory() as sess:
        await sess.execute(
            text("DELETE FROM run_queue WHERE run_id = :rid"),
            {"rid": run.id},
        )
        await sess.execute(
            text(
                "UPDATE runs SET status=:st, error_json=:err, "
                "updated_at=:now, started_at=:now "
                "WHERE id=:rid"
            ),
            {
                "st": run_status,
                "err": json.dumps(error_payload, sort_keys=True),
                "rid": run.id,
                "now": _NOW,
            },
        )
        if approval_status != "pending":
            await sess.execute(
                text(
                    "UPDATE approvals SET status=:st, "
                    "decided_at=:now, decided_by='seed', "
                    "reason='seeded' WHERE id=:aid"
                ),
                {
                    "st": approval_status,
                    "aid": approval.approval_id,
                    "now": _NOW,
                },
            )
        await sess.commit()

    return {
        "run_id": run.id,
        "approval_id": approval.approval_id,
        "decision_id": decision_id,
    }


# ===========================================================================
# GET /approvals
# ===========================================================================


class TestListApprovals:
    async def test_empty_returns_empty_list(
        self, client: AsyncClient
    ) -> None:
        r = await client.get("/api/automation/v1/approvals")
        assert r.status_code == 200
        assert r.json() == {"items": [], "count": 0}

    async def test_returns_seeded_row(
        self,
        client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        seeded = await _seed_paused_run(db_config)
        r = await client.get("/api/automation/v1/approvals")
        assert r.status_code == 200
        body = r.json()
        assert body["count"] == 1
        item = body["items"][0]
        assert item["approval_id"] == seeded["approval_id"]
        assert item["status"] == "pending"
        assert item["action_type"] == "send_email"

    async def test_filter_by_status_pending_excludes_others(
        self,
        client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        await _seed_paused_run(db_config)
        await _seed_paused_run(
            db_config, approval_status="approved"
        )
        r = await client.get(
            "/api/automation/v1/approvals", params={"status": "pending"}
        )
        assert r.json()["count"] == 1

    async def test_filter_status_all_returns_all(
        self,
        client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        await _seed_paused_run(db_config)
        await _seed_paused_run(
            db_config, approval_status="approved"
        )
        await _seed_paused_run(
            db_config, approval_status="denied"
        )
        r = await client.get(
            "/api/automation/v1/approvals", params={"status": "all"}
        )
        assert r.json()["count"] == 3

    async def test_filter_by_run_id(
        self,
        client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        a = await _seed_paused_run(db_config)
        await _seed_paused_run(db_config)
        r = await client.get(
            "/api/automation/v1/approvals",
            params={"run_id": a["run_id"]},
        )
        assert r.json()["count"] == 1
        assert r.json()["items"][0]["approval_id"] == a["approval_id"]

    async def test_limit_caps_result(
        self,
        client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        for _ in range(3):
            await _seed_paused_run(db_config)
        r = await client.get(
            "/api/automation/v1/approvals",
            params={"limit": 2, "status": "all"},
        )
        assert r.json()["count"] == 2


# ===========================================================================
# GET /approvals/{id}
# ===========================================================================


class TestGetApproval:
    async def test_found(
        self,
        client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        seeded = await _seed_paused_run(db_config)
        r = await client.get(
            f"/api/automation/v1/approvals/{seeded['approval_id']}"
        )
        assert r.status_code == 200
        assert r.json()["approval_id"] == seeded["approval_id"]
        assert r.json()["run_id"] == seeded["run_id"]
        assert r.json()["decision_id"] == seeded["decision_id"]

    async def test_not_found_returns_404(
        self, client: AsyncClient
    ) -> None:
        r = await client.get(
            "/api/automation/v1/approvals/does-not-exist"
        )
        assert r.status_code == 404
        assert r.json()["detail"]["error"] == "not_found"


# ===========================================================================
# POST /approvals/{id}/decision
# ===========================================================================


class TestDecideApproval:
    async def test_approve_happy_path(
        self,
        client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        seeded = await _seed_paused_run(db_config)
        r = await client.post(
            f"/api/automation/v1/approvals/{seeded['approval_id']}/decision",
            json={
                "approved": True,
                "decided_by": "operator@local",
                "reason": "looks fine",
            },
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["approval"]["status"] == "approved"
        assert body["approval"]["decided_by"] == "operator@local"
        assert body["approval"]["reason"] == "looks fine"
        assert body["run_status"] == "running"
        assert body["resumed"] is True
        assert body["run_id"] == seeded["run_id"]

        # Verify DB side-effects.
        async with db_config.session_factory() as sess:
            run_row = (
                await sess.execute(
                    text(
                        "SELECT status, error_json FROM runs "
                        "WHERE id=:rid"
                    ),
                    {"rid": seeded["run_id"]},
                )
            ).first()
            assert run_row is not None
            assert run_row[0] == "running"
            # error_json is cleared (empty dict) after resume.
            assert json.loads(run_row[1] or "null") == {}

            queue_row = (
                await sess.execute(
                    text(
                        "SELECT state FROM run_queue "
                        "WHERE run_id=:rid"
                    ),
                    {"rid": seeded["run_id"]},
                )
            ).first()
            assert queue_row is not None
            assert queue_row[0] == "pending"

    async def test_deny_happy_path(
        self,
        client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        seeded = await _seed_paused_run(db_config)
        r = await client.post(
            f"/api/automation/v1/approvals/{seeded['approval_id']}/decision",
            json={
                "approved": False,
                "decided_by": "operator@local",
                "reason": "wrong recipient",
            },
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["approval"]["status"] == "denied"
        assert body["run_status"] == "failed"
        assert body["resumed"] is False

        # Verify: run is FAILED with approval_denied, and no
        # queue item was created.
        async with db_config.session_factory() as sess:
            run_row = (
                await sess.execute(
                    text(
                        "SELECT status, error_json FROM runs "
                        "WHERE id=:rid"
                    ),
                    {"rid": seeded["run_id"]},
                )
            ).first()
            assert run_row is not None
            assert run_row[0] == "failed"
            err = json.loads(run_row[1])
            assert err["code"] == "approval_denied"
            assert err["approval_id"] == seeded["approval_id"]
            assert err["reason"] == "wrong recipient"

            queue_row = (
                await sess.execute(
                    text(
                        "SELECT COUNT(*) FROM run_queue "
                        "WHERE run_id=:rid"
                    ),
                    {"rid": seeded["run_id"]},
                )
            ).scalar()
            assert queue_row == 0

    async def test_already_decided_returns_400(
        self,
        client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        seeded = await _seed_paused_run(db_config)
        r1 = await client.post(
            f"/api/automation/v1/approvals/{seeded['approval_id']}/decision",
            json={"approved": True, "decided_by": "op"},
        )
        assert r1.status_code == 200
        r2 = await client.post(
            f"/api/automation/v1/approvals/{seeded['approval_id']}/decision",
            json={"approved": True, "decided_by": "op"},
        )
        assert r2.status_code == 400
        assert "no longer pending" in r2.json()["detail"]["message"]

    async def test_not_found_returns_404(
        self, client: AsyncClient
    ) -> None:
        r = await client.post(
            "/api/automation/v1/approvals/does-not-exist/decision",
            json={"approved": True, "decided_by": "op"},
        )
        assert r.status_code == 404

    async def test_run_not_waiting_approval_returns_400(
        self,
        client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        # Seed normally then flip the run out of WAITING_APPROVAL,
        # leaving the approval still pending. The endpoint's pre-
        # check passes (approval pending) but the resume use case
        # raises because the run is not in the expected state.
        seeded = await _seed_paused_run(db_config)
        async with db_config.session_factory() as sess:
            await sess.execute(
                text(
                    "UPDATE runs SET status='succeeded' WHERE id=:rid"
                ),
                {"rid": seeded["run_id"]},
            )
            await sess.commit()
        r = await client.post(
            f"/api/automation/v1/approvals/{seeded['approval_id']}/decision",
            json={"approved": True, "decided_by": "op"},
        )
        assert r.status_code == 400
        assert "not waiting for approval" in r.json()["detail"]["message"]

    async def test_invalid_body_returns_422(
        self,
        client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        seeded = await _seed_paused_run(db_config)
        r = await client.post(
            f"/api/automation/v1/approvals/{seeded['approval_id']}/decision",
            json={"decided_by": "op"},  # missing "approved"
        )
        assert r.status_code in {400, 422}

    async def test_empty_decided_by_returns_422(
        self,
        client: AsyncClient,
        db_config: DatabaseConfig,
    ) -> None:
        seeded = await _seed_paused_run(db_config)
        r = await client.post(
            f"/api/automation/v1/approvals/{seeded['approval_id']}/decision",
            json={"approved": True, "decided_by": ""},
        )
        assert r.status_code in {400, 422}
