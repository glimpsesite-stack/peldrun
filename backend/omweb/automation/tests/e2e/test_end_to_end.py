# backend/omweb/automation/tests/e2e/test_end_to_end.py

"""End-to-end test: from trigger to a terminal run status.

This is the test that proves the whole platform works. It exercises
the entire stack -- every layer built so far:

    create_run  ->  RunRepository  ->  runs table
                ->  DurableQueue   ->  run_queue table
    RunWorker   ->  WorkflowExecutor  ->  workflow tables
                ->  StepRunRepository  ->  run_steps table

The workflow in each test is a single END step -- the simplest
"workflow" that does nothing. That is sufficient to prove the
durable execution loop works; Phase 4 adds real step types without
touching this test.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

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
from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.adapters.persistence.repositories.step_run_repo import (
    SqlStepRunRepository,
)
from omweb.automation.adapters.queue.sqlite_queue import (
    SqliteDurableQueue,
)
from omweb.automation.application.runs.create import create_run
from omweb.automation.application.workflows.execute import (
    WorkflowLoader,
)
from omweb.automation.domain.automation.status import (
    RunStatus,
    StepRunStatus,
)
from omweb.automation.domain.workflow.definition import (
    new_workflow_definition,
    new_workflow_version,
)
from omweb.automation.domain.workflow.step import (
    StepType,
    WorkflowStep,
)
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.workers.run_worker import RunWorker


pytestmark = pytest.mark.asyncio


_NOW = "2025-01-01T10:00:00Z"


# ---------------------------------------------------------------------------
# Test WorkflowLoader (ORM-backed)
# ---------------------------------------------------------------------------


class _OrmWorkflowLoader:
    """Reads workflow_versions from the DB via the ORM models.

    This is deliberately INLINE in the test rather than a shared
    repository. Phase 4 will introduce ``WorkflowRepository`` as a
    proper port; until then, this loader is a test-only helper that
    proves the executor consumes a real ``WorkflowVersion`` produced
    by the real mapper.
    """

    def __init__(self, db_config: DatabaseConfig) -> None:
        self._config = db_config

    async def load(
        self, automation_id: str, workflow_version: int
    ):
        async with self._config.session_factory() as sess:
            result = await sess.execute(
                select(WorkflowDefinitionModel).where(
                    WorkflowDefinitionModel.automation_id == automation_id
                )
            )
            defn = result.scalar_one_or_none()
            if defn is None:
                return None
            result = await sess.execute(
                select(WorkflowVersionModel).where(
                    WorkflowVersionModel.definition_id == defn.id,
                    WorkflowVersionModel.version == workflow_version,
                )
            )
            version_row = result.scalar_one_or_none()
            if version_row is None:
                return None
            result = await sess.execute(
                select(WorkflowStepModel)
                .where(
                    WorkflowStepModel.workflow_version_id == version_row.id
                )
                .order_by(WorkflowStepModel.order_index.asc())
            )
            step_rows = list(result.scalars().all())
            return workflow_version_to_domain(version_row, step_rows)


# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def session(db_config: DatabaseConfig) -> AsyncIterator[AsyncSession]:
    async with db_config.session_factory() as sess:
        yield sess


async def _seed_automation_and_workflow(
    db_config: DatabaseConfig,
) -> None:
    """Insert automation + a workflow version with one END step."""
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

        # Workflow definition + version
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
            steps=[
                WorkflowStep(id="end", type=StepType.END),
            ],
            created_by="test",
            now_iso=_NOW,
        )
        version_row, step_rows = workflow_version_to_orm_parts(version)
        sess.add(version_row)

        # Explicit flush BETWEEN version and steps.
        #
        # WHY: Without relationship() declarations on the ORM models
        # (a deliberate choice -- see ADR-001), SQLAlchemy's unit of
        # work does not reliably order INSERTs across
        # workflow_versions -> workflow_steps by FK dependency in
        # async sessions. Flushing the version first guarantees it
        # exists in the transaction before the step's FK check fires.
        #
        # This is NOT a workaround for a bug -- it is a direct
        # consequence of choosing explicit over implicit dependency
        # graph. In production use cases (workflow creation), the
        # application layer will do this flush explicitly too.
        await sess.flush()

        for s in step_rows:
            sess.add(s)
        await sess.commit()


async def _create_test_run(
    db_config: DatabaseConfig, idempotency_key: str = "e2e-key-1"
):
    async with db_config.session_factory() as sess:
        run_repo = SqlRunRepository(sess)
        queue = SqliteDurableQueue(sess)
        return await create_run(
            automation_id="auto-1",
            workflow_version=1,
            trigger_kind="manual",
            idempotency_key=idempotency_key,
            now_iso=_NOW,
            run_repo=run_repo,
            queue=queue,
        )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestHappyPath:
    async def test_manual_trigger_to_succeeded(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation_and_workflow(db_config)
        run = await _create_test_run(db_config)

        worker = RunWorker(
            db_config=db_config,
            worker_id="w-e2e",
            workflow_loader=_OrmWorkflowLoader(db_config),
        )

        # One worker pass should execute the run.
        did_work = await worker.run_once(now_iso=_NOW)
        assert did_work is True

        # Verify run state.
        run_repo = SqlRunRepository(session)
        final = await run_repo.get(run.id)
        assert final is not None
        assert final.status is RunStatus.SUCCEEDED
        assert final.started_at == _NOW
        assert final.finished_at == _NOW

    async def test_step_run_audit_trail_created(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation_and_workflow(db_config)
        run = await _create_test_run(db_config)

        worker = RunWorker(
            db_config=db_config,
            worker_id="w-e2e",
            workflow_loader=_OrmWorkflowLoader(db_config),
        )
        await worker.run_once(now_iso=_NOW)

        # Exactly one StepRun row exists, with status SUCCEEDED.
        step_repo = SqlStepRunRepository(session)
        steps = await step_repo.list_for_run(run.id)
        assert len(steps) == 1
        assert steps[0].step_id == "end"
        assert steps[0].attempt == 1
        assert steps[0].status is StepRunStatus.SUCCEEDED
        assert steps[0].started_at == _NOW
        assert steps[0].finished_at == _NOW

    async def test_queue_item_marked_done(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation_and_workflow(db_config)
        run = await _create_test_run(db_config)

        worker = RunWorker(
            db_config=db_config,
            worker_id="w-e2e",
            workflow_loader=_OrmWorkflowLoader(db_config),
        )
        await worker.run_once(now_iso=_NOW)

        from omweb.automation.adapters.persistence.models.queue import (
            RunQueueModel,
        )

        stmt = select(RunQueueModel).where(
            RunQueueModel.run_id == run.id
        )
        row = (await session.execute(stmt)).scalar_one()
        assert row.state == "done"
        assert row.completed_at == _NOW


class TestIdempotencyAcrossRetries:
    async def test_re_executing_terminal_run_is_noop(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        """Run already succeeded -> second execute() does nothing."""
        await _seed_automation_and_workflow(db_config)
        run = await _create_test_run(db_config)

        worker = RunWorker(
            db_config=db_config,
            worker_id="w-e2e",
            workflow_loader=_OrmWorkflowLoader(db_config),
        )
        await worker.run_once(now_iso=_NOW)
        # Nothing left in the queue.
        did_work = await worker.run_once(now_iso=_NOW)
        assert did_work is False

        # Re-run the executor directly -- it must NOT create a
        # second StepRun.
        from omweb.automation.application.workflows.execute import (
            WorkflowExecutor,
        )
        run_repo = SqlRunRepository(session)
        step_repo = SqlStepRunRepository(session)
        executor = WorkflowExecutor(
            run_repo=run_repo,
            step_run_repo=step_repo,
            workflow_loader=_OrmWorkflowLoader(db_config),
        )
        await executor.execute(run.id, now_iso=_NOW)

        steps = await step_repo.list_for_run(run.id)
        # Still exactly one step attempt.
        assert len(steps) == 1


class TestFailurePath:
    async def test_missing_workflow_fails_run(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        """No workflow seeded -> executor transitions run to FAILED."""
        # Seed automation only, no workflow.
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

        run = await _create_test_run(db_config)

        worker = RunWorker(
            db_config=db_config,
            worker_id="w-e2e",
            workflow_loader=_OrmWorkflowLoader(db_config),
        )
        await worker.run_once(now_iso=_NOW)

        run_repo = SqlRunRepository(session)
        final = await run_repo.get(run.id)
        assert final is not None
        assert final.status is RunStatus.FAILED
        assert final.error is not None
        assert final.error["code"] == "workflow_not_found"
