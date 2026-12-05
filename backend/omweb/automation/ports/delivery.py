# backend/omweb/automation/ports/delivery.py

"""Port: transactional outbox for external deliveries.

Every outbound side effect (message send, webhook call, ...) is
written to the outbox *in the same transaction* that records
the decision to send. A background ``outbox_worker`` picks
items up, executes them via the appropriate ``ChannelPort``,
and records the outcome.

This module defines the port and its DTOs. The concrete
``SqlOutboxRepository`` lives under
``adapters/persistence/repositories/`` and is wired in a later
batch, once the delivery tables exist (batch 2 migration).

Design invariants:

1. **One row per external delivery intent.** An outbox item is
   a *unit of intent* ("deliver this payload via this
   connection"), not a single attempt. Retries update the
   ``attempts`` counter on the same row -- they do not create
   new rows. Attempt-level forensic detail is captured by
   ``last_error_json``, which is overwritten on each failed
   attempt.

2. **``status`` is a 5-state machine.**

       pending --(claim)--> sending --(complete)--> sent
                                      --(uncertain)--> uncertain
                                      --(fail, retry)--> pending
                                      --(fail, exhaust)--> dead

   ``sending`` is a lease state: if the worker crashes without
   transitioning, ``recover_expired`` moves the row back to
   ``pending`` with ``attempts += 1``. ``uncertain`` and
   ``dead`` are terminal.

3. **Idempotency key is unique across the outbox.** Enqueueing
   the same ``(run_id, action_id)`` twice must NOT create two
   rows. Callers check ``find_by_idempotency_key`` first; the
   DB UNIQUE constraint is the second line of defence.

4. **Leases, not locks.** ``claim_next`` returns an item with
   ``lease_owner`` and ``lease_expires_at`` set. The worker
   must ``heartbeat`` (or complete/fail) before the lease
   expires, or another worker will reclaim the item. This is
   the standard pattern for durable queues without a central
   broker (SQLite WAL, plan §36).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol


OutboxStatus = Literal[
    "pending", "sending", "sent", "uncertain", "dead"
]


@dataclass(frozen=True)
class OutboxItem:
    """Snapshot of a single outbox row.

    Plain data. No domain behavior -- the repository is the only
    writer, and callers treat instances as immutable. Field
    layout mirrors the ``outbox`` table exactly; a future column
    addition is a breaking change to this DTO and must be
    accompanied by a DTO migration.
    """

    id: str
    #: Run-scoped deliveries set ``run_id``; manual operator replies
    #: (Phase 13) set ``case_id`` instead. Exactly one is non-None --
    #: the invariant is enforced by
    #: ``application/delivery/enqueue.py``, not by the schema, so a
    #: future third origin does not need a migration.
    run_id: str | None
    connection_id: str
    channel_kind: str
    payload_json: str
    idempotency_key: str
    status: OutboxStatus
    available_at: str
    attempts: int
    max_attempts: int
    created_at: str
    updated_at: str
    case_id: str | None = None
    lease_owner: str | None = None
    lease_expires_at: str | None = None
    last_error_json: str | None = None
    external_message_id: str | None = None
    sent_at: str | None = None


class OutboxDuplicateError(Exception):
    """Raised when ``add`` conflicts on ``idempotency_key``.

    The caller typically catches this, looks up the existing
    item via ``find_by_idempotency_key``, and returns the
    existing item's id -- the outbox's own idempotency contract.
    """


class OutboxNotFoundError(Exception):
    """Raised when a lookup by id finds no row."""


class OutboxLeaseLostError(Exception):
    """Raised when a lease-bound operation is called after expiry.

    Possible causes: another worker reclaimed the item because
    the current worker missed a heartbeat; the worker's own
    internal timer misreported; a clock skew between workers.
    In every case, the safe response is to abandon the current
    attempt -- the new lease owner is authoritative.
    """


class DeliveryPort(Protocol):
    """Transactional outbox interface.

    The port is responsible for the row state machine ONLY.
    Actual message delivery is the outbox worker's job (it uses
    ``ChannelPort`` and ``ConnectorRuntimePort`` under the hood).
    """

    async def add(self, item: OutboxItem) -> None:
        """Insert a new outbox item.

        Raises ``OutboxDuplicateError`` if ``item.idempotency_key``
        already exists.
        """
        ...

    async def find_by_id(self, item_id: str) -> OutboxItem | None:
        """Return the item or ``None``."""
        ...

    async def find_by_idempotency_key(
        self, idempotency_key: str
    ) -> OutboxItem | None:
        """Return the item or ``None``."""
        ...

    async def claim_next(
        self,
        *,
        worker_id: str,
        lease_seconds: int = 60,
    ) -> OutboxItem | None:
        """Atomically transition the next eligible item to ``sending``.

        Eligibility: ``status == 'pending'`` AND
        ``available_at <= now``. Ordering: ``available_at ASC,
        created_at ASC`` (FIFO among eligible items).

        Returns ``None`` when the outbox has no eligible items.
        """
        ...

    async def heartbeat(
        self,
        *,
        item_id: str,
        worker_id: str,
        lease_seconds: int = 60,
    ) -> None:
        """Extend the lease for an in-flight item.

        Raises ``OutboxLeaseLostError`` if the current
        ``lease_owner`` is not ``worker_id``.
        """
        ...

    async def complete(
        self,
        *,
        item_id: str,
        worker_id: str,
        external_message_id: str,
        sent_at: str,
    ) -> None:
        """Transition ``sending`` -> ``sent``.

        Raises ``OutboxLeaseLostError`` if the lease was lost.
        """
        ...

    async def mark_uncertain(
        self,
        *,
        item_id: str,
        worker_id: str,
        error_json: str,
    ) -> None:
        """Transition ``sending`` -> ``uncertain`` (terminal).

        The item is never auto-retried. An operator (or a future
        reconciliation worker) is the only path back to a
        retryable state.
        """
        ...

    async def fail(
        self,
        *,
        item_id: str,
        worker_id: str,
        error_json: str,
        retry_at: str | None,
    ) -> None:
        """Transition ``sending`` -> ``pending`` (retry) or ``dead``.

        ``retry_at == None`` or ``attempts >= max_attempts`` moves
        the item to ``dead``. Otherwise the item returns to
        ``pending`` with ``available_at = retry_at`` and
        ``attempts += 1``.
        """
        ...

    async def recover_expired(self) -> int:
        """Reclaim every ``sending`` item whose lease has expired.

        Returns the number of items reclaimed. Called periodically
        by the outbox worker's recovery pass (plan §36, §39) so a
        crashed worker cannot stall the queue.
        """
        ...

    async def find_uncertain(
        self, *, limit: int = 50
    ) -> list["OutboxItem"]:
        """Return ``uncertain`` items, oldest first (reconciliation).

        ``uncertain`` is terminal by design: the send may or may not
        have reached the channel, and only an external check can
        decide. This read is the entry point for that check
        (plan §35 "Reconciliation").

        Ordering is ``created_at ASC`` -- the oldest unresolved
        delivery is the one most likely to have a customer waiting
        on it, and reconciliation is a manual queue, so FIFO is the
        fair order.
        """
        ...

    async def resolve_uncertain(
        self,
        *,
        item_id: str,
        resolution: str,
        now_iso: str,
        receipt_id: str | None = None,
        reason: str | None = None,
        available_at: str | None = None,
        reset_attempts: bool = True,
    ) -> "OutboxItem":
        """Resolve an ``uncertain`` (or ``dead``) item by hand.

        Args:
            item_id: The outbox row to resolve.
            resolution: ``"sent"`` | ``"retry"`` | ``"dead"``.

                * ``sent`` -- the operator confirmed the message
                  reached the channel. Requires ``receipt_id``
                  (the channel's message id) so provenance is
                  restored; the row moves to ``sent``.
                * ``retry`` -- the operator confirmed it did NOT
                  reach the channel and wants it sent again. The
                  row returns to ``pending`` at ``available_at``.
                * ``dead`` -- abandon it. The row stays terminal,
                  with ``reason`` recorded in ``last_error_json``.

            now_iso: ISO 8601 UTC timestamp.
            receipt_id: External message id (``sent`` only).
            reason: Free-form operator note -- required for
                ``dead``, optional otherwise. Recorded in the row's
                ``last_error_json`` under ``reconcile_reason`` so
                the audit trail explains why a human overwrote the
                worker's verdict.
            available_at: When a ``retry`` becomes leaseable
                (defaults to ``now_iso``).
            reset_attempts: ``retry`` only -- restart the attempt
                counter so the retry budget is not already spent.

        Raises:
            NotFoundError: no such item.
            ValidationError: unknown resolution, or missing
                ``receipt_id`` / ``reason`` where required.
            ConcurrencyError: the item is not in a reconcilable
                state (a worker re-claimed it, for instance).
        """
        ...


__all__ = [
    "DeliveryPort",
    "OutboxDuplicateError",
    "OutboxItem",
    "OutboxLeaseLostError",
    "OutboxNotFoundError",
    "OutboxStatus",
]
