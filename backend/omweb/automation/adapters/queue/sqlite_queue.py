# backend/omweb/automation/adapters/queue/sqlite_queue.py

"""SQLAlchemy/SQLite implementation of the DurableQueue port.

Design notes
------------

1. **Lease atomicity via conditional UPDATE.**

   The critical operation is ``lease_one``. It issues ONE statement:

       UPDATE run_queue
       SET state='leased', lease_owner=?, lease_expires_at=?,
           last_heartbeat_at=?, attempt=attempt+1
       WHERE id = (
           SELECT id FROM run_queue
           WHERE state='pending' AND available_at <= ?
           ORDER BY priority DESC, enqueued_at ASC
           LIMIT 1
       )
       AND state='pending'      -- CRITICAL guard

   SQLite serializes writers, so two concurrent ``lease_one`` calls
   cannot both succeed on the same row. The extra ``AND state =
   'pending'`` in the outer WHERE handles the (rare) case where the
   inner SELECT saw a pending row that another connection committed
   a lease to in the meantime -- the UPDATE affects 0 rows and this
   worker correctly gets ``None`` and tries again.

   ``RETURNING`` (SQLite 3.35+, Python 3.12 ships SQLite 3.43+)
   gives back the leased id/run_id/attempt in the same round-trip,
   eliminating the need for a follow-up SELECT.

2. **Heartbeat / complete / fail all use ``lease_owner`` in WHERE.**

   That is the ownership check. A worker whose lease expired and
   was reclaimed by another worker will get ``rowcount == 0`` and
   the method raises ``ConcurrencyError`` -- which is correct: the
   work has been taken over, and continuing would corrupt state.

3. **Recovery in two UPDATEs, one transaction.**

   ``recover_expired_leases`` first dead-letters items that have
   exhausted attempts, then requeues the rest. Both run in one
   transaction so the queue never observes a half-recovered state.

4. **Time is injected.**

   Every method takes ``now_iso``. The implementation calls
   ``_add_seconds(now_iso, n)`` to compute expiry, never
   ``datetime.now()``. This is essential for the resilience tests
   (resume-after-crash scenarios require the test to simulate
   time passing without sleeping).
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.models.queue import (
    RunQueueModel,
)
from omweb.automation.ports.queue import LeasedItem, QueueSnapshot
from omweb.automation.shared.errors import ConcurrencyError


# ---------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------


def _add_seconds(now_iso: str, seconds: int) -> str:
    """Add seconds to an ISO 8601 UTC timestamp, keeping the Z suffix."""
    dt = datetime.fromisoformat(now_iso.replace("Z", "+00:00"))
    dt = dt + timedelta(seconds=seconds)
    return dt.isoformat().replace("+00:00", "Z")


def _dump_json(value: dict) -> str:
    import json

    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )


# ---------------------------------------------------------------------------
# Implementation
# ---------------------------------------------------------------------------


class SqliteDurableQueue:
    """SQLite-backed ``DurableQueue`` implementation."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ------------------------------------------------------------------
    # Enqueue
    # ------------------------------------------------------------------

    async def enqueue(
        self,
        run_id: str,
        *,
        now_iso: str,
        priority: int = 0,
        max_attempts: int = 3,
        available_at: str | None = None,
    ) -> str:
        if not run_id:
            raise ValueError("run_id must be non-empty.")
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1.")

        row = RunQueueModel(
            run_id=run_id,
            state="pending",
            priority=priority,
            available_at=available_at or now_iso,
            enqueued_at=now_iso,
            attempt=0,
            max_attempts=max_attempts,
            created_at=now_iso,
            updated_at=now_iso,
        )
        self._session.add(row)
        try:
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise ConcurrencyError(
                f"Run {run_id} is already enqueued.",
                extra={"run_id": run_id, "reason": "duplicate_run_id"},
            ) from exc
        return row.id

    # ------------------------------------------------------------------
    # Lease
    # ------------------------------------------------------------------

    async def lease_one(
        self,
        worker_id: str,
        *,
        now_iso: str,
        lease_duration_seconds: int = 60,
    ) -> LeasedItem | None:
        if not worker_id:
            raise ValueError("worker_id must be non-empty.")
        if lease_duration_seconds < 1:
            raise ValueError("lease_duration_seconds must be >= 1.")

        lease_expires_at = _add_seconds(
            now_iso, lease_duration_seconds
        )

        inner = (
            select(RunQueueModel.id)
            .where(
                RunQueueModel.state == "pending",
                RunQueueModel.available_at <= now_iso,
            )
            .order_by(
                RunQueueModel.priority.desc(),
                RunQueueModel.enqueued_at.asc(),
            )
            .limit(1)
            .scalar_subquery()
        )

        stmt = (
            update(RunQueueModel)
            .where(RunQueueModel.id == inner)
            .where(RunQueueModel.state == "pending")
            .values(
                state="leased",
                lease_owner=worker_id,
                lease_expires_at=lease_expires_at,
                last_heartbeat_at=now_iso,
                attempt=RunQueueModel.attempt + 1,
                updated_at=now_iso,
            )
            .returning(
                RunQueueModel.id,
                RunQueueModel.run_id,
                RunQueueModel.attempt,
            )
        )

        result = await self._session.execute(stmt)
        row = result.first()
        if row is None:
            await self._session.commit()
            return None

        await self._session.commit()
        return LeasedItem(
            queue_item_id=row[0],
            run_id=row[1],
            attempt=row[2],
            lease_expires_at=lease_expires_at,
        )

    # ------------------------------------------------------------------
    # Heartbeat / complete / fail
    # ------------------------------------------------------------------

    async def heartbeat(
        self,
        queue_item_id: str,
        *,
        worker_id: str,
        now_iso: str,
        extend_by_seconds: int = 60,
    ) -> None:
        if not queue_item_id:
            raise ValueError("queue_item_id must be non-empty.")
        if not worker_id:
            raise ValueError("worker_id must be non-empty.")

        lease_expires_at = _add_seconds(
            now_iso, extend_by_seconds
        )

        stmt = (
            update(RunQueueModel)
            .where(
                RunQueueModel.id == queue_item_id,
                RunQueueModel.state == "leased",
                RunQueueModel.lease_owner == worker_id,
            )
            .values(
                lease_expires_at=lease_expires_at,
                last_heartbeat_at=now_iso,
                updated_at=now_iso,
            )
        )
        result = await self._session.execute(stmt)
        if result.rowcount == 0:
            await self._session.rollback()
            raise ConcurrencyError(
                f"Cannot heartbeat queue item {queue_item_id}: "
                f"lease no longer owned by {worker_id}.",
                extra={
                    "queue_item_id": queue_item_id,
                    "worker_id": worker_id,
                },
            )
        await self._session.commit()

    async def complete(
        self,
        queue_item_id: str,
        *,
        worker_id: str,
        now_iso: str,
    ) -> None:
        stmt = (
            update(RunQueueModel)
            .where(
                RunQueueModel.id == queue_item_id,
                RunQueueModel.state == "leased",
                RunQueueModel.lease_owner == worker_id,
            )
            .values(
                state="done",
                completed_at=now_iso,
                lease_owner=None,
                lease_expires_at=None,
                updated_at=now_iso,
            )
        )
        result = await self._session.execute(stmt)
        if result.rowcount == 0:
            await self._session.rollback()
            raise ConcurrencyError(
                f"Cannot complete queue item {queue_item_id}: "
                f"lease no longer owned by {worker_id}.",
                extra={
                    "queue_item_id": queue_item_id,
                    "worker_id": worker_id,
                },
            )
        await self._session.commit()

    async def fail(
        self,
        queue_item_id: str,
        *,
        worker_id: str,
        error: dict,
        now_iso: str,
        retry_after_seconds: int = 0,
    ) -> bool:
        # First, read the current attempt/max_attempts. We need this
        # to decide requeue vs. dead-letter BEFORE issuing the
        # UPDATE (SQLite has no IF() in UPDATE).
        snapshot_stmt = (
            select(
                RunQueueModel.attempt,
                RunQueueModel.max_attempts,
            )
            .where(
                RunQueueModel.id == queue_item_id,
                RunQueueModel.state == "leased",
                RunQueueModel.lease_owner == worker_id,
            )
        )
        snapshot = (
            await self._session.execute(snapshot_stmt)
        ).first()
        if snapshot is None:
            await self._session.rollback()
            raise ConcurrencyError(
                f"Cannot fail queue item {queue_item_id}: "
                f"lease no longer owned by {worker_id}.",
                extra={
                    "queue_item_id": queue_item_id,
                    "worker_id": worker_id,
                },
            )

        current_attempt, max_attempts = snapshot

        if current_attempt < max_attempts:
            # Requeue: back to pending with a delay.
            available_at = _add_seconds(
                now_iso, retry_after_seconds
            )
            update_stmt = (
                update(RunQueueModel)
                .where(
                    RunQueueModel.id == queue_item_id,
                    RunQueueModel.state == "leased",
                    RunQueueModel.lease_owner == worker_id,
                )
                .values(
                    state="pending",
                    lease_owner=None,
                    lease_expires_at=None,
                    last_heartbeat_at=None,
                    available_at=available_at,
                    last_error_json=_dump_json(error),
                    updated_at=now_iso,
                )
            )
            result = await self._session.execute(update_stmt)
            if result.rowcount == 0:
                await self._session.rollback()
                raise ConcurrencyError(
                    f"Cannot fail/requeue {queue_item_id}: "
                    f"concurrent modification.",
                    extra={
                        "queue_item_id": queue_item_id,
                        "worker_id": worker_id,
                    },
                )
            await self._session.commit()
            return True

        # Dead-letter.
        update_stmt = (
            update(RunQueueModel)
            .where(
                RunQueueModel.id == queue_item_id,
                RunQueueModel.state == "leased",
                RunQueueModel.lease_owner == worker_id,
            )
            .values(
                state="dead",
                lease_owner=None,
                lease_expires_at=None,
                last_error_json=_dump_json(error),
                completed_at=now_iso,
                updated_at=now_iso,
            )
        )
        result = await self._session.execute(update_stmt)
        if result.rowcount == 0:
            await self._session.rollback()
            raise ConcurrencyError(
                f"Cannot fail/dead-letter {queue_item_id}: "
                f"concurrent modification.",
                extra={
                    "queue_item_id": queue_item_id,
                    "worker_id": worker_id,
                },
            )
        await self._session.commit()
        return False

    # ------------------------------------------------------------------
    # Recovery
    # ------------------------------------------------------------------

    async def recover_expired_leases(self, *, now_iso: str) -> int:
        # Step 1: dead-letter items that have exhausted attempts.
        dead_stmt = (
            update(RunQueueModel)
            .where(
                RunQueueModel.state == "leased",
                RunQueueModel.lease_expires_at < now_iso,
                RunQueueModel.attempt >= RunQueueModel.max_attempts,
            )
            .values(
                state="dead",
                lease_owner=None,
                lease_expires_at=None,
                last_error_json=_dump_json(
                    {"code": "lease_expired_max_attempts"}
                ),
                completed_at=now_iso,
                updated_at=now_iso,
            )
        )
        dead_result = await self._session.execute(dead_stmt)

        # Step 2: requeue the rest.
        requeue_stmt = (
            update(RunQueueModel)
            .where(
                RunQueueModel.state == "leased",
                RunQueueModel.lease_expires_at < now_iso,
            )
            .values(
                state="pending",
                lease_owner=None,
                lease_expires_at=None,
                last_heartbeat_at=None,
                available_at=now_iso,
                updated_at=now_iso,
            )
        )
        requeue_result = await self._session.execute(requeue_stmt)

        await self._session.commit()
        return dead_result.rowcount + requeue_result.rowcount

    # ------------------------------------------------------------------
    # Inspection
    # ------------------------------------------------------------------

    async def get(self, queue_item_id: str) -> QueueSnapshot | None:
        if not queue_item_id:
            raise ValueError("queue_item_id must be non-empty.")

        stmt = (
            select(RunQueueModel)
            .where(RunQueueModel.id == queue_item_id)
            .execution_options(populate_existing=True)
        )
        row = (
            await self._session.execute(stmt)
        ).scalar_one_or_none()
        if row is None:
            return None
        return QueueSnapshot(
            queue_item_id=row.id,
            run_id=row.run_id,
            state=row.state,
            priority=row.priority,
            attempt=row.attempt,
            max_attempts=row.max_attempts,
            available_at=row.available_at,
            enqueued_at=row.enqueued_at,
            lease_owner=row.lease_owner,
            lease_expires_at=row.lease_expires_at,
            last_heartbeat_at=row.last_heartbeat_at,
            last_error_json=row.last_error_json,
            completed_at=row.completed_at,
        )
