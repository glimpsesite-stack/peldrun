# backend/omweb/automation/tests/integration/test_resume_after_approval.py

"""Tests for ``resume_run_after_approval`` and the full pause ->
approve -> execute end-to-end flow.

Two layers under test:

  * ``TestResumeUseCase*`` -- calls the use case directly with
    real repositories and a real ``SqliteDurableQueue``. Asserts
    each side-effect (run status, queue item, error field) in
    isolation.

  * ``TestEndToEnd`` -- full loop via HTTP decision -> worker
    pass -> SUCCEEDED. This is the regression test for the
    Phase 11.2 contract: "an approved run resumes to a terminal
    state without manual intervention."

Seeding mirrors ``test_approvals_endpoints.py`` but lives here
independently so the file can be run on its own without the
approvals API tests.
"""

from __future__ import annotations

import json
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.mappers.workflow_mapper import (
    workflow_definition_to_orm,
    workflow_version_to_domain,
    workflow_version_to_orm_parts,
)
from omweb.automation.adapters.persistence.models.workflow import (
    WorkflowDefinitionModel,
    WorkflowStepModel,
    WorkflowVersionModel,
)
from omweb.automation.adapters.persistence.repositories.approval_repo import (
    SqlApprovalRepository,
)
from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.adapters.queue.sqlite_queue import (
    SqliteDurableQueue,
)
from omweb.automation.application.runs.create import create_run
from omweb.automation.application.runs.resume import (
    resume_run_after_approval,
)
from omweb.automation.domain.automation.status import RunStatus
from omweb.automation.domain.workflow.definition import (
    new_workflow_definition,
    new_workflow_version,
)
from omweb.automation.domain.workflow.step import (
    StepType,
    WorkflowStep,
)
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import ValidationError
from omweb.automation.workers.run_worker import RunWorker


pytestmark = pytest.mark.asyncio


_NOW = "2025-01-01T10:00:00Z"
_LONG_EXPIRY = "2030-01-01T00:00:00Z"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def session(db_config: DatabaseConfig) -> AsyncSession:
    """Plain ``AsyncSession`` for assertions.

    Kept local (not in ``conftest.py``) because it is only used by
    the two end-to-end tests at the bottom of this module. Moving
    it to ``conftest.py`` would force every test module in the
    suite to pay the setup cost, which is measured in tens of
    milliseconds -- acceptable for two tests, wasteful for four
    hundred.
    """
    async with db_config.session_factory() as sess:
        yield sess


# ---------------------------------------------------------------------------
# WorkflowLoader
# ---------------------------------------------------------------------------


class _OrmWorkflowLoader:
    """Minimal ORM-backed ``WorkflowLoader`` for e2e tests."""

    def __init__(self, db_config: DatabaseConfig) -> None:
        self._config = db_config

    async def load(self, automation_id: str, workflow_version: int):
        async with self._config.session_factory() as sess:
            defn = (
                await sess.execute(
                    select(WorkflowDefinitionModel).where(
                        WorkflowDefinitionModel.automation_id
                        == automation_id
                    )
                )
            ).scalar_one_or_none()
            if defn is None:
                return None
            version_row = (
                await sess.execute(
                    select(WorkflowVersionModel).where(
                        WorkflowVersionModel.definition_id == defn.id,
                        WorkflowVersionModel.version == workflow_version,
                    )
                )
            ).scalar_one_or_none()
            if version_row is None:
                return None
            step_rows = (
                (
                    await sess.execute(
                        select(WorkflowStepModel)
                        .where(
                            WorkflowStepModel.workflow_version_id
                            == version_row.id
                        )
                        .order_by(WorkflowStepModel.order_index.asc())
                    )
                )
                .scalars()
                .all()
            )
            return workflow_version_to_domain(
                version_row, list(step_rows)
            )


# ---------------------------------------------------------------------------
# Seeds
# ---------------------------------------------------------------------------


