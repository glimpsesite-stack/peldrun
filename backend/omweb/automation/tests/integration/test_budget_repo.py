# backend/omweb/automation/tests/integration/test_budget_repo.py

"""Integration tests for ``SqlBudgetRepository``.

Covers: reserve success, reject on over-limit, stale cleanup,
settle writes ledger, release idempotency, and both limit checks.

Seeding uses ``create_run`` (the sanctioned use case) instead of
raw INSERT into ``runs`` so this test stays immune to schema
drift on that table. The repositories commit internally, so no
explicit commit is required after ``create_run``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.models.accounting import (
    BudgetReservationModel,
    UsageLedgerModel,
)
from omweb.automation.adapters.persistence.repositories.budget_repo import (
    SqlBudgetRepository,
)
from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.adapters.queue.sqlite_queue import (
    SqliteDurableQueue,
)
from omweb.automation.application.runs.create import create_run
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import ValidationError


pytestmark = pytest.mark.asyncio

_NOW = "2025-01-01T10:00:00Z"
_EXPIRES = "2025-01-01T10:05:00Z"


@pytest_asyncio.fixture
async def session(db_config: DatabaseConfig) -> AsyncIterator[AsyncSession]:
    async with db_config.session_factory() as sess:
        yield sess


async def _seed_run(db_config: DatabaseConfig) -> str:
    """Seed automation + create one run. Returns the generated run id.

    Uses ``create_run`` (not raw INSERT) so the run row matches
    whatever schema the execution tables currently have.
    """
    async with db_config.session_factory() as s:
        await s.execute(
            text(
                "INSERT INTO automations ("
                "id, scope_type, name, status, workflow_version, "
                "model_provider_id, model_model_id, "
                "triggers_json, context_json, policies_json, "
                "budgets_json, concurrency_json, "
                "failure_policy_json, retention_policy_json, "
                "created_at, updated_at, revision"
                ") VALUES ("
                "'auto-b','global','seed','enabled',1,'p','m',"
                "'[]','{}','{}','{}','{}','{}','{}',:now,:now,1)"
            ),
            {"now": _NOW},
        )
        await s.commit()

    async with db_config.session_factory() as s:
        run = await create_run(
            automation_id="auto-b",
            workflow_version=1,
            trigger_kind="manual",
            idempotency_key="k-b",
            now_iso=_NOW,
            run_repo=SqlRunRepository(s),
            queue=SqliteDurableQueue(s),
        )
        return run.id


# ---------------------------------------------------------------------------
# reserve
# ---------------------------------------------------------------------------


class TestReserve:
    async def test_creates_pending_row(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        run_id = await _seed_run(db_config)
        repo = SqlBudgetRepository(session)

        r = await repo.reserve(
            run_id=run_id,
            automation_id="auto-b",
            step_id="s1",
            reserved_tokens=100,
            max_run_tokens=1000,
            now_iso=_NOW,
            expires_at_iso=_EXPIRES,
        )
        assert r is not None
        assert r.reserved_tokens == 100
        await session.commit()

        rows = (
            await session.execute(
                select(BudgetReservationModel).where(
                    BudgetReservationModel.run_id == run_id
                )
            )
        ).scalars().all()
        assert len(rows) == 1
        assert rows[0].status == "pending"

    async def test_rejected_when_pending_would_exceed_max(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        run_id = await _seed_run(db_config)
        repo = SqlBudgetRepository(session)
        # First reserve uses most of the budget.
        await repo.reserve(
            run_id=run_id,
            automation_id="auto-b",
            step_id="s1",
            reserved_tokens=900,
            max_run_tokens=1000,
            now_iso=_NOW,
            expires_at_iso=_EXPIRES,
        )
        await session.commit()

        # Second reserve would push to 1100 > 1000 -> rejected.
        r2 = await repo.reserve(
            run_id=run_id,
            automation_id="auto-b",
            step_id="s2",
            reserved_tokens=200,
            max_run_tokens=1000,
            now_iso=_NOW,
            expires_at_iso=_EXPIRES,
        )
        assert r2 is None

    async def test_stale_cleanup_releases_expired_pending(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        run_id = await _seed_run(db_config)
        repo = SqlBudgetRepository(session)
        await repo.reserve(
            run_id=run_id,
            automation_id="auto-b",
            step_id="s1",
            reserved_tokens=800,
            max_run_tokens=1000,
            now_iso=_NOW,
            expires_at_iso="2025-01-01T10:01:00Z",  # short TTL
        )
        await session.commit()

        # Second reserve at 10:05 -- the first row is expired and
        # should be cleaned up, freeing the budget.
        later = "2025-01-01T10:05:00Z"
        r2 = await repo.reserve(
            run_id=run_id,
            automation_id="auto-b",
            step_id="s2",
            reserved_tokens=800,
            max_run_tokens=1000,
            now_iso=later,
            expires_at_iso="2025-01-01T10:10:00Z",
        )
        assert r2 is not None  # stale cleanup freed the budget


# ---------------------------------------------------------------------------
# settle / release
# ---------------------------------------------------------------------------


class TestSettleRelease:
    async def test_settle_writes_ledger(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        run_id = await _seed_run(db_config)
        repo = SqlBudgetRepository(session)
        r = await repo.reserve(
            run_id=run_id,
            automation_id="auto-b",
            step_id="s1",
            reserved_tokens=100,
            max_run_tokens=None,
            now_iso=_NOW,
            expires_at_iso=_EXPIRES,
        )
        assert r is not None
        await repo.settle(
            r.reservation_id,
            run_id=run_id,
            automation_id="auto-b",
            step_id="s1",
            provider_id="openai",
            model_id="gpt-4",
            input_tokens=80,
            output_tokens=40,
            now_iso=_NOW,
        )
        await session.commit()

        ledger = (
            await session.execute(
                select(UsageLedgerModel).where(
                    UsageLedgerModel.run_id == run_id
                )
            )
        ).scalars().all()
        assert len(ledger) == 1
        assert ledger[0].total_tokens == 120

    async def test_settle_on_released_raises(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        run_id = await _seed_run(db_config)
        repo = SqlBudgetRepository(session)
        r = await repo.reserve(
            run_id=run_id,
            automation_id="auto-b",
            step_id="s1",
            reserved_tokens=100,
            max_run_tokens=None,
            now_iso=_NOW,
            expires_at_iso=_EXPIRES,
        )
        assert r is not None
        await repo.release(r.reservation_id, now_iso=_NOW)
        await session.commit()

        with pytest.raises(ValidationError, match="No pending reservation"):
            await repo.settle(
                r.reservation_id,
                run_id=run_id,
                automation_id="auto-b",
                step_id="s1",
                provider_id=None,
                model_id=None,
                input_tokens=None,
                output_tokens=None,
                now_iso=_NOW,
            )

    async def test_release_is_idempotent(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        run_id = await _seed_run(db_config)
        repo = SqlBudgetRepository(session)
        r = await repo.reserve(
            run_id=run_id,
            automation_id="auto-b",
            step_id="s1",
            reserved_tokens=100,
            max_run_tokens=None,
            now_iso=_NOW,
            expires_at_iso=_EXPIRES,
        )
        assert r is not None
        await repo.release(r.reservation_id, now_iso=_NOW)
        # Second release -- no-op, no raise.
        await repo.release(r.reservation_id, now_iso=_NOW)
        await session.commit()


# ---------------------------------------------------------------------------
# limit checks
# ---------------------------------------------------------------------------


class TestLimits:
    async def test_within_run_limit_aggregates(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        run_id = await _seed_run(db_config)
        repo = SqlBudgetRepository(session)

        # Under: no reservations yet.
        assert await repo.within_run_limit(
            run_id, max_run_tokens=500
        ) is True

        # Add 400 pending.
        await repo.reserve(
            run_id=run_id,
            automation_id="auto-b",
            step_id="s1",
            reserved_tokens=400,
            max_run_tokens=None,
            now_iso=_NOW,
            expires_at_iso=_EXPIRES,
        )
        await session.commit()

        # Still under.
        assert await repo.within_run_limit(
            run_id, max_run_tokens=500
        ) is True
        # Over.
        assert await repo.within_run_limit(
            run_id, max_run_tokens=300
        ) is False
        # Unlimited always passes.
        assert await repo.within_run_limit(
            run_id, max_run_tokens=None
        ) is True
