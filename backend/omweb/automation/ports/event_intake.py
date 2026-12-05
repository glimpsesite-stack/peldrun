# backend/omweb/automation/ports/event_intake.py

"""Port: Event Intake persistence + subscription lookup.

Two concerns in one port because they are used together by the
``dispatch_inbound_event`` use case:

  * ``InboxEvent``  -- one row per received event, deduplicated by
                       ``(connection_id, external_event_id)``.

  * ``EventSubscription`` -- declarative wiring: "when event of
                             type X arrives on connection Y, fire
                             automation Z". Wildcards expressed as
                             ``None`` in either the event_type or
                             connection_id field.

The port's method set matches the pipeline:

  ingest_inbound_message  ->  EventIntakePort.add_event
  InboxWorker.run_once    ->  EventIntakePort.claim_next
                          ->  EventIntakePort.recover_expired_leases
  dispatch_inbound_event  ->  EventIntakePort.find_subscriptions
                          ->  EventIntakePort.complete / fail

Design notes:

1. **``add_event`` is idempotent by DB constraint.**

   ``UNIQUE(connection_id, external_event_id)`` ensures a channel
   that redelivers the same message does not create two inbox rows
   -- and therefore does not create two runs. On conflict,
   ``add_event`` returns the existing row (like ``create_run``'s
   fast path) rather than raising. Callers use the boolean
   ``was_created`` return to distinguish "new event" from
   "duplicate delivery".

2. **``claim_next`` uses a two-step UPDATE WHERE status='pending'.**

   Same pattern as ``SqliteDurableQueue.lease_one``. The first
   SELECT picks a candidate; the UPDATE atomically moves it to
   ``processing`` with the worker's lease. A zero-rowcount means
   another worker claimed it first -- return ``None`` and let the
   loop try again.

3. **``recover_expired_leases`` is required for correctness.**

   A worker that crashes mid-dispatch leaves the event in
   ``processing`` with a stale ``lease_expires_at``. Without
   recovery, that event is stuck forever. The InboxWorker calls
   this on every pass (cheap -- one indexed UPDATE).

4. **Status transitions.**

       pending -> processing -> done
                          \-> pending (retry)
                          \-> dead (attempt >= max_attempts)

   ``done``, ``dead`` are terminal. ``pending`` after a fail
   carries a fresh ``available_at`` (retry backoff).

5. **No ``revision`` field.**

   Events follow the queue's status-based optimistic concurrency
   pattern: ``UPDATE ... WHERE status = <expected>``. The DB is
   the authority; no separate revision counter.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


# ---------------------------------------------------------------------------
# DTOs
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InboxEvent:
    """Snapshot of one ``inbox_events`` row.

    Attributes:
        id: UUIDv7 identifier.
        connection_id: The connection that received the event.
        external_event_id: Channel-side unique id (Telegram
            ``update_id``, email ``Message-ID``, ...). Combined
            with ``connection_id`` for deduplication.
        event_type: Logical type (``"message.received"``,
            ``"email.received"``, ...). Used to match against
            ``event_subscriptions.event_type``.
        payload: Full normalized payload (JSON-safe dict).
            For channel events, this is the serialized
            ``InboundMessage``.
        status: ``pending`` | ``processing`` | ``done`` | ``dead``.
        attempt: How many times this event has been claimed.
        max_attempts: Retry cap (default 3).
        available_at: ISO 8601 UTC -- when the event becomes
            leaseable (retry backoff pushed this forward).
        lease_owner: Worker id holding the current lease, if any.
        lease_expires_at: ISO 8601 UTC -- when the lease expires.
        processed_at: ISO 8601 UTC -- set on ``done``.
        error: Structured error dict from the last failed attempt.
        created_at, updated_at: ISO 8601 UTC.
    """

    id: str
    connection_id: str
    external_event_id: str
    event_type: str
    payload: dict[str, Any]
    status: str
    attempt: int
    max_attempts: int
    available_at: str
    lease_owner: str | None
    lease_expires_at: str | None
    processed_at: str | None
    error: dict[str, Any] | None
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class EventSubscription:
    """Snapshot of one ``event_subscriptions`` row.

    ``event_type=None`` matches any event type on the bound
    connection. ``connection_id=None`` matches any connection for
    the bound event type. Both NULL is "fire on every event" --
    rarely desirable, but expressible.
    """

    id: str
    automation_id: str
    project_id: str | None
    event_type: str | None
    connection_id: str | None
    enabled: bool
    created_at: str
    updated_at: str


# ---------------------------------------------------------------------------
# Port
# ---------------------------------------------------------------------------


@runtime_checkable
class EventIntakePort(Protocol):
    """Persistence contract for the event intake pipeline."""

    async def add_event(
        self,
        *,
        connection_id: str,
        external_event_id: str,
        event_type: str,
        payload: dict[str, Any],
        now_iso: str,
    ) -> tuple[InboxEvent, bool]:
        """Insert an inbox event, or return the existing one.

        Returns ``(event, was_created)``. ``was_created=False``
        means the same ``(connection_id, external_event_id)`` was
        already stored -- a duplicate delivery. Callers use this
        flag to decide whether to run additional side effects;
        the pipeline itself treats both cases identically (the
        event is already pending and will be picked up).

        Raises:
            ValidationError: any required field is empty.
        """
        ...

    async def get_event(
        self, event_id: str
    ) -> InboxEvent | None:
        """Return the event by ID, or ``None``."""
        ...

    async def claim_next(
        self,
        *,
        worker_id: str,
        now_iso: str,
        lease_duration_seconds: int = 60,
    ) -> InboxEvent | None:
        """Atomically claim the oldest leaseable pending event.

        Returns the claimed event (status now ``processing``), or
        ``None`` when no event is currently leaseable. Uses
        ``UPDATE ... WHERE status='pending' AND available_at <= ?``
        with the claimed row re-read under
        ``populate_existing=True``.
        """
        ...

    async def recover_expired_leases(
        self, *, now_iso: str
    ) -> int:
        """Requeue events whose lease expired (worker crashed)."""
        ...

    async def complete(
        self,
        *,
        event_id: str,
        worker_id: str,
        now_iso: str,
    ) -> None:
        """Transition ``processing -> done``.

        Raises ``ConcurrencyError`` when the caller no longer
        owns the lease (another worker has taken over).
        """
        ...

    async def fail(
        self,
        *,
        event_id: str,
        worker_id: str,
        error: dict[str, Any],
        now_iso: str,
        retry_after_seconds: int = 0,
    ) -> bool:
        """Report a failure and either requeue or dead-letter.

        Returns ``True`` when requeued (retryable), ``False`` when
        dead-lettered. See ``SqliteDurableQueue.fail`` for the
        exact state transition rules.

        Raises ``ConcurrencyError`` when the caller no longer
        owns the lease.
        """
        ...

    async def find_subscriptions(
        self,
        *,
        event_type: str,
        connection_id: str,
    ) -> list[EventSubscription]:
        """Return every enabled subscription matching the event.

        A subscription matches when ``enabled=1`` AND
        ``(event_type IS NULL OR event_type = :event_type)`` AND
        ``(connection_id IS NULL OR connection_id = :connection_id)``.

        Ordering is adapter-defined (currently ``created_at ASC``).
        Callers must not rely on a specific order for correctness
        -- the dispatch loop creates one run per subscription and
        the order only affects the audit trail.
        """
        ...

    async def list_events(
        self,
        *,
        status: str | None = None,
        connection_id: str | None = None,
        event_type: str | None = None,
        limit: int = 50,
    ) -> list[InboxEvent]:
        """Return inbox events, newest first.

        All filters are optional; ``None`` means "do not filter on
        this field". Read-only -- used by the operator API
        (``GET /v1/events``) and by the replay flow to locate a
        dead event.

        Ordering is ``created_at DESC, id DESC`` so the newest
        event is always first; ``id`` breaks ties for events
        inserted within the same second.
        """
        ...

    async def requeue(
        self,
        *,
        event_id: str,
        now_iso: str,
        reset_attempts: bool = True,
    ) -> InboxEvent:
        """Return a non-processing event to ``pending`` (replay).

        This is the ONLY legitimate way to move an event
        *backwards* in its state machine. It exists because the
        plan requires an explicit replay path (Phase 11 "Event
        Replay"): a poison event whose subscription was fixed, or
        a dead event whose connector was offline, must be
        re-dispatchable without editing the database by hand.

        Contract:

          * ``processing`` events are rejected (ConcurrencyError)
            -- a worker holds the lease, and requeueing would
            produce two concurrent dispatches.
          * ``pending`` events are a no-op (returns the row).
          * ``done`` / ``dead`` events become ``pending`` again,
            with ``lease_*`` and ``error`` cleared. When
            ``reset_attempts`` is True the ``attempt`` counter
            restarts at 0 so the retry budget is fresh.

        Idempotency is preserved on the RUN side, not here:
        re-dispatching a ``done`` event reuses the runs created by
        the first dispatch (``run_key(automation_id, event_id)``),
        so replaying by requeue never duplicates a run. Use the
        replay use case's ``rerun`` mode when a NEW run is
        genuinely wanted.

        Raises:
            NotFoundError: when the event does not exist.
            ConcurrencyError: when the event is currently leased.
        """
        ...


__all__ = [
    "EventIntakePort",
    "EventSubscription",
    "InboxEvent",
]
