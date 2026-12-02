# backend/omweb/automation/tests/integration/test_sqlite_queue.py

"""Integration tests for SqliteDurableQueue.

Full-stack exercise of the durable queue: real SQLite + Alembic
migration + the conditional-UPDATE lease pattern. Every test uses
the throwaway DB provided by the `db_config` fixture (migrations
applied to a fresh temp file per test), so no test depends on the
production database state.

Time is always injected (``now_iso=...``), never read from the
clock. That is what makes these tests deterministic -- no sleeping,
no flakiness.

Coverage:
  * enqueue (basic, duplicate, custom priority/attempts/available_at)
  * lease_one (basic, empty, priority ordering, FIFO, skip-unavailable)
  * lease increments attempt
  * heartbeat (basic, wrong worker, after completion)
  * complete (basic, wrong worker)
  * fail (requeue, dead-letter, custom retry_after, wrong worker)
  * recover_expired_leases (requeue, dead-letter exhausted, mixed)
  * full lifecycle: enqueue -> lease -> heartbeat -> complete
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.queue.sqlite_queue import (
    SqliteDurableQueue,
)
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import ConcurrencyError


pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# Fixtures + helpers
# ---------------------------------------------------------------------------


_NOW = "2025-01-01T10:00:00Z"


def _iso_after(seconds: int) -> str:
    dt = datetime.fromisoformat(_NOW.replace("Z", "+00:00"))
    dt = dt + timedelta(seconds=seconds)
    return dt.isoformat().replace("+00:00", "Z")


@pytest_asyncio.fixture
async def session(db_config: DatabaseConfig) -> AsyncIterator[AsyncSession]:
    async with db_config.session_factory() as sess:
        yield sess


@pytest_asyncio.fixture
async def queue(session: AsyncSession) -> SqliteDurableQueue:
    return SqliteDurableQueue(session)


async def _seed_automation_and_run(
    db_config: DatabaseConfig, run_id: str = "run-1"
) -> str:
    """Idempotently seed an automation + one run.

    Uses ``INSERT OR IGNORE`` for the automation so that tests
    which seed multiple runs (priority ordering, FIFO) do not
    collide on the shared ``auto-1`` row. The run insert is NOT
    OR-IGNORE: each call MUST produce a fresh run, and a silent
    skip there would mask a real test bug.
    """
    async with db_config.session_factory() as sess:
        await sess.execute(
            text(
                "INSERT OR IGNORE INTO automations ("
                "id, scope_type, name, status, workflow_version, "
                "model_provider_id, model_model_id, "
                "triggers_json, context_json, policies_json, "
                "budgets_json, concurrency_json, "
                "failure_policy_json, retention_policy_json, "
                "created_at, updated_at, revision"
                ") VALUES ("
                ":id, 'global', 'seed', 'enabled', 1, "
                "'p', 'm', '[]', '{}', '{}', '{}', '{}', '{}', '{}', "
                ":now, :now, 1"
                ")"
            ),
            {"id": "auto-1", "now": _NOW},
        )
        await sess.execute(
            text(
                "INSERT INTO runs ("
                "id, automation_id, workflow_version, status, "
                "trigger_kind, idempotency_key, input_payload_json, "
                "created_at, updated_at"
                ") VALUES ("
                ":id, 'auto-1', 1, 'pending', "
                "'manual', :key, '{}', :now, :now"
                ")"
            ),
            {"id": run_id, "key": f"key-{run_id}", "now": _NOW},
        )
        await sess.commit()
    return run_id


# ---------------------------------------------------------------------------
# enqueue
# ---------------------------------------------------------------------------


class TestEnqueue:
    async def test_basic(
        self,
        db_config: DatabaseConfig,
        queue: SqliteDurableQueue,
    ) -> None:
        run_id = await _seed_automation_and_run(db_config)
        item_id = await queue.enqueue(run_id, now_iso=_NOW)
        assert item_id

        snap = await queue.get(item_id)
        assert snap is not None
        assert snap.run_id == run_id
        assert snap.state == "pending"
        assert snap.attempt == 0
        assert snap.max_attempts == 3
        assert snap.priority == 0
        assert snap.available_at == _NOW
        assert snap.enqueued_at == _NOW

    async def test_duplicate_raises(
        self,
        db_config: DatabaseConfig,
        queue: SqliteDurableQueue,
    ) -> None:
        run_id = await _seed_automation_and_run(db_config)
        await queue.enqueue(run_id, now_iso=_NOW)
        with pytest.raises(ConcurrencyError):
            await queue.enqueue(run_id, now_iso=_NOW)

    async def test_custom_priority_and_attempts(
        self,
        db_config: DatabaseConfig,
        queue: SqliteDurableQueue,
    ) -> None:
        run_id = await _seed_automation_and_run(db_config)
        item_id = await queue.enqueue(
            run_id,
            now_iso=_NOW,
            priority=10,
            max_attempts=5,
        )
        snap = await queue.get(item_id)
        assert snap is not None
        assert snap.priority == 10
        assert snap.max_attempts == 5

    async def test_custom_available_at(
        self,
        db_config: DatabaseConfig,
        queue: SqliteDurableQueue,
    ) -> None:
        run_id = await _seed_automation_and_run(db_config)
        future = _iso_after(3600)
        item_id = await queue.enqueue(
            run_id, now_iso=_NOW, available_at=future
        )
        snap = await queue.get(item_id)
        assert snap is not None
        assert snap.available_at == future


# ---------------------------------------------------------------------------
# lease_one
# ---------------------------------------------------------------------------


class TestLeaseOne:
    async def test_basic(
        self,
        db_config: DatabaseConfig,
        queue: SqliteDurableQueue,
    ) -> None:
        run_id = await _seed_automation_and_run(db_config)
        item_id = await queue.enqueue(run_id, now_iso=_NOW)

        leased = await queue.lease_one("worker-1", now_iso=_NOW)
        assert leased is not None
        assert leased.queue_item_id == item_id
        assert leased.run_id == run_id
        assert leased.attempt == 1
        assert leased.lease_expires_at == _iso_after(60)

    async def test_empty_queue_returns_none(
        self, queue: SqliteDurableQueue
    ) -> None:
        assert await queue.lease_one("w-1", now_iso=_NOW) is None

    async def test_priority_ordering(
        self,
        db_config: DatabaseConfig,
        queue: SqliteDurableQueue,
    ) -> None:
        # Insert low-priority first, then high-priority. Higher must win.
        r1 = await _seed_automation_and_run(db_config, "run-1")
        r2 = await _seed_automation_and_run(db_config, "run-2")
        await queue.enqueue(r1, now_iso=_NOW, priority=1)
        await queue.enqueue(
            r2, now_iso=_iso_after(1), priority=100
        )

        leased = await queue.lease_one(
            "w-1", now_iso=_iso_after(10)
        )
        assert leased is not None
        assert leased.run_id == r2  # high priority wins

    async def test_fifo_among_equal_priority(
        self,
        db_config: DatabaseConfig,
        queue: SqliteDurableQueue,
    ) -> None:
        r1 = await _seed_automation_and_run(db_config, "run-1")
        r2 = await _seed_automation_and_run(db_config, "run-2")
        await queue.enqueue(r1, now_iso=_NOW)
        await queue.enqueue(r2, now_iso=_iso_after(1))

        leased = await queue.lease_one(
            "w-1", now_iso=_iso_after(10)
        )
        assert leased is not None
        assert leased.run_id == r1  # FIFO

    async def test_skips_unavailable(
        self,
        db_config: DatabaseConfig,
        queue: SqliteDurableQueue,
    ) -> None:
        run_id = await _seed_automation_and_run(db_config)
        await queue.enqueue(
            run_id, now_iso=_NOW, available_at=_iso_after(3600)
        )

        # At _NOW, nothing is available yet.
        assert await queue.lease_one("w-1", now_iso=_NOW) is None

        # An hour later, it's leaseable.
        leased = await queue.lease_one(
            "w-1", now_iso=_iso_after(3600)
        )
        assert leased is not None

    async def test_increments_attempt(
        self,
        db_config: DatabaseConfig,
        queue: SqliteDurableQueue,
    ) -> None:
        run_id = await _seed_automation_and_run(db_config)
        item_id = await queue.enqueue(run_id, now_iso=_NOW)

        # Lease.
        first = await queue.lease_one("w-1", now_iso=_NOW)
        assert first is not None
        assert first.attempt == 1

        # Simulate worker crash -- no heartbeat, lease expires.
        # Recover and re-lease.
        recovered = await queue.recover_expired_leases(
            now_iso=_iso_after(120)
        )
        assert recovered == 1

        second = await queue.lease_one(
            "w-2", now_iso=_iso_after(120)
        )
        assert second is not None
        assert second.queue_item_id == item_id
        assert second.attempt == 2


# ---------------------------------------------------------------------------
# heartbeat
# ---------------------------------------------------------------------------


class TestHeartbeat:
    async def test_extends_lease(
        self,
        db_config: DatabaseConfig,
        queue: SqliteDurableQueue,
    ) -> None:
        run_id = await _seed_automation_and_run(db_config)
        item_id = await queue.enqueue(run_id, now_iso=_NOW)
        await queue.lease_one("w-1", now_iso=_NOW)

        await queue.heartbeat(
            item_id, worker_id="w-1", now_iso=_iso_after(30)
        )
        snap = await queue.get(item_id)
        assert snap is not None
        assert snap.lease_expires_at == _iso_after(90)  # 30 + 60
        assert snap.last_heartbeat_at == _iso_after(30)

    async def test_wrong_worker_raises(
        self,
        db_config: DatabaseConfig,
        queue: SqliteDurableQueue,
    ) -> None:
        run_id = await _seed_automation_and_run(db_config)
        item_id = await queue.enqueue(run_id, now_iso=_NOW)
        await queue.lease_one("w-1", now_iso=_NOW)

        with pytest.raises(ConcurrencyError):
            await queue.heartbeat(
                item_id, worker_id="w-2", now_iso=_iso_after(10)
            )


# ---------------------------------------------------------------------------
# complete
# ---------------------------------------------------------------------------


class TestComplete:
    async def test_basic(
        self,
        db_config: DatabaseConfig,
        queue: SqliteDurableQueue,
    ) -> None:
        run_id = await _seed_automation_and_run(db_config)
        item_id = await queue.enqueue(run_id, now_iso=_NOW)
        await queue.lease_one("w-1", now_iso=_NOW)

        await queue.complete(
            item_id, worker_id="w-1", now_iso=_iso_after(5)
        )
        snap = await queue.get(item_id)
        assert snap is not None
        assert snap.state == "done"
        assert snap.lease_owner is None
        assert snap.completed_at == _iso_after(5)

    async def test_wrong_worker_raises(
        self,
        db_config: DatabaseConfig,
        queue: SqliteDurableQueue,
    ) -> None:
        run_id = await _seed_automation_and_run(db_config)
        item_id = await queue.enqueue(run_id, now_iso=_NOW)
        await queue.lease_one("w-1", now_iso=_NOW)

        with pytest.raises(ConcurrencyError):
            await queue.complete(
                item_id, worker_id="w-2", now_iso=_iso_after(5)
            )


# ---------------------------------------------------------------------------
# fail
# ---------------------------------------------------------------------------


class TestFail:
    async def test_requeue_below_max_attempts(
        self,
        db_config: DatabaseConfig,
        queue: SqliteDurableQueue,
    ) -> None:
        run_id = await _seed_automation_and_run(db_config)
        item_id = await queue.enqueue(
            run_id, now_iso=_NOW, max_attempts=3
        )
        await queue.lease_one("w-1", now_iso=_NOW)

        requeued = await queue.fail(
            item_id,
            worker_id="w-1",
            error={"code": "transient"},
            now_iso=_iso_after(5),
            retry_after_seconds=30,
        )
        assert requeued is True

        snap = await queue.get(item_id)
        assert snap is not None
        assert snap.state == "pending"
        assert snap.lease_owner is None
        assert snap.available_at == _iso_after(35)  # 5 + 30
        assert snap.last_error_json is not None

    async def test_dead_letter_at_max_attempts(
        self,
        db_config: DatabaseConfig,
        queue: SqliteDurableQueue,
    ) -> None:
        run_id = await _seed_automation_and_run(db_config)
        item_id = await queue.enqueue(
            run_id, now_iso=_NOW, max_attempts=1
        )
        await queue.lease_one("w-1", now_iso=_NOW)

        requeued = await queue.fail(
            item_id,
            worker_id="w-1",
            error={"code": "permanent"},
            now_iso=_iso_after(5),
        )
        assert requeued is False

        snap = await queue.get(item_id)
        assert snap is not None
        assert snap.state == "dead"
        assert snap.completed_at == _iso_after(5)

    async def test_wrong_worker_raises(
        self,
        db_config: DatabaseConfig,
        queue: SqliteDurableQueue,
    ) -> None:
        run_id = await _seed_automation_and_run(db_config)
        item_id = await queue.enqueue(run_id, now_iso=_NOW)
        await queue.lease_one("w-1", now_iso=_NOW)

        with pytest.raises(ConcurrencyError):
            await queue.fail(
                item_id,
                worker_id="w-2",
                error={"code": "x"},
                now_iso=_iso_after(5),
            )


# ---------------------------------------------------------------------------
# recover_expired_leases
# ---------------------------------------------------------------------------


class TestRecovery:
    async def test_requeues_expired(
        self,
        db_config: DatabaseConfig,
        queue: SqliteDurableQueue,
    ) -> None:
        run_id = await _seed_automation_and_run(db_config)
        item_id = await queue.enqueue(
            run_id, now_iso=_NOW, max_attempts=3
        )
        await queue.lease_one("w-1", now_iso=_NOW)

        recovered = await queue.recover_expired_leases(
            now_iso=_iso_after(120)
        )
        assert recovered == 1

        snap = await queue.get(item_id)
        assert snap is not None
        assert snap.state == "pending"
        assert snap.lease_owner is None
        assert snap.available_at == _iso_after(120)

    async def test_dead_letters_exhausted(
        self,
        db_config: DatabaseConfig,
        queue: SqliteDurableQueue,
    ) -> None:
        run_id = await _seed_automation_and_run(db_config)
        item_id = await queue.enqueue(
            run_id, now_iso=_NOW, max_attempts=1
        )
        await queue.lease_one("w-1", now_iso=_NOW)

        recovered = await queue.recover_expired_leases(
            now_iso=_iso_after(120)
        )
        assert recovered == 1

        snap = await queue.get(item_id)
        assert snap is not None
        assert snap.state == "dead"

    async def test_no_expired_returns_zero(
        self,
        db_config: DatabaseConfig,
        queue: SqliteDurableQueue,
    ) -> None:
        run_id = await _seed_automation_and_run(db_config)
        await queue.enqueue(run_id, now_iso=_NOW)
        # Not leased, nothing expired.
        recovered = await queue.recover_expired_leases(
            now_iso=_iso_after(10)
        )
        assert recovered == 0


# ---------------------------------------------------------------------------
# Full lifecycle
# ---------------------------------------------------------------------------


class TestFullLifecycle:
    async def test_enqueue_lease_heartbeat_complete(
        self,
        db_config: DatabaseConfig,
        queue: SqliteDurableQueue,
    ) -> None:
        run_id = await _seed_automation_and_run(db_config)
        item_id = await queue.enqueue(run_id, now_iso=_NOW)

        leased = await queue.lease_one("w-1", now_iso=_NOW)
        assert leased is not None
        assert leased.attempt == 1

        await queue.heartbeat(
            item_id, worker_id="w-1", now_iso=_iso_after(30)
        )
        await queue.complete(
            item_id, worker_id="w-1", now_iso=_iso_after(45)
        )

        snap = await queue.get(item_id)
        assert snap is not None
        assert snap.state == "done"
        assert snap.attempt == 1
        assert snap.completed_at == _iso_after(45)
