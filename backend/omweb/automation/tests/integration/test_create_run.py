# backend/omweb/automation/tests/integration/test_create_run.py

"""Integration tests for the create_run use case.

Verifies the two-level idempotency contract (fast-path check +
UNIQUE constraint recovery) against a real SQLite database with
migrations applied.

Coverage:
  * Basic create + enqueue.
  * Fast-path: same idempotency_key -> same run, no duplicate queue item.
  * Different keys -> different runs.
  * Validation errors propagate.
  * Custom priority and max_attempts flow through to the queue.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.adapters.queue.sqlite_queue import (
    SqliteDurableQueue,
)
from omweb.automation.application.runs.create import create_run
from omweb.automation.domain.automation.status import RunStatus
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import ValidationError


pytestmark = pytest.mark.asyncio


_NOW = "2025-01-01T10:00:00Z"


@pytest_asyncio.fixture
async def session(db_config: DatabaseConfig) -> AsyncIterator[AsyncSession]:
    async with db_config.session_factory() as sess:
        yield sess


async def _seed_automation(db_config: DatabaseConfig) -> None:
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


class TestBasicCreate:
    async def test_creates_pending_run_and_enqueues(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation(db_config)

        run_repo = SqlRunRepository(session)
        queue = SqliteDurableQueue(session)

        run = await create_run(
            automation_id="auto-1",
            workflow_version=1,
            trigger_kind="manual",
            idempotency_key="key-1",
            now_iso=_NOW,
            run_repo=run_repo,
            queue=queue,
        )

        assert run.status is RunStatus.PENDING
        assert run.automation_id == "auto-1"
        assert run.idempotency_key == "key-1"

        # The queue must have one pending item for this run.
        # lease_one consumes it and proves it exists.
        leased = await queue.lease_one("w-test", now_iso=_NOW)
        assert leased is not None
        assert leased.run_id == run.id

    async def test_custom_priority_and_max_attempts(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation(db_config)
        run_repo = SqlRunRepository(session)
        queue = SqliteDurableQueue(session)

        run = await create_run(
            automation_id="auto-1",
            workflow_version=1,
            trigger_kind="manual",
            idempotency_key="key-2",
            now_iso=_NOW,
            priority=42,
            max_attempts=7,
            run_repo=run_repo,
            queue=queue,
        )

        # We need to peek at the queue item directly.
        from omweb.automation.adapters.persistence.models.queue import (
            RunQueueModel,
        )
        from sqlalchemy import select

        stmt = select(RunQueueModel).where(
            RunQueueModel.run_id == run.id
        )
        row = (await session.execute(stmt)).scalar_one()
        assert row.priority == 42
        assert row.max_attempts == 7


class TestIdempotency:
    async def test_same_key_returns_same_run(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation(db_config)
        run_repo = SqlRunRepository(session)
        queue = SqliteDurableQueue(session)

        kwargs = dict(
            automation_id="auto-1",
            workflow_version=1,
            trigger_kind="manual",
            idempotency_key="same-key",
            now_iso=_NOW,
            run_repo=run_repo,
            queue=queue,
        )

        run_a = await create_run(**kwargs)
        run_b = await create_run(**kwargs)

        assert run_a.id == run_b.id

    async def test_same_key_does_not_duplicate_queue_item(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation(db_config)
        run_repo = SqlRunRepository(session)
        queue = SqliteDurableQueue(session)

        kwargs = dict(
            automation_id="auto-1",
            workflow_version=1,
            trigger_kind="manual",
            idempotency_key="same-key",
            now_iso=_NOW,
            run_repo=run_repo,
            queue=queue,
        )
        run_a = await create_run(**kwargs)
        await create_run(**kwargs)

        # Only ONE queue item exists for the run.
        from omweb.automation.adapters.persistence.models.queue import (
            RunQueueModel,
        )
        from sqlalchemy import func, select

        stmt = select(func.count()).select_from(RunQueueModel).where(
            RunQueueModel.run_id == run_a.id
        )
        count = (await session.execute(stmt)).scalar_one()
        assert count == 1

    async def test_different_keys_create_different_runs(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation(db_config)
        run_repo = SqlRunRepository(session)
        queue = SqliteDurableQueue(session)

        run_a = await create_run(
            automation_id="auto-1",
            workflow_version=1,
            trigger_kind="manual",
            idempotency_key="key-A",
            now_iso=_NOW,
            run_repo=run_repo,
            queue=queue,
        )
        run_b = await create_run(
            automation_id="auto-1",
            workflow_version=1,
            trigger_kind="manual",
            idempotency_key="key-B",
            now_iso=_NOW,
            run_repo=run_repo,
            queue=queue,
        )
        assert run_a.id != run_b.id


class TestValidation:
    async def test_scheduled_for_requires_schedule_trigger(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation(db_config)
        run_repo = SqlRunRepository(session)
        queue = SqliteDurableQueue(session)

        with pytest.raises(ValidationError, match="scheduled_for"):
            await create_run(
                automation_id="auto-1",
                workflow_version=1,
                trigger_kind="manual",
                idempotency_key="bad-key",
                scheduled_for=_NOW,
                now_iso=_NOW,
                run_repo=run_repo,
                queue=queue,
            )
