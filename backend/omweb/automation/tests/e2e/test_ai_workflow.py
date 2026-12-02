# backend/omweb/automation/tests/e2e/test_ai_workflow.py

"""End-to-end test: AI_TASK step through the full stack.

Proves that Phase 4 works end-to-end:

    create_run
      -> RunWorker(dispatcher=...)
      -> WorkflowExecutor (dispatcher branch)
      -> StepDispatcher
      -> ModelGateway (fake)
      -> StepRun(output_payload + token_usage)
      -> Run(SUCCEEDED)

Uses a fake ModelGateway -- no real LLM, no vault, no network
access. The peldrun.llm infrastructure itself is covered by the
integration tests in ``test_model_gateway.py``; this file only
proves the wiring between the executor, dispatcher, and gateway.

Design notes
------------

1. **Seed shape**: automation -> workflow_definition -> version
   -> [AI_TASK, END]. Both steps execute in declaration order
   because Phase 4's executor iterates ``workflow.steps``
   sequentially (no transition-following yet -- Phase 5 concern).

2. **Fake gateway** implements the ``ModelGateway`` protocol
   directly. Returns a predetermined output and usage so assertions
   on StepRun fields are deterministic. Accepts an optional
   ``raises`` for error-path coverage.

3. **Dispatcher wiring**: ``RunWorker`` accepts an optional
   ``dispatcher`` parameter (added in Phase 4). When provided,
   ``WorkflowExecutor`` uses it; when ``None``, the executor's
   no-op branch runs (identical to Phase 3, covered by
   ``test_end_to_end.py``). This file exercises only the
   dispatcher path.

4. **Failure path caveat**: the current ``_execute_step`` leaves
   the StepRun at RUNNING when ``_dispatch_step`` raises -- there
   is no step-level transition to FAILED yet (Phase 5 will add
   retry policy and step-level failure handling). The failure test
   only asserts the observable Phase 4 contract: the RUN ends up
   FAILED, not stuck or succeeded.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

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
from omweb.automation.application.workflows.step_dispatcher import (
    StepDispatcher,
)
from omweb.automation.domain.automation.entity import ModelSelection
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
from omweb.automation.ports.model_gateway import (
    StructuredGenerationRequest,
    StructuredGenerationResult,
)
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import ExecutionError
from omweb.automation.workers.run_worker import RunWorker


pytestmark = pytest.mark.asyncio

_NOW = "2025-01-01T10:00:00Z"


# ---------------------------------------------------------------------------
# Test WorkflowLoader (mirrors test_end_to_end.py)
# ---------------------------------------------------------------------------


class _OrmWorkflowLoader:
    """Reads workflow_versions from the DB via the ORM models.

    A minimal inline loader -- Phase 4's WorkflowRepository port
    does not exist yet, and this file only needs to prove the
    executor consumes a real WorkflowVersion produced by the real
    mapper.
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
# Fake ModelGateway
# ---------------------------------------------------------------------------


class _FakeModelGateway:
    """Deterministic ModelGateway for e2e testing.

    Records every request (for assertions on model resolution and
    prompt forwarding) and returns a fixed response with token
    usage. Optionally raises a pre-configured exception to exercise
    error paths.
    """

    def __init__(
        self,
        response: dict | None = None,
        input_tokens: int | None = 100,
        output_tokens: int | None = 50,
        raises: Exception | None = None,
    ) -> None:
        self._response = (
            response if response is not None else {"answer": 4}
        )
        self._input = input_tokens
        self._output = output_tokens
        self._raises = raises
        self.calls: list[StructuredGenerationRequest] = []

    async def generate_structured(
        self, request: StructuredGenerationRequest
    ) -> StructuredGenerationResult:
        self.calls.append(request)
        if self._raises is not None:
            raise self._raises
        return StructuredGenerationResult(
            output=self._response,
            input_tokens=self._input,
            output_tokens=self._output,
            provider_request_id="fake-req-1",
        )


def _make_dispatcher(gateway: Any) -> StepDispatcher:
    return StepDispatcher(
        model_gateway=gateway,
        default_model=ModelSelection(
            provider_id="fake-provider",
            model_id="fake-model",
        ),
    )


# ---------------------------------------------------------------------------
# Fixtures and seeding
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def session(db_config: DatabaseConfig) -> AsyncIterator[AsyncSession]:
    async with db_config.session_factory() as sess:
        yield sess


