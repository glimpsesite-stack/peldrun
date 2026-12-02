# backend/omweb/automation/ports/queue.py

"""Protocol for the durable work queue.

The queue is the bridge between "a run exists in pending state" and
"a worker is currently executing it." It does NOT execute the run --
that is the worker's job. The queue's responsibilities are:

  1. Accept enqueued runs (``enqueue``).
  2. Hand one run at a time to a requesting worker (``lease_one``).
  3. Accept heartbeats from live workers (``heartbeat``).
  4. Accept completion or failure from finished workers
     (``complete`` / ``fail``).
  5. Reclaim abandoned leases (``recover_expired_leases``).

Design notes
------------

1. **Status-based concurrency everywhere.**

   ``lease_one``, ``heartbeat``, ``complete`` and ``fail`` all
   operate via conditional UPDATE (``WHERE id = ? AND state = ?``
   and, for heartbeats, ``AND lease_owner = ?``). Zero rows touched
   means a stale caller -- the queue raises ``ConcurrencyError``.

2. **Idempotent enqueue.**

   ``enqueue`` is NOT idempotent at the queue level: calling it twice
   for the same ``run_id`` raises ``ConcurrencyError``. Idempotency
   is a caller concern: the ``create_run`` use case checks
   ``RunRepository.find_by_idempotency_key`` BEFORE calling enqueue,
   so a duplicate event never produces a duplicate queue item.

3. **Time is injected, never read.**

   Every method takes ``now_iso`` as a parameter. The queue never
   calls ``datetime.now()`` itself. This makes every test
   deterministic with ``FakeClock`` and avoids clock-skew surprises
   on Windows.

4. **Lease duration is a caller decision.**

   ``lease_one`` takes ``lease_duration_seconds``. The worker
   decides how long it needs based on its expected work; the queue
   just records ``lease_expires_at = now + duration`` and lets
   ``recover_expired_leases`` clean up afterwards.

5. **Dead-letter semantics.**

   ``fail`` requeues the item (state goes back to "pending") if
   ``attempt < max_attempts``. Otherwise it transitions to "dead"
   -- the terminal failure state. There is NO method to resurrect a
   dead item; an operator must enqueue a new run if they want to
   retry at the domain level.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


# ---------------------------------------------------------------------------
# Value objects
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LeasedItem:
    """Returned by ``lease_one`` when a worker successfully leases work.

    Attributes:
        queue_item_id: Row PK in ``run_queue``.
        run_id: FK to ``runs.id`` -- the run to execute.
        attempt: Queue-level attempt number (1-indexed on the first
            successful lease).
        lease_expires_at: ISO 8601 UTC -- the worker MUST heartbeat
            or complete before this timestamp.
    """

    queue_item_id: str
    run_id: str
    attempt: int
    lease_expires_at: str


@dataclass(frozen=True, slots=True)
class QueueSnapshot:
    """Read-only view of a queue item for diagnostics and tests."""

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
# Protocol
# ---------------------------------------------------------------------------


@runtime_checkable
class DurableQueue(Protocol):
    """Port for the durable execution queue."""

    # -- Enqueue ---------------------------------------------------

    async def enqueue(
        self,
        run_id: str,
        *,
        now_iso: str,
        priority: int = 0,
        max_attempts: int = 3,
        available_at: str | None = None,
    ) -> str:
        """Add a run to the queue and return the queue item id.

        Args:
            run_id: FK to ``runs.id``. MUST exist.
            now_iso: Current time (injected for testability).
            priority: Higher values are leased first. Default 0.
            max_attempts: How many times the queue may lease this
                item before declaring it dead. Default 3.
            available_at: When the item becomes leaseable. Defaults
                to ``now_iso`` (immediately).

        Returns:
            The queue item's UUIDv7.

        Raises:
            ConcurrencyError: if ``run_id`` is already enqueued.
        """
        ...

    # -- Lease / heartbeat / complete / fail -----------------------

    async def lease_one(
        self,
        worker_id: str,
        *,
        now_iso: str,
        lease_duration_seconds: int = 60,
    ) -> LeasedItem | None:
        """Atomically claim the highest-priority leaseable item.

        The selection order is:
          1. Priority DESC (higher priority first).
          2. ``enqueued_at`` ASC (FIFO among equal priority).
        Items with ``available_at > now_iso`` are skipped.

        Returns ``None`` when no item is leaseable. This is normal --
        workers poll and idle when the queue is empty.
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
        """Extend a lease.

        Must be called periodically by a running worker to prove
        liveness. Failure to heartbeat within the lease window will
        cause ``recover_expired_leases`` to requeue the item.

        Raises:
            ConcurrencyError: if the lease is no longer owned by
                ``worker_id`` (another worker has taken over after
                expiry, or the item was completed).
        """
        ...

    async def complete(
        self,
        queue_item_id: str,
        *,
        worker_id: str,
        now_iso: str,
    ) -> None:
        """Mark a leased item as done.

        The worker calls this AFTER the run reaches a terminal
        state (succeeded or failed at the domain level). "done"
        on the queue means "the worker finished handling this
        item," NOT "the run succeeded."

        Raises:
            ConcurrencyError: if the lease is no longer owned by
                ``worker_id``.
        """
        ...

    async def fail(
        self,
        queue_item_id: str,
        *,
        worker_id: str,
        error: dict,
        now_iso: str,
        retry_after_seconds: int = 0,
    ) -> bool:
        """Report a failure and either requeue or dead-letter.

        If ``attempt < max_attempts``, the item transitions back
        to "pending" with ``available_at = now + retry_after``.
        Otherwise it transitions to "dead" and ``last_error_json``
        records the reason.

        Returns:
            ``True`` if the item was requeued (still retryable);
            ``False`` if it was dead-lettered.

        Raises:
            ConcurrencyError: if the lease is no longer owned by
                ``worker_id``.
        """
        ...

    # -- Recovery --------------------------------------------------

    async def recover_expired_leases(self, *, now_iso: str) -> int:
        """Reclaim leases whose TTL passed.

        Two-step recovery:
          1. Items with ``attempt >= max_attempts`` are dead-lettered.
          2. Remaining items are returned to "pending" and become
             immediately leaseable (``available_at = now_iso``).

        Returns:
            Total count of items reclaimed (dead + requeued).
        """
        ...

    # -- Inspection ------------------------------------------------

    async def get(self, queue_item_id: str) -> QueueSnapshot | None:
        """Return a read-only snapshot, or None if absent.

        Diagnostics only -- the workflow engine never uses this to
        make decisions. All decisions go through the mutating
        methods above so the state machine stays centralized.
        """
        ...
