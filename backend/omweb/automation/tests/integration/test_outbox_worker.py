# backend/omweb/automation/tests/integration/test_outbox_worker.py

"""Integration tests for ``OutboxWorker`` and the WAITING_APPROVAL
end-to-end path.

Two groups:

1. ``TestOutboxWorkerDelivery`` -- exercises the worker's per-item
   loop against a real DB and a ``FakeChannel``. Covers the happy
   path, the uncertain path (channel reports uncertainty), and the
   permanent-failure path.

2. ``TestWaitingApprovalEndToEnd`` -- runs a full ``WorkflowExecutor``
   with a ``StepDispatcher`` that has a POLICY broker wired to a
   ``require_approval`` policy. Verifies the run transitions to
   ``WAITING_APPROVAL`` (NOT ``FAILED``) with the approval metadata
   on the run's error field.

The worker tests do NOT spawn connector processes and do NOT touch
the network -- the FakeChannel is the entire boundary.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.channels.fake import FakeChannel
from omweb.automation.adapters.persistence.mappers.workflow_mapper import (
    workflow_definition_to_orm,
    workflow_version_to_domain,
    workflow_version_to_orm_parts,
)
from omweb.automation.adapters.persistence.models.delivery import (
    OutboxModel,
)
from omweb.automation.adapters.persistence.models.workflow import (
    WorkflowDefinitionModel,
    WorkflowStepModel,
    WorkflowVersionModel,
)
from omweb.automation.adapters.persistence.repositories.approval_repo import (
    SqlApprovalRepository,
)
from omweb.automation.adapters.persistence.repositories.automation_repo import (
    SqlAutomationRepository,
)
from omweb.automation.adapters.persistence.repositories.budget_repo import (
    SqlBudgetRepository,
)
from omweb.automation.adapters.persistence.repositories.policy_repo import (
    SqlPolicyRepository,
)
from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.adapters.persistence.repositories.step_run_repo import (
    SqlStepRunRepository,
)
from omweb.automation.application.actions.broker import PolicyBroker
from omweb.automation.application.delivery.enqueue import (
    enqueue_delivery,
)
from omweb.automation.application.workflows.execute import (
    WorkflowExecutor,
)
from omweb.automation.application.workflows.step_dispatcher import (
    StepDispatcher,
)
from omweb.automation.domain.automation.entity import ModelSelection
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
from omweb.automation.workers.outbox_worker import OutboxWorker


pytestmark = pytest.mark.asyncio

_NOW = "2025-01-01T10:00:00Z"


@pytest_asyncio.fixture
async def session(
    db_config: DatabaseConfig,
) -> AsyncIterator[AsyncSession]:
    async with db_config.session_factory() as sess:
        yield sess


async def _seed_prereqs(db_config: DatabaseConfig) -> None:
    async with db_config.session_factory() as sess:
        await sess.execute(
            text(
                "INSERT INTO connector_packages ("
                "id, package_key, version, name, manifest_json, "
                "source, source_hash, status, created_at, updated_at"
                ") VALUES ("
                "'pkg-1','telegram','1.0.0','Telegram','{}',"
                "'bundled','0123456789abcdef','active',:n,:n"
                ")"
            ),
            {"n": _NOW},
        )
        await sess.execute(
            text(
                "INSERT INTO connections ("
                "id, package_id, scope_type, project_id, name, "
                "status, health, config_json, rate_limit_json, "
                "created_at, updated_at, revision"
                ") VALUES ("
                "'conn-1','pkg-1','global',NULL,'test',"
                "'active','unknown','{}','{}',:n,:n,1"
                ")"
            ),
            {"n": _NOW},
        )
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
                "'auto-1','global','seed','enabled',1,"
                "'p','m','[]','{}','{}','{}','{}','{}','{}',:n,:n,1"
                ")"
            ),
            {"n": _NOW},
        )
        await sess.execute(
            text(
                "INSERT INTO runs ("
                "id, automation_id, project_id, workflow_version, "
                "status, trigger_kind, trigger_event_id, "
                "scheduled_for, idempotency_key, input_payload_json, "
                "output_payload_json, error_json, "
                "started_at, finished_at, created_at, updated_at"
                ") VALUES ("
                "'run-1','auto-1',NULL,1,'running','manual',NULL,"
                "NULL,'run-key-1','{}',NULL,NULL,NULL,NULL,:n,:n"
                ")"
            ),
            {"n": _NOW},
        )
        await sess.commit()


async def _enqueue_via_use_case(
    db_config: DatabaseConfig,
    *,
    idempotency_key: str = "outbox-key-1",
) -> str:
    async with db_config.session_factory() as sess:
        from omweb.automation.adapters.persistence.repositories.outbox_repo import (
            SqlOutboxRepository,
        )
        repo = SqlOutboxRepository(sess)
        item = await enqueue_delivery(
            run_id="run-1",
            connection_id="conn-1",
            channel_kind="telegram",
            payload={"chat_id": "123", "text": "hi"},
            idempotency_key=idempotency_key,
            delivery_port=repo,
            now_iso=_NOW,
        )
        await sess.commit()
        return item.id


class TestOutboxWorkerDelivery:
    async def test_happy_path_marks_sent(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_prereqs(db_config)
        item_id = await _enqueue_via_use_case(db_config)

        channel = FakeChannel()
        worker = OutboxWorker(
            db_config=db_config,
            worker_id="w-1",
            channel_resolver=lambda kind: channel,
        )
        did_work = await worker.run_once(now_iso=_NOW)
        assert did_work is True

        async with db_config.session_factory() as fresh:
            row = (
                await fresh.execute(
                    select(OutboxModel).where(
                        OutboxModel.id == item_id
                    )
                )
            ).scalar_one()
            assert row.status == "sent"
            assert row.external_message_id is not None

        assert len(channel.sent) == 1
        req, result = channel.sent[0]
        assert req.connection_id == "conn-1"
        assert result.status == "sent"

    async def test_uncertain_outcome_marks_uncertain(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_prereqs(db_config)
        item_id = await _enqueue_via_use_case(
            db_config, idempotency_key="uncertain-key"
        )

        channel = FakeChannel()
        # Configure the fake to mark this idempotency_key uncertain.
        async with db_config.session_factory() as fresh:
            row = (
                await fresh.execute(
                    select(OutboxModel).where(
                        OutboxModel.id == item_id
                    )
                )
            ).scalar_one()
            channel.uncertain_keys.add(row.idempotency_key)

        worker = OutboxWorker(
            db_config=db_config,
            worker_id="w-1",
            channel_resolver=lambda kind: channel,
        )
        await worker.run_once(now_iso=_NOW)

        async with db_config.session_factory() as fresh:
            row = (
                await fresh.execute(
                    select(OutboxModel).where(
                        OutboxModel.id == item_id
                    )
                )
            ).scalar_one()
            assert row.status == "uncertain"

    async def test_permanent_failure_marks_dead(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_prereqs(db_config)
        item_id = await _enqueue_via_use_case(
            db_config, idempotency_key="dead-key"
        )

        channel = FakeChannel(
            fail_with_code="invalid_payload",
            fail_with_message="simulated permanent failure",
        )
        worker = OutboxWorker(
            db_config=db_config,
            worker_id="w-1",
            channel_resolver=lambda kind: channel,
        )
        await worker.run_once(now_iso=_NOW)

        async with db_config.session_factory() as fresh:
            row = (
                await fresh.execute(
                    select(OutboxModel).where(
                        OutboxModel.id == item_id
                    )
                )
            ).scalar_one()
            assert row.status == "dead"
            assert row.attempts == 1


# ---------------------------------------------------------------------------
# WAITING_APPROVAL end-to-end
# ---------------------------------------------------------------------------


class _OrmWorkflowLoader:
    def __init__(self, db_config: DatabaseConfig) -> None:
        self._config = db_config

    async def load(self, automation_id: str, workflow_version: int):
        async with self._config.session_factory() as sess:
            result = await sess.execute(
                select(WorkflowDefinitionModel).where(
                    WorkflowDefinitionModel.automation_id
                    == automation_id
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
                    WorkflowStepModel.workflow_version_id
                    == version_row.id
                )
                .order_by(WorkflowStepModel.order_index.asc())
            )
            return workflow_version_to_domain(
                version_row, list(result.scalars().all())
            )


async def _seed_workflow_with_action(db_config: DatabaseConfig) -> None:
    async with db_config.session_factory() as sess:
        defn = new_workflow_definition(
            automation_id="auto-1",
            name="approval-wf",
            now_iso=_NOW,
        )
        sess.add(workflow_definition_to_orm(defn))
        await sess.flush()

        version = new_workflow_version(
            definition_id=defn.id,
            version=1,
            steps=[
                WorkflowStep(
                    id="action_step",
                    type=StepType.ACTION,
                    permission="send_email",
                    settings={"action_type": "send_email"},
                ),
                WorkflowStep(id="end", type=StepType.END),
            ],
            created_by="test",
            now_iso=_NOW,
        )
        version_row, step_rows = workflow_version_to_orm_parts(version)
        sess.add(version_row)
        await sess.flush()
        for s in step_rows:
            sess.add(s)
        await sess.commit()


async def _seed_require_approval_policy(
    db_config: DatabaseConfig,
) -> None:
    async with db_config.session_factory() as sess:
        repo = SqlPolicyRepository(sess)
        await repo.add(
            scope_type="automation",
            scope_id="auto-1",
            name="require-approval-test",
            rules=[
                {
                    "action_type": "send_email",
                    "decision": "require_approval",
                    "reason": "test",
                }
            ],
            now_iso=_NOW,
        )
        await sess.commit()


def _make_dispatcher(db_config: DatabaseConfig) -> StepDispatcher:
    # Fresh session for the broker -- it manages its own writes.
    from omweb.automation.shared.db.session import create_database  # noqa: F401

    # Broker uses one shared session via the executor's run to
    # avoid nesting; but the executor constructs the dispatcher
    # ONCE and reuses it. To keep the test simple, we build the
    # broker against a short-lived session managed by the broker
    # call. In practice the API layer builds a fresh session per
    # request. Here we use a lazily-bound session via a small
    # context-managed adapter.
    class _SessionBoundBroker:
        def __init__(self, cfg: DatabaseConfig) -> None:
            self._cfg = cfg

        async def authorize_action(self, request, *, now_iso, **kw):
            async with self._cfg.session_factory() as sess:
                broker = PolicyBroker(
                    approval_port=SqlApprovalRepository(sess),
                    policy_repo=SqlPolicyRepository(sess),
                    automation_repo=SqlAutomationRepository(sess),
                    budget_port=SqlBudgetRepository(sess),
                )
                result = await broker.authorize_action(
                    request, now_iso=now_iso, **kw
                )
                await sess.commit()
                return result

    return StepDispatcher(
        model_gateway=_UnusedGateway(),  # not reached in this test
        default_model=ModelSelection(
            provider_id="p", model_id="m"
        ),
        policy_broker=_SessionBoundBroker(db_config),
        automation_id="auto-1",
        delivery_port=None,
    )


class _UnusedGateway:
    async def generate_structured(self, request):  # pragma: no cover
        raise AssertionError(
            "AI_TASK must not be invoked in approval e2e"
        )


class TestWaitingApprovalEndToEnd:
    async def test_action_require_approval_pauses_run(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_prereqs(db_config)
        await _seed_workflow_with_action(db_config)
        await _seed_require_approval_policy(db_config)

        # Seed the run via raw insert (status pending so the
        # executor promotes it to running).
        async with db_config.session_factory() as sess:
            await sess.execute(
                text(
                    "INSERT INTO runs ("
                    "id, automation_id, project_id, workflow_version, "
                    "status, trigger_kind, trigger_event_id, "
                    "scheduled_for, idempotency_key, input_payload_json, "
                    "output_payload_json, error_json, "
                    "started_at, finished_at, created_at, updated_at"
                    ") VALUES ("
                    "'run-2','auto-1',NULL,1,'pending','manual',NULL,"
                    "NULL,'run-key-2','{}',NULL,NULL,NULL,NULL,:n,:n"
                    ")"
                ),
                {"n": _NOW},
            )
            await sess.commit()

        executor = WorkflowExecutor(
            run_repo=SqlRunRepository(session),
            step_run_repo=SqlStepRunRepository(session),
            workflow_loader=_OrmWorkflowLoader(db_config),
            dispatcher=_make_dispatcher(db_config),
        )

        final = await executor.execute("run-2", now_iso=_NOW)

        assert final.status is RunStatus.WAITING_APPROVAL
        assert final.error is not None
        assert final.error["code"] == "waiting_approval"
        assert final.error["action_type"] == "send_email"
        assert final.error["step_id"] == "action_step"
        assert final.error["approval_id"]

    async def test_pending_approval_row_created(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_prereqs(db_config)
        await _seed_workflow_with_action(db_config)
        await _seed_require_approval_policy(db_config)
        async with db_config.session_factory() as sess:
            await sess.execute(
                text(
                    "INSERT INTO runs ("
                    "id, automation_id, project_id, workflow_version, "
                    "status, trigger_kind, trigger_event_id, "
                    "scheduled_for, idempotency_key, input_payload_json, "
                    "output_payload_json, error_json, "
                    "started_at, finished_at, created_at, updated_at"
                    ") VALUES ("
                    "'run-3','auto-1',NULL,1,'pending','manual',NULL,"
                    "NULL,'run-key-3','{}',NULL,NULL,NULL,NULL,:n,:n"
                    ")"
                ),
                {"n": _NOW},
            )
            await sess.commit()

        executor = WorkflowExecutor(
            run_repo=SqlRunRepository(session),
            step_run_repo=SqlStepRunRepository(session),
            workflow_loader=_OrmWorkflowLoader(db_config),
            dispatcher=_make_dispatcher(db_config),
        )
        await executor.execute("run-3", now_iso=_NOW)

        # Verify the approvals table has a pending row.
        async with db_config.session_factory() as fresh:
            row = (
                await fresh.execute(
                    text(
                        "SELECT status, action_type, run_id "
                        "FROM approvals WHERE run_id = 'run-3'"
                    )
                )
            ).first()
            assert row is not None
            assert row[0] == "pending"
            assert row[1] == "send_email"
