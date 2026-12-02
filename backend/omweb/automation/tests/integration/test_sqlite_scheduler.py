# backend/omweb/automation/tests/integration/test_sqlite_scheduler.py

"""Integration tests for ``SqliteScheduler``.

Covers the full port contract: claim, complete, release, next-fire
computation for all three kinds, DST-aware cron resolution, and
preview. Uses the real DB (migrations applied via conftest) and
real ORM models, but no network, no clock reads.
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
from omweb.automation.adapters.scheduler.sqlite_scheduler import (
    SqliteScheduler,
)
from omweb.automation.shared.db.session import DatabaseConfig


pytestmark = pytest.mark.asyncio

_NOW = "2025-01-01T10:00:00Z"


# ---------------------------------------------------------------------------
# Fixtures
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
    misfire_policy: str = "skip",
    max_catch_up: int = 10,
    state: str = "pending",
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
                misfire_policy=misfire_policy,
                max_catch_up=max_catch_up,
                state=state,
                next_fire_at=next_fire_at,
                metadata_json="{}",
                created_at=_NOW,
                updated_at=_NOW,
                revision=1,
            )
        )
        await sess.commit()


# ---------------------------------------------------------------------------
# claim_due_schedules
# ---------------------------------------------------------------------------


class TestClaimDueSchedules:
    async def test_empty_db_returns_empty(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        scheduler = SqliteScheduler(session)
        result = await scheduler.claim_due_schedules(_NOW)
        assert result == []

    async def test_claims_due_schedule(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation(db_config)
        await _insert_schedule(
            db_config,
            schedule_id="sched-1",
            kind="interval",
            interval_seconds=60,
            next_fire_at="2025-01-01T09:30:00Z",  # 30 min ago
        )
        scheduler = SqliteScheduler(session)
        requests = await scheduler.claim_due_schedules(_NOW)

        assert len(requests) == 1
        req = requests[0]
        assert req.schedule_id == "sched-1"
        assert req.automation_id == "auto-1"
        assert req.scheduled_for == "2025-01-01T09:30:00Z"
        assert req.idempotency_key.startswith("sched:sched-1:")
        assert req.misfire_policy == "skip"

    async def test_does_not_claim_future_schedule(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation(db_config)
        await _insert_schedule(
            db_config,
            schedule_id="sched-future",
            kind="interval",
            interval_seconds=60,
            next_fire_at="2025-01-01T11:00:00Z",  # 1h in future
        )
        scheduler = SqliteScheduler(session)
        requests = await scheduler.claim_due_schedules(_NOW)
        assert requests == []

    async def test_does_not_reclaim_already_claimed(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation(db_config)
        await _insert_schedule(
            db_config,
            schedule_id="sched-claimed",
            kind="interval",
            interval_seconds=60,
            next_fire_at="2025-01-01T09:30:00Z",
            state="claimed",
        )
        scheduler = SqliteScheduler(session)
        requests = await scheduler.claim_due_schedules(_NOW)
        assert requests == []

    async def test_claims_ordered_by_next_fire(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation(db_config)
        for sid, fire_at in (
            ("sched-b", "2025-01-01T09:45:00Z"),
            ("sched-a", "2025-01-01T09:15:00Z"),
            ("sched-c", "2025-01-01T09:30:00Z"),
        ):
            await _insert_schedule(
                db_config,
                schedule_id=sid,
                kind="interval",
                interval_seconds=60,
                next_fire_at=fire_at,
            )
        scheduler = SqliteScheduler(session)
        requests = await scheduler.claim_due_schedules(_NOW)
        assert [r.schedule_id for r in requests] == [
            "sched-a",
            "sched-c",
            "sched-b",
        ]

    async def test_max_count_respected(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation(db_config)
        for i in range(5):
            await _insert_schedule(
                db_config,
                schedule_id=f"sched-{i}",
                kind="interval",
                interval_seconds=60,
                next_fire_at=f"2025-01-01T09:{10 + i}:00Z",
            )
        scheduler = SqliteScheduler(session)
        requests = await scheduler.claim_due_schedules(
            _NOW, max_count=3
        )
        assert len(requests) == 3

    async def test_claim_marks_state_claimed(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation(db_config)
        await _insert_schedule(
            db_config,
            schedule_id="sched-1",
            kind="interval",
            interval_seconds=60,
            next_fire_at="2025-01-01T09:30:00Z",
        )
        scheduler = SqliteScheduler(session)
        await scheduler.claim_due_schedules(_NOW)
        # ``claim_due_schedules`` deliberately does NOT commit -- the
        # claim is designed to roll back if the subsequent fire fails.
        # A fresh session can only see committed state, so the test
        # must commit the claim explicitly before re-reading.
        await session.commit()

        # Re-read in fresh session.
        async with db_config.session_factory() as fresh:
            result = await fresh.execute(
                select(ScheduleModel).where(
                    ScheduleModel.id == "sched-1"
                )
            )
            row = result.scalar_one()
            assert row.state == "claimed"
            assert row.claimed_at is not None


# ---------------------------------------------------------------------------
# complete_fire / release_claim
# ---------------------------------------------------------------------------


class TestCompleteFire:
    async def test_advances_to_pending(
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
        scheduler = SqliteScheduler(session)
        requests = await scheduler.claim_due_schedules(_NOW)
        await scheduler.complete_fire(
            requests[0],
            next_fire_at="2025-01-01T10:30:00Z",
            now_iso=_NOW,
        )
        await session.commit()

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
            assert row.claimed_at is None

    async def test_none_completes_one_shot(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation(db_config)
        await _insert_schedule(
            db_config,
            schedule_id="sched-1",
            kind="one_time",
            one_shot_at="2025-01-01T09:30:00Z",
            next_fire_at="2025-01-01T09:30:00Z",
        )
        scheduler = SqliteScheduler(session)
        requests = await scheduler.claim_due_schedules(_NOW)
        await scheduler.complete_fire(
            requests[0], next_fire_at=None, now_iso=_NOW
        )
        await session.commit()

        async with db_config.session_factory() as fresh:
            row = (
                await fresh.execute(
                    select(ScheduleModel).where(
                        ScheduleModel.id == "sched-1"
                    )
                )
            ).scalar_one()
            assert row.state == "completed"
            assert row.next_fire_at is None


class TestReleaseClaim:
    async def test_returns_to_pending(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation(db_config)
        await _insert_schedule(
            db_config,
            schedule_id="sched-1",
            kind="interval",
            interval_seconds=60,
            next_fire_at="2025-01-01T09:30:00Z",
        )
        scheduler = SqliteScheduler(session)
        requests = await scheduler.claim_due_schedules(_NOW)
        await scheduler.release_claim(requests[0], now_iso=_NOW)
        await session.commit()

        async with db_config.session_factory() as fresh:
            row = (
                await fresh.execute(
                    select(ScheduleModel).where(
                        ScheduleModel.id == "sched-1"
                    )
                )
            ).scalar_one()
            assert row.state == "pending"
            assert row.claimed_at is None
            # next_fire_at unchanged so the next pass retries it.
            assert row.next_fire_at == "2025-01-01T09:30:00Z"


# ---------------------------------------------------------------------------
# compute_next_fire
# ---------------------------------------------------------------------------


class TestComputeNextFire:
    async def test_interval_advances_by_delta(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation(db_config)
        await _insert_schedule(
            db_config,
            schedule_id="sched-int",
            kind="interval",
            interval_seconds=3600,
            next_fire_at="2025-01-01T08:00:00Z",
        )
        scheduler = SqliteScheduler(session)
        nxt = await scheduler.compute_next_fire(
            "sched-int", after_iso="2025-01-01T09:30:00Z"
        )
        assert nxt == "2025-01-01T10:30:00Z"

    async def test_one_shot_future_returns_value(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation(db_config)
        await _insert_schedule(
            db_config,
            schedule_id="sched-one",
            kind="one_time",
            one_shot_at="2025-06-01T00:00:00Z",
            next_fire_at="2025-06-01T00:00:00Z",
        )
        scheduler = SqliteScheduler(session)
        nxt = await scheduler.compute_next_fire(
            "sched-one", after_iso="2025-01-01T10:00:00Z"
        )
        assert nxt == "2025-06-01T00:00:00Z"

    async def test_one_shot_past_returns_none(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation(db_config)
        await _insert_schedule(
            db_config,
            schedule_id="sched-one",
            kind="one_time",
            one_shot_at="2024-01-01T00:00:00Z",
            next_fire_at="2024-01-01T00:00:00Z",
        )
        scheduler = SqliteScheduler(session)
        nxt = await scheduler.compute_next_fire(
            "sched-one", after_iso="2025-01-01T10:00:00Z"
        )
        assert nxt is None

    async def test_cron_utc_daily_9am(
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
        scheduler = SqliteScheduler(session)
        nxt = await scheduler.compute_next_fire(
            "sched-cron", after_iso="2025-01-01T00:00:00Z"
        )
        assert nxt == "2025-01-01T09:00:00Z"

    async def test_cron_cairo_winter_is_utc_plus_2(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        """Africa/Cairo in January is UTC+2. 09:00 local = 07:00 UTC."""
        await _seed_automation(db_config)
        await _insert_schedule(
            db_config,
            schedule_id="sched-cairo",
            kind="cron",
            cron_expression="0 9 * * *",
            timezone_str="Africa/Cairo",
            next_fire_at="2025-01-01T07:00:00Z",
        )
        scheduler = SqliteScheduler(session)
        nxt = await scheduler.compute_next_fire(
            "sched-cairo", after_iso="2025-01-01T00:00:00Z"
        )
        assert nxt == "2025-01-01T07:00:00Z"

    async def test_unknown_schedule_returns_none(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        scheduler = SqliteScheduler(session)
        nxt = await scheduler.compute_next_fire(
            "nonexistent", after_iso=_NOW
        )
        assert nxt is None


# ---------------------------------------------------------------------------
# preview_next_fires
# ---------------------------------------------------------------------------


class TestPreviewNextFires:
    async def test_returns_count_items(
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
        scheduler = SqliteScheduler(session)
        preview = await scheduler.preview_next_fires(
            "sched-cron",
            count=3,
            from_iso="2025-01-01T00:00:00Z",
        )
        assert preview == [
            "2025-01-01T09:00:00Z",
            "2025-01-02T09:00:00Z",
            "2025-01-03T09:00:00Z",
        ]

    async def test_one_shot_returns_at_most_one(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_automation(db_config)
        await _insert_schedule(
            db_config,
            schedule_id="sched-one",
            kind="one_time",
            one_shot_at="2025-06-01T00:00:00Z",
            next_fire_at="2025-06-01T00:00:00Z",
        )
        scheduler = SqliteScheduler(session)
        preview = await scheduler.preview_next_fires(
            "sched-one",
            count=5,
            from_iso="2025-01-01T00:00:00Z",
        )
        assert preview == ["2025-06-01T00:00:00Z"]