async def _seed_automation_and_workflow(
    db_config: DatabaseConfig,
) -> None:
    async with db_config.session_factory() as sess:
        await sess.execute(
            text(
                "INSERT INTO automations ("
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
        await sess.flush()
        for s in step_rows:
            sess.add(s)
        await sess.commit()


async def _seed_paused_run(
    db_config: DatabaseConfig,
    *,
    approval_status: str = "pending",
) -> dict:
    """Create the exact DB state left by a paused-for-approval run."""
    await _seed_automation_and_workflow(db_config)

    async with db_config.session_factory() as sess:
        run = await create_run(
            automation_id="auto-1",
            workflow_version=1,
            trigger_kind="manual",
            idempotency_key=f"e2e-{uuid.uuid4()}",
            now_iso=_NOW,
            run_repo=SqlRunRepository(sess),
            queue=SqliteDurableQueue(sess),
        )

    decision_id = f"dec-{uuid.uuid4()}"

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

    async with db_config.session_factory() as sess:
        approval = await SqlApprovalRepository(sess).create_pending(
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
                "UPDATE runs SET status='waiting_approval', "
                "error_json=:err, updated_at=:now, started_at=:now "
                "WHERE id=:rid"
            ),
            {
                "err": json.dumps(error_payload, sort_keys=True),
                "rid": run.id,
                "now": _NOW,
            },
        )
        if approval_status != "pending":
            await sess.execute(
                text(
                    "UPDATE approvals SET status=:st, "
                    "decided_at=:now, decided_by='seed' "
                    "WHERE id=:aid"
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


async def _call_resume(
    db_config: DatabaseConfig,
    seeded: dict,
    *,
    approved: bool = True,
    decided_by: str = "op",
    reason: str | None = None,
):
    """Invoke ``resume_run_after_approval`` against a real session."""
    async with db_config.session_factory() as sess:
        run_repo = SqlRunRepository(sess)
        approval_repo = SqlApprovalRepository(sess)
        queue = SqliteDurableQueue(sess)
        result = await resume_run_after_approval(
            run_repo=run_repo,
            approval_port=approval_repo,
            queue=queue,
            run_id=seeded["run_id"],
            approved=approved,
            decided_by=decided_by,
            reason=reason,
            now_iso=_NOW,
        )
    return result


# ===========================================================================
# Direct use case tests
# ===========================================================================


class TestResumeHappyPath:
    async def test_run_becomes_running(
        self,
        db_config: DatabaseConfig,
    ) -> None:
        seeded = await _seed_paused_run(db_config)
        result = await _call_resume(db_config, seeded, approved=True)
        assert result.status is RunStatus.RUNNING
        assert result.error == {}

        async with db_config.session_factory() as sess:
            row = (
                await sess.execute(
                    text(
                        "SELECT status, error_json FROM runs "
                        "WHERE id=:rid"
                    ),
                    {"rid": seeded["run_id"]},
                )
            ).first()
        assert row[0] == "running"
        assert json.loads(row[1]) == {}

    async def test_queue_item_created(
        self,
        db_config: DatabaseConfig,
    ) -> None:
        seeded = await _seed_paused_run(db_config)
        await _call_resume(db_config, seeded, approved=True)

        async with db_config.session_factory() as sess:
            count = (
                await sess.execute(
                    text(
                        "SELECT COUNT(*) FROM run_queue "
                        "WHERE run_id=:rid AND state='pending'"
                    ),
                    {"rid": seeded["run_id"]},
                )
            ).scalar()
        assert count == 1

    async def test_approval_marked_approved(
        self,
        db_config: DatabaseConfig,
    ) -> None:
        seeded = await _seed_paused_run(db_config)
        await _call_resume(
            db_config,
            seeded,
            approved=True,
            decided_by="alice",
            reason="approved",
        )

        async with db_config.session_factory() as sess:
            approval = await SqlApprovalRepository(sess).get(
                seeded["approval_id"]
            )
        assert approval is not None
        assert approval.status == "approved"
        assert approval.decided_by == "alice"
        assert approval.reason == "approved"


class TestResumeDenyPath:
    async def test_run_becomes_failed_with_code(
        self,
        db_config: DatabaseConfig,
    ) -> None:
        seeded = await _seed_paused_run(db_config)
        result = await _call_resume(
            db_config,
            seeded,
            approved=False,
            reason="not authorized",
        )
        assert result.status is RunStatus.FAILED
        assert result.error is not None
        assert result.error["code"] == "approval_denied"
        assert result.error["approval_id"] == seeded["approval_id"]
        assert result.error["reason"] == "not authorized"

    async def test_no_queue_item_created(
        self,
        db_config: DatabaseConfig,
    ) -> None:
        seeded = await _seed_paused_run(db_config)
        await _call_resume(db_config, seeded, approved=False)

        async with db_config.session_factory() as sess:
            count = (
                await sess.execute(
                    text(
                        "SELECT COUNT(*) FROM run_queue "
                        "WHERE run_id=:rid"
                    ),
                    {"rid": seeded["run_id"]},
                )
            ).scalar()
        assert count == 0


class TestResumeGuards:
    async def test_run_not_waiting_raises(
        self,
        db_config: DatabaseConfig,
    ) -> None:
        seeded = await _seed_paused_run(db_config)
        async with db_config.session_factory() as sess:
            await sess.execute(
                text(
                    "UPDATE runs SET status='succeeded' WHERE id=:rid"
                ),
                {"rid": seeded["run_id"]},
            )
            await sess.commit()
        with pytest.raises(ValidationError) as exc_info:
            await _call_resume(db_config, seeded)
        assert "not waiting for approval" in str(exc_info.value)

    async def test_missing_approval_id_raises(
        self,
        db_config: DatabaseConfig,
    ) -> None:
        seeded = await _seed_paused_run(db_config)
        # Strip approval_id from the run's error payload.
        async with db_config.session_factory() as sess:
            await sess.execute(
                text(
                    "UPDATE runs SET error_json=:err WHERE id=:rid"
                ),
                {
                    "err": json.dumps(
                        {"code": "waiting_approval"}, sort_keys=True
                    ),
                    "rid": seeded["run_id"],
                },
            )
            await sess.commit()
        with pytest.raises(ValidationError) as exc_info:
            await _call_resume(db_config, seeded)
        assert "no approval_id" in str(exc_info.value)

    async def test_approval_not_pending_raises(
        self,
        db_config: DatabaseConfig,
    ) -> None:
        seeded = await _seed_paused_run(
            db_config, approval_status="approved"
        )
        with pytest.raises(ValidationError):
            await _call_resume(db_config, seeded)


# ===========================================================================
# Full end-to-end: approve -> worker -> SUCCEEDED
# ===========================================================================


class TestEndToEnd:
    async def test_approve_then_worker_succeeds(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        """The regression test for Phase 11.2.

        Approve the pending approval, then run the worker once.
        The worker must lease the fresh queue item and execute
        the (trivial END-step) workflow to SUCCEEDED. Any bug in
        the resume path -- wrong queue item, wrong run status,
        stale error -- fails this test.
        """
        seeded = await _seed_paused_run(db_config)
        await _call_resume(db_config, seeded, approved=True)

        worker = RunWorker(
            db_config=db_config,
            worker_id="w-resume",
            workflow_loader=_OrmWorkflowLoader(db_config),
        )
        did_work = await worker.run_once(now_iso=_NOW)
        assert did_work is True

        run_repo = SqlRunRepository(session)
        final = await run_repo.get(seeded["run_id"])
        assert final is not None
        assert final.status is RunStatus.SUCCEEDED
        assert final.error == {}

    async def test_deny_keeps_run_failed_without_worker(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        """A denied run must NOT be picked up by the worker."""
        seeded = await _seed_paused_run(db_config)
        await _call_resume(db_config, seeded, approved=False)

        worker = RunWorker(
            db_config=db_config,
            worker_id="w-resume",
            workflow_loader=_OrmWorkflowLoader(db_config),
        )
        did_work = await worker.run_once(now_iso=_NOW)
        assert did_work is False

        run_repo = SqlRunRepository(session)
        final = await run_repo.get(seeded["run_id"])
        assert final is not None
        assert final.status is RunStatus.FAILED
        assert final.error is not None
        assert final.error["code"] == "approval_denied"
