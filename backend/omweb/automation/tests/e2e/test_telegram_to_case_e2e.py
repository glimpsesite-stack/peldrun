# backend/omweb/automation/tests/e2e/test_telegram_to_case_e2e.py

"""End-to-end test: Telegram message -> Case.

Pipeline exercised (per HANDOFF §11.5):

    InboundMessage  ->  ingest_inbound_message
                    ->  inbox_events row
    InboxWorker     ->  dispatch_inbound_event
                    ->  create_run -> run_queue
    RunWorker       ->  WorkflowExecutor -> END step
                    ->  run SUCCEEDED
    process_inbound_message (manually invoked, simulating the
                             future SUPPORT_PROCESS step):
                    ->  Contact + Case + CaseMessage created

Note on scope: Phase 11.5 stops at "run created". The bridge from
the workflow's END step back to ``process_inbound_message`` needs a
new step type (``SUPPORT_PROCESS``) which is Phase 12 work. This
test exercises both halves of the bridge independently and proves
they compose -- a full bridge test lands once the step type is
wired.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.mappers.workflow_mapper import (
    workflow_definition_to_orm,
    workflow_version_to_orm_parts,
)
from omweb.automation.adapters.persistence.models.workflow import (
    WorkflowDefinitionModel,
    WorkflowStepModel,
    WorkflowVersionModel,
)
from omweb.automation.adapters.persistence.repositories.event_repo import (
    SqlEventRepository,
)
from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.adapters.persistence.repositories.support_repo import (
    SqlSupportRepository,
)
from omweb.automation.application.support.process_message import (
    process_inbound_message,
)
from omweb.automation.application.triggers.event_intake import (
    ingest_inbound_message,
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
from omweb.automation.ports.channel import InboundMessage
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.ids import new_id
from omweb.automation.workers.inbox_worker import InboxWorker
from omweb.automation.workers.run_worker import RunWorker


pytestmark = pytest.mark.asyncio


_NOW = "2025-01-01T10:00:00Z"


# ---------------------------------------------------------------------------
# ORM-backed workflow loader (same pattern as test_end_to_end.py)
# ---------------------------------------------------------------------------


class _OrmWorkflowLoader:
    def __init__(self, db_config: DatabaseConfig) -> None:
        self._config = db_config

    async def load(self, automation_id: str, workflow_version: int):
        from omweb.automation.adapters.persistence.mappers.workflow_mapper import (
            workflow_version_to_domain,
        )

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
# Seed helpers
# ---------------------------------------------------------------------------


async def _seed_all(db_config: DatabaseConfig) -> dict[str, str]:
    """Seed connection + automation + workflow + subscription."""
    async with db_config.session_factory() as sess:
        await sess.execute(
            text(
                "INSERT OR IGNORE INTO connector_packages ("
                "id, package_key, version, name, manifest_json, "
                "source, source_hash, status, created_at, updated_at"
                ") VALUES ("
                "'pkg-1', 'key-pkg-1', '1.0.0', 'Telegram', '{}', "
                "'bundled', 'aaaaaaaaaaaaaaaa', 'active', :now, :now"
                ")"
            ),
            {"now": _NOW},
        )
        await sess.execute(
            text(
                "INSERT OR IGNORE INTO connections ("
                "id, package_id, scope_type, project_id, name, "
                "status, health, config_json, rate_limit_json, "
                "created_at, updated_at, revision"
                ") VALUES ("
                "'conn-1', 'pkg-1', 'project', 'proj-1', 'TG', "
                "'active', 'unknown', '{}', '{}', :now, :now, 1"
                ")"
            ),
            {"now": _NOW},
        )
        await sess.execute(
            text(
                "INSERT OR REPLACE INTO automations ("
                "id, scope_type, project_id, name, status, workflow_version, "
                "model_provider_id, model_model_id, "
                "triggers_json, context_json, policies_json, "
                "budgets_json, concurrency_json, "
                "failure_policy_json, retention_policy_json, "
                "created_at, updated_at, revision"
                ") VALUES ("
                "'auto-1', 'project', 'proj-1', 'tg-support', 'enabled', 1, "
                "'p', 'm', '[]', '{}', '{}', '{}', '{}', '{}', '{}', "
                ":now, :now, 1"
                ")"
            ),
            {"now": _NOW},
        )
        await sess.commit()

        defn = new_workflow_definition(
            automation_id="auto-1",
            name="tg-wf",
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
        version_row, step_rows = workflow_version_to_orm_parts(
            version
        )
        sess.add(version_row)
        await sess.flush()
        for s in step_rows:
            sess.add(s)
        await sess.commit()

    async with db_config.session_factory() as sess:
        sub_id = new_id()
        await sess.execute(
            text(
                "INSERT INTO event_subscriptions ("
                "id, automation_id, project_id, event_type, "
                "connection_id, enabled, created_at, updated_at"
                ") VALUES ("
                ":sid, 'auto-1', 'proj-1', "
                "'telegram.message.received', NULL, 1, :now, :now"
                ")"
            ),
            {"sid": sub_id, "now": _NOW},
        )
        await sess.commit()

    return {
        "connection_id": "conn-1",
        "automation_id": "auto-1",
    }


def _inbound(external_id: str = "tg-msg-1") -> InboundMessage:
    return InboundMessage(
        external_message_id=external_id,
        connection_id="conn-1",
        channel_kind="telegram",  # type: ignore[arg-type]
        sender_external_id="tg-user-42",
        sender_display_name="Alice",
        content="I need help with my order",
        received_at=_NOW,
    )


# ===========================================================================
# E2E
# ===========================================================================


class TestTelegramToCaseE2E:
    async def test_full_pipeline_creates_case_and_run_succeeds(
        self, db_config: DatabaseConfig
    ) -> None:
        ids = await _seed_all(db_config)

        # --- Step 1: Ingest the inbound message.
        async with db_config.session_factory() as sess:
            port = SqlEventRepository(sess)
            ingest = await ingest_inbound_message(
                project_id="proj-1",
                connection_id=ids["connection_id"],
                inbound=_inbound("tg-msg-1"),
                event_port=port,
                now_iso=_NOW,
            )
            await sess.commit()
            assert ingest.was_created is True
            event_id = ingest.event.id

        # --- Step 2: InboxWorker turns the event into a Run.
        inbox = InboxWorker(
            db_config=db_config, worker_id="w-inbox"
        )
        did = await inbox.run_once(now_iso=_NOW)
        assert did is True

        # --- Step 3: RunWorker executes the run.
        run_worker = RunWorker(
            db_config=db_config,
            worker_id="w-run",
            workflow_loader=_OrmWorkflowLoader(db_config),
        )
        did_run = await run_worker.run_once(now_iso=_NOW)
        assert did_run is True

        # --- Step 4: Process the message into a Case (the future
        #             SUPPORT_PROCESS step). Simulated here so
        #             the test exercises the support pipeline.
        async with db_config.session_factory() as sess:
            process_result = await process_inbound_message(
                session=sess,
                project_id="proj-1",
                connection_id=ids["connection_id"],
                inbound=_inbound("tg-msg-1"),
                now_iso=_NOW,
            )
            await sess.commit()

        assert process_result.is_new_contact is True
        assert process_result.is_new_case is True
        assert (
            process_result.message.content_text
            == "I need help with my order"
        )

        # --- Final assertions: everything landed correctly.
        async with db_config.session_factory() as sess:
            # Run succeeded.
            run_repo = SqlRunRepository(sess)
            runs = (
                await sess.execute(
                    text(
                        "SELECT id, status FROM runs "
                        "WHERE automation_id='auto-1'"
                    )
                )
            ).all()
            assert len(runs) == 1
            run = await run_repo.get(runs[0][0])
            assert run is not None
            assert run.status is RunStatus.SUCCEEDED

            # Event marked done.
            ev = await SqlEventRepository(sess).get_event(
                event_id
            )
            assert ev is not None
            assert ev.status == "done"

            # Case created.
            repo = SqlSupportRepository(sess)
            cases = (
                await sess.execute(
                    text(
                        "SELECT id FROM cases "
                        "WHERE project_id='proj-1'"
                    )
                )
            ).all()
            assert len(cases) == 1
            case = await repo.get_case(cases[0][0])
            assert case is not None
            assert case.contact_id == process_result.contact.id

            # Exactly one case_message stored.
            messages = await repo.list_messages_for_case(
                case.id
            )
            assert len(messages) == 1

    async def test_duplicate_telegram_delivery_creates_one_case(
        self, db_config: DatabaseConfig
    ) -> None:
        ids = await _seed_all(db_config)

        # Ingest the same message twice (Telegram redelivery).
        async with db_config.session_factory() as sess:
            port = SqlEventRepository(sess)
            r1 = await ingest_inbound_message(
                project_id="proj-1",
                connection_id=ids["connection_id"],
                inbound=_inbound("tg-msg-1"),
                event_port=port,
                now_iso=_NOW,
            )
            await sess.commit()

            r2 = await ingest_inbound_message(
                project_id="proj-1",
                connection_id=ids["connection_id"],
                inbound=_inbound("tg-msg-1"),
                event_port=port,
                now_iso=_NOW,
            )
            await sess.commit()

        assert r1.was_created is True
        assert r2.was_created is False
        assert r1.event.id == r2.event.id

        # InboxWorker processes once -- the duplicate row is the
        # SAME inbox event.
        inbox = InboxWorker(
            db_config=db_config, worker_id="w-inbox"
        )
        assert await inbox.run_once(now_iso=_NOW) is True
        assert await inbox.run_once(now_iso=_NOW) is False

        # Two dispatches of process_inbound_message for the SAME
        # external_message_id will still resolve to the same case
        # (case-matching rules in Phase 11.3 keep a single open
        # case per contact).
        async with db_config.session_factory() as sess:
            r_a = await process_inbound_message(
                session=sess,
                project_id="proj-1",
                connection_id=ids["connection_id"],
                inbound=_inbound("tg-msg-1"),
                now_iso=_NOW,
            )
            await sess.commit()
        async with db_config.session_factory() as sess:
            r_b = await process_inbound_message(
                session=sess,
                project_id="proj-1",
                connection_id=ids["connection_id"],
                inbound=_inbound("tg-msg-1"),
                now_iso=_NOW,
            )
            await sess.commit()

        assert r_a.case.id == r_b.case.id
        assert r_a.contact.id == r_b.contact.id
