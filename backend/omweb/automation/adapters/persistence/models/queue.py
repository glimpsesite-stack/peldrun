# backend/omweb/automation/adapters/persistence/models/queue.py

"""SQLAlchemy model for the durable work queue.

Table:
  * ``run_queue`` -- one row per enqueued Run, tracking lease
    ownership, heartbeat, attempt count, and terminal state.

Design notes
------------

1. **Why a separate table instead of columns on runs.**

   The plan (v2.0 §36) mandates a durable queue with lease, heartbeat,
   retry, dead-letter, and priority. Adding these columns to ``runs``
   would conflate two distinct lifecycles:

     * **Run lifecycle** -- domain concept, defined by ``RunStatus``
       (pending / running / waiting / succeeded / failed / cancelled).
       Owned by the application layer.

     * **Queue lifecycle** -- operational concept, defined by
       ``QueueState`` (pending / leased / done / dead). Owned by the
       worker supervisor.

   Keeping them in separate tables lets each evolve independently. A
   run can be failed (domain) while its queue item is done
   (operational -- "we finished processing the failure"). A run can be
   retried multiple times at the queue level without touching its
   domain status until a worker actually starts executing.

2. **One queue item per run.**

   ``UNIQUE(run_id)`` enforces that a run is enqueued exactly once.
   Re-enqueue attempts surface as ``IntegrityError`` -- callers must
   query ``find_by_run_id`` first if they are unsure whether the run
   is already in the queue. This mirrors the idempotency contract on
   ``runs.idempotency_key``: the DB is the source of truth, not
   application-side guessing.

3. **Queue ``attempt`` vs. run ``attempt``.**

   ``run_queue.attempt`` counts how many times the queue has been
   leased for this item. It increments on every ``lease()`` call. When
   it reaches ``max_attempts``, the item is dead-lettered on the next
   failure.

   This is DIFFERENT from ``run_steps.attempt``, which counts how many
   times a specific workflow step has been retried WITHIN an execution.
   A run can be leased 3 times by the queue (worker crashed 3 times)
   while each lease still executes the same step at attempt=1 -- or
   the worker can retry one step 5 times before the run completes.

4. **Priority is queue-level only.**

   ``priority`` is an integer where higher values win. The queue
   orders by ``(priority DESC, enqueued_at ASC)`` -- so a fresh
   high-priority item beats an old low-priority one, and among equal
   priorities FIFO wins. This matches the plan's "Priority" bullet
   without dragging the concept into the domain ``Run``.

5. **Lease expiry is the recovery primitive.**

   ``lease_expires_at`` is set on every ``lease()`` and extended by
   ``heartbeat()``. A background sweeper (``recover_expired_leases``)
   requeues any leased item whose lease expired. That is the entire
   crash-recovery story -- there are no in-memory registries, no
   locks, no broker state. Durable queue means the DB is the only
   source of truth.

6. **No ``RevisionMixin``, no ``SoftDeleteMixin``.**

   The queue is append-mostly: rows transition from pending -> leased
   -> done/dead and then stay put. Concurrency is enforced by the
   state-based WHERE clause (``AND state='pending'`` on lease,
   ``AND lease_owner=?`` on heartbeat). Soft delete has no meaning
   for a queue item -- either it's still being processed or it's
   finished.
"""

from __future__ import annotations

from sqlalchemy import (
    ForeignKey,
    Index,
    Integer,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column

from omweb.automation.shared.db.base import (
    Base,
    IdMixin,
    ISO_TS,
    JSON_TEXT,
    TimestampMixin,
    UUID_STR,
)


# ---------------------------------------------------------------------------
# run_queue
# ---------------------------------------------------------------------------


class RunQueueModel(Base, IdMixin, TimestampMixin):
    """Durable queue item referencing a ``runs`` row.

    The queue drives execution; the run tracks domain state. See the
    module docstring for the distinction.

    State transitions:

        pending --lease--> leased --complete--> done
                            |
                            +--fail--> pending (retry) or dead (max attempts)
                            +--lease expired--> pending (retry) or dead
    """

    __tablename__ = "run_queue"

    # -- Ownership ---------------------------------------------------
    # CASCADE: when a run is deleted (retention), its queue item
    # follows. A queue item with no run is meaningless.
    run_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("runs.id", ondelete="CASCADE"),
        nullable=False,
    )

    # -- Lifecycle ---------------------------------------------------
    # "pending" | "leased" | "done" | "dead"
    state: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending"
    )

    # -- Scheduling --------------------------------------------------
    # Higher wins. 0 is the default (FIFO among default-priority
    # items). Negative priorities allowed for background work.
    priority: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )

    # When can this item be leased? Set to now_iso on insert, or to
    # now_iso + delay_seconds on a retry. A worker's lease query
    # filters ``available_at <= now``, so this column implements
    # backoff and scheduled delays without a separate mechanism.
    available_at: Mapped[str] = mapped_column(
        ISO_TS, nullable=False
    )

    # Insertion timestamp -- used as the FIFO tiebreaker among items
    # with equal priority and available_at.
    enqueued_at: Mapped[str] = mapped_column(
        ISO_TS, nullable=False
    )

    # -- Lease -------------------------------------------------------
    lease_owner: Mapped[str | None] = mapped_column(
        String(120), nullable=True
    )
    lease_expires_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )
    last_heartbeat_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )

    # -- Attempts ----------------------------------------------------
    # Increments on every successful lease. Starts at 0.
    attempt: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3
    )

    # -- Terminal ----------------------------------------------------
    last_error_json: Mapped[str | None] = mapped_column(
        JSON_TEXT, nullable=True
    )
    completed_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )

    __table_args__ = (
        # Enforces one queue item per run (see module docstring pt 2).
        Index(
            "uq_run_queue_run_id",
            "run_id",
            unique=True,
        ),
        # The lease query's covering index. SQLite can serve the
        # filtered SELECT from this index efficiently:
        #   WHERE state='pending' AND available_at<=?
        #   ORDER BY priority DESC, enqueued_at ASC LIMIT 1
        #
        # NOTE on ordering: the index stores priority in ASCENDING
        # order. SQLite will perform an in-memory sort on the
        # filtered result set to satisfy the ORDER BY priority DESC
        # -- but the filter (state='pending' AND available_at<=?)
        # reduces that set to a handful of rows, so the sort is
        # effectively O(k log k) where k is tiny.
        #
        # WHY NOT priority DESC in the index:
        #   - SQLite cannot reflect expression-based indexes
        #     through SQLAlchemy's metadata (see alembic warning:
        #     "autogenerate skipping metadata-specified
        #     expression-based index"). This means every
        #     autogenerate would need manual migration edits,
        #     and future schema drift detection would be silently
        #     broken for this index.
        #   - The performance difference is negligible at the
        #     expected scale (<10K queue items). If the queue ever
        #     grows beyond that, a hand-written migration adding a
        #     DESC index via op.execute() is the correct fix,
        #     together with a benchmark proving the need.
        Index(
            "ix_run_queue_pickup",
            "state",
            "available_at",
            "priority",
            "enqueued_at",
        ),
        # Recovery sweep's covering index:
        #   WHERE state='leased' AND lease_expires_at < ?
        Index(
            "ix_run_queue_expiry",
            "state",
            "lease_expires_at",
        ),
    )
