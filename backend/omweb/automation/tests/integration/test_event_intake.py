# backend/omweb/automation/tests/integration/test_event_intake.py

"""Integration tests for the event intake pipeline.

Covers ``ingest_inbound_message``, ``dispatch_inbound_event``, and
``InboxWorker.run_once``. Uses a real DB but a fake workflow
loader (matches the pattern of ``test_intake.py`` for schedules).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.models.event import (
    EventSubscriptionModel,
    InboxEventModel,
)
from omweb.automation.adapters.persistence.repositories.automation_repo import (
    SqlAutomationRepository,
)
from omweb.automation.adapters.persistence.repositories.event_repo import (
    SqlEventRepository,
)
from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.adapters.queue.sqlite_queue import (
    SqliteDurableQueue,
)
from omweb.automation.application.triggers.event_intake import (
    dispatch_inbound_event,
    ingest_inbound_message,
)
from omweb.automation.ports.channel import InboundMessage
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import ValidationError
from omweb.automation.shared.ids import new_id
from omweb.automation.workers.inbox_worker import InboxWorker


pytestmark = pytest.mark.asyncio


_NOW = "2025-01-01T10:00:00Z"


@pytest_asyncio.fixture
async def session(
    db_config: DatabaseConfig,
) -> AsyncIterator[AsyncSession]:
    async with db_config.session_factory() as sess:
        yield sess


# ---------------------------------------------------------------------------
# Seed helpers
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
                ":pid, :pkey, '1.0.0', 'Telegram', '{}', "
                "'bundled', 'aaaaaaaaaaaaaaaa', 'active', :now, :now"
                ")"
            ),
            {
                "pid": package_id,
                "pkey": f"key-{package_id}",
                "now": _NOW,
            },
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
    status: str = "enabled",
    workflow_version: int = 1,
) -> str:
    async with db_config.session_factory() as sess:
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
                ":aid, 'project', 'proj-1', 'seed', :st, :wfv, "
                "'p', 'm', '[]', '{}', '{}', '{}', '{}', '{}', '{}', "
                ":now, :now, 1"
                ")"
            ),
            {
                "aid": automation_id,
                "st": status,
                "wfv": workflow_version,
                "now": _NOW,
            },
        )
        await sess.commit()
    return automation_id


async def _seed_subscription(
    db_config: DatabaseConfig,
    *,
    automation_id: str,
    event_type: str | None = "telegram.message.received",
    connection_id: str | None = None,
    enabled: int = 1,
) -> str:
    async with db_config.session_factory() as sess:
        sub_id = new_id()
        await sess.execute(
            text(
                "INSERT INTO event_subscriptions ("
                "id, automation_id, project_id, event_type, "
                "connection_id, enabled, created_at, updated_at"
                ") VALUES ("
                ":sid, :aid, 'proj-1', :et, :cid, :en, :now, :now"
                ")"
            ),
            {
                "sid": sub_id,
                "aid": automation_id,
                "et": event_type,
                "cid": connection_id,
                "en": enabled,
                "now": _NOW,
            },
        )
        await sess.commit()
    return sub_id


def _inbound_msg(
    *,
    external_id: str = "ext-1",
    channel: str = "telegram",
    content: str = "Hello",
) -> InboundMessage:
    return InboundMessage(
        external_message_id=external_id,
        connection_id="conn-1",
        channel_kind=channel,  # type: ignore[arg-type]
        sender_external_id="user-1",
        sender_display_name="Alice",
        content=content,
        received_at=_NOW,
    )


# ===========================================================================
# Ingest
# ===========================================================================


class TestIngest:
    async def test_first_message_creates_row(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_connection(db_config)
        port = SqlEventRepository(session)
        result = await ingest_inbound_message(
            project_id="proj-1",
            connection_id="conn-1",
            inbound=_inbound_msg(external_id="ext-1"),
            event_port=port,
            now_iso=_NOW,
        )
        await session.commit()

        assert result.was_created is True
        assert result.event.status == "pending"
        assert result.event.event_type == "telegram.message.received"
        assert result.event.payload["content"] == "Hello"

    async def test_duplicate_message_returns_existing(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_connection(db_config)
        port = SqlEventRepository(session)

        r1 = await ingest_inbound_message(
            project_id="proj-1",
            connection_id="conn-1",
            inbound=_inbound_msg(external_id="ext-1"),
            event_port=port,
            now_iso=_NOW,
        )
        await session.commit()

        r2 = await ingest_inbound_message(
            project_id="proj-1",
            connection_id="conn-1",
            inbound=_inbound_msg(external_id="ext-1"),
            event_port=port,
            now_iso=_NOW,
        )
        await session.commit()

        assert r1.was_created is True
        assert r2.was_created is False
        assert r2.event.id == r1.event.id

    async def test_missing_external_id_raises(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_connection(db_config)
        port = SqlEventRepository(session)
        msg = _inbound_msg()
        object.__setattr__(msg, "external_message_id", "")
        with pytest.raises(
            ValidationError, match="external_message_id"
        ):
            await ingest_inbound_message(
                project_id="proj-1",
                connection_id="conn-1",
                inbound=msg,
                event_port=port,
                now_iso=_NOW,
            )


# ===========================================================================
# Dispatch
# ===========================================================================


class TestDispatch:
    async def test_single_subscription_creates_one_run(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_connection(db_config)
        await _seed_automation(
            db_config, automation_id="auto-1"
        )
        await _seed_subscription(
            db_config, automation_id="auto-1"
        )

        port = SqlEventRepository(session)
        ingest = await ingest_inbound_message(
            project_id="proj-1",
            connection_id="conn-1",
            inbound=_inbound_msg(external_id="ext-1"),
            event_port=port,
            now_iso=_NOW,
        )
        await session.commit()

        event = await port.claim_next(
            worker_id="w-1", now_iso=_NOW
        )
        assert event is not None

        result = await dispatch_inbound_event(
            event=event,
            worker_id="w-1",
            event_port=port,
            automation_repo=SqlAutomationRepository(session),
            run_repo=SqlRunRepository(session),
            queue=SqliteDurableQueue(session),
            now_iso=_NOW,
        )
        await session.commit()

        assert len(result.run_ids) == 1
        assert len(result.skipped_automation_ids) == 0

    async def test_two_subscriptions_create_two_runs(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_connection(db_config)
        await _seed_automation(
            db_config, automation_id="auto-1"
        )
        await _seed_automation(
            db_config, automation_id="auto-2"
        )
        await _seed_subscription(
            db_config, automation_id="auto-1"
        )
        await _seed_subscription(
            db_config, automation_id="auto-2"
        )

        port = SqlEventRepository(session)
        await ingest_inbound_message(
            project_id="proj-1",
            connection_id="conn-1",
            inbound=_inbound_msg(external_id="ext-1"),
            event_port=port,
            now_iso=_NOW,
        )
        await session.commit()

        event = await port.claim_next(
            worker_id="w-1", now_iso=_NOW
        )
        assert event is not None
        result = await dispatch_inbound_event(
            event=event,
            worker_id="w-1",
            event_port=port,
            automation_repo=SqlAutomationRepository(session),
            run_repo=SqlRunRepository(session),
            queue=SqliteDurableQueue(session),
            now_iso=_NOW,
        )
        await session.commit()

        assert len(result.run_ids) == 2

    async def test_paused_automation_skipped(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_connection(db_config)
        await _seed_automation(
            db_config, automation_id="auto-1", status="paused"
        )
        await _seed_subscription(
            db_config, automation_id="auto-1"
        )

        port = SqlEventRepository(session)
        await ingest_inbound_message(
            project_id="proj-1",
            connection_id="conn-1",
            inbound=_inbound_msg(external_id="ext-1"),
            event_port=port,
            now_iso=_NOW,
        )
        await session.commit()

        event = await port.claim_next(
            worker_id="w-1", now_iso=_NOW
        )
        assert event is not None
        result = await dispatch_inbound_event(
            event=event,
            worker_id="w-1",
            event_port=port,
            automation_repo=SqlAutomationRepository(session),
            run_repo=SqlRunRepository(session),
            queue=SqliteDurableQueue(session),
            now_iso=_NOW,
        )
        await session.commit()

        assert len(result.run_ids) == 0
        assert "auto-1" in result.skipped_automation_ids

    async def test_idempotency_same_event_twice(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_connection(db_config)
        await _seed_automation(
            db_config, automation_id="auto-1"
        )
        await _seed_subscription(
            db_config, automation_id="auto-1"
        )

        port = SqlEventRepository(session)
        await ingest_inbound_message(
            project_id="proj-1",
            connection_id="conn-1",
            inbound=_inbound_msg(external_id="ext-1"),
            event_port=port,
            now_iso=_NOW,
        )
        await session.commit()

        # First dispatch.
        ev1 = await port.claim_next(
            worker_id="w-1", now_iso=_NOW
        )
        assert ev1 is not None
        r1 = await dispatch_inbound_event(
            event=ev1,
            worker_id="w-1",
            event_port=port,
            automation_repo=SqlAutomationRepository(session),
            run_repo=SqlRunRepository(session),
            queue=SqliteDurableQueue(session),
            now_iso=_NOW,
        )
        await session.commit()

        # Force-requeue the same event (simulating a crash-recovery
        # re-dispatch). The run idempotency key is
        # ``run_key(automation_id, event.id)``, so the second
        # dispatch MUST return the same run.
        async with db_config.session_factory() as sess:
            await sess.execute(
                text(
                    "UPDATE inbox_events SET status='pending', "
                    "attempt=0, available_at=:now "
                    "WHERE id=:eid"
                ),
                {"eid": ev1.id, "now": _NOW},
            )
            await sess.commit()

        ev2 = await port.claim_next(
            worker_id="w-2", now_iso=_NOW
        )
        assert ev2 is not None
        r2 = await dispatch_inbound_event(
            event=ev2,
            worker_id="w-2",
            event_port=port,
            automation_repo=SqlAutomationRepository(session),
            run_repo=SqlRunRepository(session),
            queue=SqliteDurableQueue(session),
            now_iso=_NOW,
        )
        await session.commit()

        assert r1.run_ids == r2.run_ids


# ===========================================================================
# InboxWorker
# ===========================================================================


class _StubWorkflowLoader:
    """Minimal loader; returns None so the run fails at load."""

    async def load(self, automation_id: str, workflow_version: int):
        return None


class TestInboxWorker:
    async def test_run_once_processes_event(
        self,
        db_config: DatabaseConfig,
    ) -> None:
        await _seed_connection(db_config)
        await _seed_automation(
            db_config, automation_id="auto-1"
        )
        await _seed_subscription(
            db_config, automation_id="auto-1"
        )
        async with db_config.session_factory() as sess:
            port = SqlEventRepository(sess)
            await ingest_inbound_message(
                project_id="proj-1",
                connection_id="conn-1",
                inbound=_inbound_msg(external_id="ext-1"),
                event_port=port,
                now_iso=_NOW,
            )
            await sess.commit()

        worker = InboxWorker(
            db_config=db_config, worker_id="w-inbox"
        )
        did_work = await worker.run_once(now_iso=_NOW)
        assert did_work is True

        # No more events.
        did_work2 = await worker.run_once(now_iso=_NOW)
        assert did_work2 is False

    async def test_empty_inbox_returns_false(
        self, db_config: DatabaseConfig
    ) -> None:
        worker = InboxWorker(
            db_config=db_config, worker_id="w-inbox"
        )
        did_work = await worker.run_once(now_iso=_NOW)
        assert did_work is False
