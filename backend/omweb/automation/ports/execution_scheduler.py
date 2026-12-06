# backend/omweb/automation/ports/execution_scheduler.py

"""ExecutionSchedulerPort — the durable-queue abstraction.

The Graph Runtime depends only on this Protocol, never on a concrete
queue implementation. ``SqliteDurableQueue`` is the first adapter;
future adapters (Postgres, Redis) plug in behind the same interface.

Design rules (ADR-009, Blueprint §12, §31):
  * Lease semantics are MANDATORY: a worker holds an exclusive lease
    on an item for a bounded visibility window. The worker MUST
    renew the lease via ``heartbeat`` for long-running execution.
  * Ownership is enforced: every state-mutating call requires the
    worker_id that currently holds the lease. A worker whose lease
    has expired CANNOT complete or fail the item — it has lost
    ownership and must abandon silently (another worker owns it now).
  * Time is injected: every method takes ``now_iso``. The adapter
    never reads the system clock. This is what makes recovery and
    replay deterministic and testable.
  * Idempotency of enqueue is enforced by the adapter: a duplicate
    ``run_id`` MUST raise rather than silently create a second item.

The Protocol matches the existing ``SqliteDurableQueue`` API
verbatim. The scheduler adapter (``adapters/queue/scheduler_adapter.py``)
is a thin wrapper that exposes it as the Port; the queue itself is
unchanged.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable


# ---------------------------------------------------------------------------
# Value objects
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LeasedItem:
    """Returned by ``lease_one`` when a run is ready to execute.

    Attributes:
        queue_item_id: The queue row's primary key. Required by every
            subsequent ``heartbeat``/``complete``/``fail`` call.
        run_id: The run this item belongs to.
        attempt: 1-indexed attempt counter. Incremented by each lease.
            The worker MUST use the ``(queue_item_id, run_id,
            attempt)`` triple to derive stable idempotency keys.
        lease_expires_at: ISO 8601 UTC timestamp after which the
            worker loses ownership. The worker MUST call ``heartbeat``
            before this deadline or risk preemption.
    """

    queue_item_id: str
    run_id: str
    attempt: int
    lease_expires_at: str


@dataclass(frozen=True, slots=True)
class QueueSnapshot:
    """Read-only view of one queue item — used by observability.

    Attributes are a superset of ``LeasedItem`` plus enough state to
    render the item in an admin console without a second query.
    """

    queue_item_id: str
    run_id: str
    state: str
    priority: int
    attempt: int
    max_attempts: int
    available_at: str
    enqueued_at: str
    lease_owner: str | None
    lease_expires_at: str | None
    last_heartbeat_at: str | None
    last_error_json: str | None
    completed_at: str | None


# ---------------------------------------------------------------------------
# Port
# ---------------------------------------------------------------------------


@runtime_checkable
class ExecutionSchedulerPort(Protocol):
    """Durable queue interface consumed by the run worker."""

    async def enqueue(
        self,
        run_id: str,
        *,
        now_iso: str,
        priority: int = 0,
        max_attempts: int = 3,
        available_at: str | None = None,
    ) -> str:
        """Insert a new item in state ``pending``. Returns the
        ``queue_item_id``.

        Raises:
            ConcurrencyError: if ``run_id`` is already enqueued.
        """
        ...

    async def lease_one(
        self,
        worker_id: str,
        *,
        now_iso: str,
        lease_duration_seconds: int = 60,
    ) -> LeasedItem | None:
        """Atomically lease the highest-priority ready item.

        Returns None if no item is available. Sets
        ``state='leased'``, ``lease_owner=worker_id``, and extends
        the attempt counter by one.
        """
        ...

    async def heartbeat(
        self,
        queue_item_id: str,
        *,
        worker_id: str,
        now_iso: str,
        extend_by_seconds: int = 60,
    ) -> None:
        """Extend the lease on an owned item.

        Raises:
            ConcurrencyError: if the lease is no longer owned by
                ``worker_id`` (expired + reclaimed, or never owned).
                The worker MUST abandon execution on this signal.
        """
        ...

    async def complete(
        self,
        queue_item_id: str,
        *,
        worker_id: str,
        now_iso: str,
    ) -> None:
        """Mark an item as ``done``. Terminal state.

        Raises:
            ConcurrencyError: if the lease is no longer owned.
        """
        ...

    async def fail(
        self,
        queue_item_id: str,
        *,
        worker_id: str,
        error: dict[str, Any],
        now_iso: str,
        retry_after_seconds: int = 0,
    ) -> bool:
        """Record a failure.

        Behaviour:
          * attempt < max_attempts -> ``state='pending'`` with
            ``available_at = now + retry_after_seconds``. Returns
            True (item was requeued).
          * attempt >= max_attempts -> ``state='dead'``. Returns
            False (item was dead-lettered).

        Raises:
            ConcurrencyError: if the lease is no longer owned.
        """
        ...

    async def recover_expired_leases(
        self,
        *,
        now_iso: str,
    ) -> int:
        """Reap expired leases.

        Dead-letters items at ``max_attempts``; requeues the rest.
        Returns the total number of items transitioned.
        """
        ...

    async def get(
        self,
        queue_item_id: str,
    ) -> QueueSnapshot | None:
        """Return the current state of one item, or None."""
        ...


__all__ = [
    "ExecutionSchedulerPort",
    "LeasedItem",
    "QueueSnapshot",
]
