# backend/omweb/automation/application/actions/session_bound_outbox_adapter.py

"""Session-bound DeliveryPort adapter for step-dispatcher use.

Unlike ``OutboxDeliveryAdapter`` (which opens its own session per
call), this adapter operates on a session supplied by the caller --
specifically the ``RunWorker``'s current ``AsyncSession``.

Design notes
------------

1. **Why this exists.**

   ``OutboxDeliveryAdapter`` was written for the pre-refactor world
   where the ``StepDispatcher`` was a process-wide singleton and the
   delivery port had no access to any particular worker's session.
   That design is now obsolete: the dispatcher is built PER RUN by
   ``dispatcher_factory`` and receives the worker's current session.

   Opening a second SQLite connection from inside the worker (as
   ``OutboxDeliveryAdapter`` does) causes ``database is locked``
   errors on SQLite: the worker's session holds a pending write
   transaction (from ``step_run_repo.update_status``) while the new
   connection tries to acquire a second write lock. SQLite allows
   only ONE writer at a time.

2. **No commit, no close.**

   The caller (``WorkflowExecutor._execute_step``) owns the
   transaction. When the step transitions to SUCCEEDED via
   ``step_run_repo.update_status``, that method commits, which
   atomically persists BOTH the ``outbox`` insert and the
   ``step_runs`` update. This is the correct transactional boundary
   for a workflow step: either the outbox item was recorded AND the
   step succeeded, or neither happened.

3. **Protocol coverage.**

   ``DeliveryPort`` declares methods for the outbox worker
   (``claim_next``, ``heartbeat``, ``complete``, ...). The dispatcher
   NEVER calls any of them -- only ``add`` and
   ``find_by_idempotency_key`` are used during step execution. The
   other methods raise ``NotImplementedError`` to make misuse
   obvious during development rather than silently no-op.
"""

from __future__ import annotations

from omweb.automation.adapters.persistence.repositories.outbox_repo import (
    SqlOutboxRepository,
)
from omweb.automation.ports.delivery import OutboxItem


class SessionBoundOutboxAdapter:
    """``DeliveryPort`` backed by the caller's session.

    See module docstring for the rationale. Safe to instantiate per
    run; MUST NOT be shared across runs because it holds a session
    reference that is only valid for one worker iteration.
    """

    def __init__(self, session) -> None:
        if session is None:
            raise ValueError(
                "SessionBoundOutboxAdapter requires a non-None session."
            )
        self._session = session

    # ------------------------------------------------------------------
    # Used by the dispatcher's _ActionExecutor._handle_allow path
    # ------------------------------------------------------------------

    async def add(self, item: OutboxItem) -> None:
        """Insert the outbox row in the caller's transaction.

        Does NOT commit. The caller (``step_run_repo.update_status``
        that runs right after the dispatcher returns) commits, which
        makes the outbox insert atomic with the step's SUCCEEDED
        transition.
        """
        repo = SqlOutboxRepository(self._session)
        await repo.add(item)

    async def find_by_idempotency_key(
        self, idempotency_key: str
    ) -> OutboxItem | None:
        """Lookup for dedup -- reads from the caller's session.

        Reads see the current transaction's writes, so a prior
        ``add`` in the same run is visible.
        """
        repo = SqlOutboxRepository(self._session)
        return await repo.find_by_idempotency_key(idempotency_key)

    async def find_by_id(self, item_id: str) -> OutboxItem | None:
        repo = SqlOutboxRepository(self._session)
        return await repo.find_by_id(item_id)

    async def create_case_message(
        self,
        *,
        case_id: str,
        channel_kind: str,
        sender: str,
        content_text: str,
        external_message_id: str,
        now_iso: str,
        delivery_status: str = "queued",
    ) -> None:
        """Mirror an outbox delivery onto the case timeline.

        Called by ``enqueue_delivery`` when the caller passes a
        ``case_id`` AND ``create_case_message=True``. Uses the SAME
        session as the outbox insert, so both rows commit (or roll
        back) atomically.

        ``sender`` distinguishes the originator:
          * ``"agent"``    -- automation-reply (workflow ACTION)
          * ``"operator"`` -- human reply (not used here; the
                              reply use case builds its own)
        """
        from omweb.automation.adapters.persistence.repositories.support_repo import (
            SqlSupportRepository,
        )
        from omweb.automation.domain.support.message import (
            new_outbound_message,
        )

        repo = SqlSupportRepository(self._session)
        message = new_outbound_message(
            case_id=case_id,
            channel=channel_kind,
            sender=sender,
            content_text=content_text,
            now_iso=now_iso,
            external_message_id=external_message_id,
            delivery_status=delivery_status,
        )
        await repo.add_message(message)

    # ------------------------------------------------------------------
    # Outbox-worker lifecycle -- not called by the dispatcher.
    # ------------------------------------------------------------------

    async def claim_next(self, **_kwargs):
        raise NotImplementedError(
            "SessionBoundOutboxAdapter is not an outbox worker; use "
            "SqlOutboxRepository directly from the outbox worker."
        )

    async def heartbeat(self, **_kwargs):
        raise NotImplementedError(
            "SessionBoundOutboxAdapter is not an outbox worker."
        )

    async def complete(self, **_kwargs):
        raise NotImplementedError(
            "SessionBoundOutboxAdapter is not an outbox worker."
        )

    async def mark_uncertain(self, **_kwargs):
        raise NotImplementedError(
            "SessionBoundOutboxAdapter is not an outbox worker."
        )

    async def fail(self, **_kwargs):
        raise NotImplementedError(
            "SessionBoundOutboxAdapter is not an outbox worker."
        )

    async def recover_expired(self) -> int:
        raise NotImplementedError(
            "SessionBoundOutboxAdapter is not an outbox worker."
        )

    async def find_uncertain(self, **_kwargs):
        raise NotImplementedError(
            "SessionBoundOutboxAdapter is not an outbox worker."
        )

    async def resolve_uncertain(self, **_kwargs):
        raise NotImplementedError(
            "SessionBoundOutboxAdapter is not an outbox worker."
        )


__all__ = ["SessionBoundOutboxAdapter"]
