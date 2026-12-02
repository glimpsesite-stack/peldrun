# backend/omweb/automation/tests/e2e/test_scheduler_e2e.py

"""End-to-end test: due schedule -> worker -> run created.

Proves the full Phase 5 pipeline:

    schedules.next_fire_at <= now
      -> SchedulerWorker.run_once
      -> claim_due_schedules
      -> dispatch_due_schedules
      -> create_run (inserts Run + queue item)
      -> complete_fire (advances next_fire_at or completes)
      -> session commit

Uses the real DB, real scheduler adapter, real intake use case.
No RunWorker is involved -- the goal is proving that a run got
created and is waiting in the queue, not that the run executed.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.models.schedule import (
    ScheduleModel,
)
from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.domain.automation.status import RunStatus
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.workers.scheduler_worker import (
    SchedulerWorker,
)


pytestmark = pytest.mark.asyncio

_NOW = "2025-01-01T10:00:00Z"


# ---------------------------------------------------------------------------
# Fixtures + seeding
# ---------------------------------------------------------------------------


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


async def _insert_schedule(
    db_config: DatabaseConfig,
    *,
    schedule_id: str,
    kind: str,
    next_fire_at: str,
    cron_expression: str | None = None,
    interval_seconds: int | None = None,
    one_shot_at: str | None = None,
    timezone_str: str = "UTC",
) -> None:
    async with db_config.session_factory() as sess:
        sess.add(
            ScheduleModel(
                id=schedule_id,
                automation_id="auto-1",
                kind=kind,
                cron_expression=cron_expression,
                interval_seconds=interval_seconds,
                one_shot_at=one_shot_at,
                timezone=timezone_str,
                misfire_policy="skip",
                max_catch_up=10,
                state="pending",
                next_fire_at=next_fire_at,
                metadata_json="{}",
                created_at=_NOW,
                updated_at=_NOW,
                revision=1,
            )
        )
        await sess.commit()


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestSchedulerHappyPath:
    async def test_interval_schedule_creates_run(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation(db_config)
        await _insert_schedule(
            db_config,
            schedule_id="sched-1",
            kind="interval",
            interval_seconds=3600,
            next_fire_at="2025-01-01T09:30:00Z",  # 30min ago
        )

        worker = SchedulerWorker(
            db_config=db_config, worker_id="sched-w-1"
        )
        result = await worker.run_once(now_iso=_NOW)

        assert result.claimed == 1
        assert result.fired == 1
        assert len(result.run_ids) == 1

        # Verify Run exists in PENDING.
        run_repo = SqlRunRepository(session)
        run = await run_repo.get(result.run_ids[0])
        assert run is not None
        assert run.status is RunStatus.PENDING
        assert run.trigger_kind == "schedule"
        assert run.scheduled_for == "2025-01-01T09:30:00Z"

        # Verify schedule advanced.
        async with db_config.session_factory() as fresh:
            row = (
                await fresh.execute(
                    select(ScheduleModel).where(
                        ScheduleModel.id == "sched-1"
                    )
                )
            ).scalar_one()
            assert row.state == "pending"
            assert row.next_fire_at == "2025-01-01T10:30:00Z"
            assert row.last_fire_at == _NOW

    async def test_one_shot_completes_after_fire(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation(db_config)
        await _insert_schedule(
            db_config,
            schedule_id="sched-one",
            kind="one_time",
            one_shot_at="2025-01-01T09:30:00Z",
            next_fire_at="2025-01-01T09:30:00Z",
        )

        worker = SchedulerWorker(
            db_config=db_config, worker_id="sched-w-1"
        )
        result = await worker.run_once(now_iso=_NOW)

        assert result.fired == 1
        async with db_config.session_factory() as fresh:
            row = (
                await fresh.execute(
                    select(ScheduleModel).where(
                        ScheduleModel.id == "sched-one"
                    )
                )
            ).scalar_one()
            assert row.state == "completed"
            assert row.next_fire_at is None

    async def test_cron_schedule_creates_run(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation(db_config)
        await _insert_schedule(
            db_config,
            schedule_id="sched-cron",
            kind="cron",
            cron_expression="0 9 * * *",
            timezone_str="UTC",
            next_fire_at="2025-01-01T09:00:00Z",
        )

        worker = SchedulerWorker(
            db_config=db_config, worker_id="sched-w-1"
        )
        result = await worker.run_once(now_iso=_NOW)

        assert result.fired == 1
        async with db_config.session_factory() as fresh:
            row = (
                await fresh.execute(
                    select(ScheduleModel).where(
                        ScheduleModel.id == "sched-cron"
                    )
                )
            ).scalar_one()
            # Advanced to the next 9am after `now`.
            assert row.next_fire_at == "2025-01-02T09:00:00Z"


class TestSchedulerIdempotency:
    async def test_second_pass_no_new_runs(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation(db_config)
        await _insert_schedule(
            db_config,
            schedule_id="sched-1",
            kind="interval",
            interval_seconds=3600,
            next_fire_at="2025-01-01T09:30:00Z",
        )

        worker = SchedulerWorker(
            db_config=db_config, worker_id="sched-w-1"
        )
        first = await worker.run_once(now_iso=_NOW)
        assert first.fired == 1

        # Second pass with the same `now` should see no due
        # schedules -- the first pass advanced next_fire_at past now.
        second = await worker.run_once(now_iso=_NOW)
        assert second.claimed == 0
        assert second.fired == 0


class TestSchedulerDisabledAutomation:
    async def test_paused_automation_no_run_created(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        """A paused automation's schedule is completed, not fired."""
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
                    "'auto-1', 'global', 'seed', 'paused', 1, "
                    "'p', 'm', '[]', '{}', '{}', '{}', '{}', '{}', '{}', "
                    ":now, :now, 1"
                    ")"
                ),
                {"now": _NOW},
            )
            await sess.commit()

        await _insert_schedule(
            db_config,
            schedule_id="sched-1",
            kind="interval",
            interval_seconds=3600,
            next_fire_at="2025-01-01T09:30:00Z",
        )

        worker = SchedulerWorker(
            db_config=db_config, worker_id="sched-w-1"
        )
        result = await worker.run_once(now_iso=_NOW)

        assert result.claimed == 1
        assert result.fired == 0
        assert result.skipped == 1

        async with db_config.session_factory() as fresh:
            row = (
                await fresh.execute(
                    select(ScheduleModel).where(
                        ScheduleModel.id == "sched-1"
                    )
                )
            ).scalar_one()
            assert row.state == "completed"
