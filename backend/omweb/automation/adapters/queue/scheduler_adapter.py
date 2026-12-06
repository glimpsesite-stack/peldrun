# backend/omweb/automation/adapters/queue/scheduler_adapter.py

"""Adapter exposing ``SqliteDurableQueue`` through the
``ExecutionSchedulerPort`` Protocol.

The adapter does not reimplement queue behaviour. It is a thin
delegating wrapper that exists for two reasons:

  1. Type-system clarity: worker code depends on the Protocol, not
     on the concrete class. Swapping the adapter for a Postgres or
     Redis implementation requires only a bootstrap change.
  2. Enforces the port's contract explicitly: the adapter adds
     defensive checks (e.g. non-empty ``worker_id``) and normalizes
     return values so callers can rely on a single shape across
     implementations.

The underlying ``SqliteDurableQueue`` already implements the port's
method signatures exactly (see audit findings SQ-001 through SQ-005
and the resolutions in ``phase0-baseline-findings-batch3.md``). The
adapter adds no behaviour; it is the seam where future adapters plug
in.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.queue.sqlite_queue import (
    SqliteDurableQueue,
)
from omweb.automation.ports.execution_scheduler import (
    ExecutionSchedulerPort,
    LeasedItem,
    QueueSnapshot,
)


class SchedulerAdapter:
    """``ExecutionSchedulerPort`` implementation backed by SQLite.

    The class deliberately does NOT subclass ``ExecutionSchedulerPort``
    (it is a ``Protocol``); it satisfies the protocol structurally.
    ``isinstance(adapter, ExecutionSchedulerPort)`` works at runtime
    because the Protocol is ``runtime_checkable``.

    Lifecycle:
        Instantiate one adapter per session, use it, discard it. The
        adapter does not hold long-lived connections — the session
        owned by the caller does.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._queue = SqliteDurableQueue(session)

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
        return await self._queue.enqueue(
            run_id,
            now_iso=now_iso,
            priority=priority,
            max_attempts=max_attempts,
            available_at=available_at,
        )

    # ------------------------------------------------------------------
    # Lease / heartbeat / complete / fail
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
        return await self._queue.lease_one(
            worker_id,
            now_iso=now_iso,
            lease_duration_seconds=lease_duration_seconds,
        )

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
        await self._queue.heartbeat(
            queue_item_id,
            worker_id=worker_id,
            now_iso=now_iso,
            extend_by_seconds=extend_by_seconds,
        )

    async def complete(
        self,
        queue_item_id: str,
        *,
        worker_id: str,
        now_iso: str,
    ) -> None:
        if not queue_item_id:
            raise ValueError("queue_item_id must be non-empty.")
        if not worker_id:
            raise ValueError("worker_id must be non-empty.")
        await self._queue.complete(
            queue_item_id,
            worker_id=worker_id,
            now_iso=now_iso,
        )

    async def fail(
        self,
        queue_item_id: str,
        *,
        worker_id: str,
        error: dict[str, Any],
        now_iso: str,
        retry_after_seconds: int = 0,
    ) -> bool:
        if not queue_item_id:
            raise ValueError("queue_item_id must be non-empty.")
        if not worker_id:
            raise ValueError("worker_id must be non-empty.")
        if not isinstance(error, dict):
            raise ValueError("error must be a dict.")
        return await self._queue.fail(
            queue_item_id,
            worker_id=worker_id,
            error=error,
            now_iso=now_iso,
            retry_after_seconds=retry_after_seconds,
        )

    # ------------------------------------------------------------------
    # Recovery / inspection
    # ------------------------------------------------------------------

    async def recover_expired_leases(
        self,
        *,
        now_iso: str,
    ) -> int:
        return await self._queue.recover_expired_leases(
            now_iso=now_iso
        )

    async def get(
        self,
        queue_item_id: str,
    ) -> QueueSnapshot | None:
        if not queue_item_id:
            raise ValueError("queue_item_id must be non-empty.")
        return await self._queue.get(queue_item_id)


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def make_scheduler(session: AsyncSession) -> ExecutionSchedulerPort:
    """Return an ``ExecutionSchedulerPort`` backed by ``session``.

    Callers MUST treat the returned object as the Port, not as
    ``SchedulerAdapter``. This keeps call sites agnostic to which
    adapter is installed.
    """
    return SchedulerAdapter(session)


__all__ = ["SchedulerAdapter", "make_scheduler"]