async def _seed_ai_workflow(db_config: DatabaseConfig) -> None:
    """Insert automation + workflow [AI_TASK -> END]."""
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
                "'auto-1', 'global', 'seed-ai', 'enabled', 1, "
                "'fake-provider', 'fake-model', '[]', '{}', '{}', "
                "'{}', '{}', '{}', '{}', :now, :now, 1"
                ")"
            ),
            {"now": _NOW},
        )
        await sess.commit()

        defn = new_workflow_definition(
            automation_id="auto-1",
            name="ai-test-wf",
            now_iso=_NOW,
        )
        sess.add(workflow_definition_to_orm(defn))
        await sess.flush()

        version = new_workflow_version(
            definition_id=defn.id,
            version=1,
            steps=[
                WorkflowStep(
                    id="ai_step",
                    type=StepType.AI_TASK,
                    output_schema={"type": "object"},
                    settings={
                        "system_prompt": "You are a calculator.",
                        "user_prompt": "What is 2+2?",
                        "max_output_tokens": 100,
                    },
                ),
                WorkflowStep(id="end", type=StepType.END),
            ],
            created_by="test",
            now_iso=_NOW,
        )
        version_row, step_rows = workflow_version_to_orm_parts(version)
        sess.add(version_row)
        # Explicit flush between version and steps -- see ADR-005.
        await sess.flush()
        for s in step_rows:
            sess.add(s)
        await sess.commit()


async def _create_test_run(
    db_config: DatabaseConfig, idempotency_key: str = "ai-key-1"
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


def _make_worker(
    db_config: DatabaseConfig, dispatcher: StepDispatcher
) -> RunWorker:
    return RunWorker(
        db_config=db_config,
        worker_id="w-ai-e2e",
        workflow_loader=_OrmWorkflowLoader(db_config),
        dispatcher=dispatcher,
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestAiWorkflowHappyPath:
    async def test_run_succeeds(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_ai_workflow(db_config)
        run = await _create_test_run(db_config)

        gateway = _FakeModelGateway()
        worker = _make_worker(db_config, _make_dispatcher(gateway))
        did_work = await worker.run_once(now_iso=_NOW)
        assert did_work is True

        run_repo = SqlRunRepository(session)
        final = await run_repo.get(run.id)
        assert final is not None
        assert final.status is RunStatus.SUCCEEDED

    async def test_ai_step_output_persisted(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_ai_workflow(db_config)
        run = await _create_test_run(
            db_config, idempotency_key="ai-key-2"
        )

        gateway = _FakeModelGateway(response={"answer": 4})
        worker = _make_worker(db_config, _make_dispatcher(gateway))
        await worker.run_once(now_iso=_NOW)

        step_repo = SqlStepRunRepository(session)
        steps = await step_repo.list_for_run(run.id)
        assert len(steps) == 2
        # Chronological order: ai_step first, then end.
        assert steps[0].step_id == "ai_step"
        assert steps[1].step_id == "end"

        ai_step = steps[0]
        assert ai_step.status is StepRunStatus.SUCCEEDED
        assert ai_step.output_payload == {"answer": 4}

    async def test_ai_step_token_usage_persisted(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_ai_workflow(db_config)
        run = await _create_test_run(
            db_config, idempotency_key="ai-key-3"
        )

        gateway = _FakeModelGateway(input_tokens=123, output_tokens=45)
        worker = _make_worker(db_config, _make_dispatcher(gateway))
        await worker.run_once(now_iso=_NOW)

        step_repo = SqlStepRunRepository(session)
        steps = await step_repo.list_for_run(run.id)
        ai_step = next(s for s in steps if s.step_id == "ai_step")

        assert ai_step.token_usage is not None
        assert ai_step.token_usage["input_tokens"] == 123
        assert ai_step.token_usage["output_tokens"] == 45

    async def test_gateway_invoked_with_step_settings(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_ai_workflow(db_config)
        await _create_test_run(
            db_config, idempotency_key="ai-key-4"
        )

        gateway = _FakeModelGateway()
        worker = _make_worker(db_config, _make_dispatcher(gateway))
        await worker.run_once(now_iso=_NOW)

        assert len(gateway.calls) == 1
        captured = gateway.calls[0]
        assert captured.system_prompt == "You are a calculator."
        assert captured.user_prompt == "What is 2+2?"
        assert captured.output_schema == {"type": "object"}
        assert captured.max_output_tokens == 100
        # Default model from dispatcher is used (step declares none).
        assert captured.model.provider_id == "fake-provider"
        assert captured.model.model_id == "fake-model"


class TestAiWorkflowFailurePath:
    async def test_gateway_error_fails_run(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        """A gateway error transitions the run to FAILED.

        Note: the current ``_execute_step`` leaves the StepRun at
        RUNNING when ``_dispatch_step`` raises -- there is no
        step-level transition to FAILED yet (Phase 5 will add retry
        policy and step-level failure handling). The test asserts
        only the observable Phase 4 contract: the run ends up
        FAILED, not stuck or succeeded.
        """
        await _seed_ai_workflow(db_config)
        run = await _create_test_run(
            db_config, idempotency_key="ai-key-5"
        )

        gateway = _FakeModelGateway(
            raises=ExecutionError(
                "model unavailable",
                extra={"provider_id": "fake-provider"},
            )
        )
        worker = _make_worker(db_config, _make_dispatcher(gateway))
        await worker.run_once(now_iso=_NOW)

        run_repo = SqlRunRepository(session)
        final = await run_repo.get(run.id)
        assert final is not None
        assert final.status is RunStatus.FAILED
        assert final.error is not None
        assert final.error["code"] == "step_execution_failed"
