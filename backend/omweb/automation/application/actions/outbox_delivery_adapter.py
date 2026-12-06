# backend/omweb/automation/application/actions/outbox_delivery_adapter.py

"""DeliveryPort adapter backed by SqlOutboxRepository.

Implements the FULL ``DeliveryPort`` protocol, delegating every
method to a fresh ``SqlOutboxRepository`` session. The dispatcher
needs ``find_by_idempotency_key`` (dedup) and ``add`` (insert), but
the protocol also declares the outbox-worker lifecycle methods —
implementing them here keeps the adapter swappable with the real
repository without further changes.
"""

from __future__ import annotations

from omweb.automation.adapters.persistence.repositories.outbox_repo import (
    SqlOutboxRepository,
)
from omweb.automation.ports.delivery import OutboxItem


class OutboxDeliveryAdapter:
    """Full DeliveryPort implementation over SqlOutboxRepository.

    Every method opens its own session, uses the repository, and
    commits (for writes) or closes (for reads). No session lives
    across calls — this is important because the dispatcher is a
    SINGLETON shared across runs, so a session-bound adapter would
    leak state between runs.
    """

    def __init__(self, session_factory) -> None:
        self._session_factory = session_factory

    # ------------------------------------------------------------------
    # Write path (used by ActionExecutor → enqueue_delivery)
    # ------------------------------------------------------------------

    async def add(self, item: OutboxItem) -> None:
        async with self._session_factory() as sess:
            repo = SqlOutboxRepository(sess)
            await repo.add(item)
            await sess.commit()

    async def find_by_idempotency_key(
        self, idempotency_key: str
    ) -> OutboxItem | None:
        async with self._session_factory() as sess:
            repo = SqlOutboxRepository(sess)
            return await repo.find_by_idempotency_key(idempotency_key)

    async def find_by_id(self, item_id: str) -> OutboxItem | None:
        async with self._session_factory() as sess:
            repo = SqlOutboxRepository(sess)
            return await repo.find_by_id(item_id)

    # ------------------------------------------------------------------
    # Outbox worker lifecycle (not called by the dispatcher, but part
    # of the DeliveryPort protocol — implemented for completeness so
    # any future caller can rely on this adapter)
    # ------------------------------------------------------------------

    async def claim_next(
        self,
        *,
        worker_id: str,
        lease_seconds: int = 60,
    ) -> OutboxItem | None:
        async with self._session_factory() as sess:
            repo = SqlOutboxRepository(sess)
            item = await repo.claim_next(
                worker_id=worker_id,
                lease_seconds=lease_seconds,
            )
            await sess.commit()
            return item

    async def heartbeat(
        self,
        *,
        item_id: str,
        worker_id: str,
        lease_seconds: int = 60,
    ) -> None:
        async with self._session_factory() as sess:
            repo = SqlOutboxRepository(sess)
            await repo.heartbeat(
                item_id=item_id,
                worker_id=worker_id,
                lease_seconds=lease_seconds,
            )
            await sess.commit()

    async def complete(
        self,
        *,
        item_id: str,
        worker_id: str,
        external_message_id: str,
        sent_at: str,
    ) -> None:
        async with self._session_factory() as sess:
            repo = SqlOutboxRepository(sess)
            await repo.complete(
                item_id=item_id,
                worker_id=worker_id,
                external_message_id=external_message_id,
                sent_at=sent_at,
            )
            await sess.commit()

    async def mark_uncertain(
        self,
        *,
        item_id: str,
        worker_id: str,
        error_json: str,
    ) -> None:
        async with self._session_factory() as sess:
            repo = SqlOutboxRepository(sess)
            await repo.mark_uncertain(
                item_id=item_id,
                worker_id=worker_id,
                error_json=error_json,
            )
            await sess.commit()

    async def fail(
        self,
        *,
        item_id: str,
        worker_id: str,
        error_json: str,
        retry_at: str | None,
    ) -> None:
        async with self._session_factory() as sess:
            repo = SqlOutboxRepository(sess)
            await repo.fail(
                item_id=item_id,
                worker_id=worker_id,
                error_json=error_json,
                retry_at=retry_at,
            )
            await sess.commit()

    async def recover_expired(self) -> int:
        async with self._session_factory() as sess:
            repo = SqlOutboxRepository(sess)
            count = await repo.recover_expired()
            await sess.commit()
            return count

    async def find_uncertain(
        self, *, limit: int = 50
    ) -> list[OutboxItem]:
        async with self._session_factory() as sess:
            repo = SqlOutboxRepository(sess)
            return await repo.find_uncertain(limit=limit)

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
    ) -> OutboxItem:
        async with self._session_factory() as sess:
            repo = SqlOutboxRepository(sess)
            item = await repo.resolve_uncertain(
                item_id=item_id,
                resolution=resolution,
                now_iso=now_iso,
                receipt_id=receipt_id,
                reason=reason,
                available_at=available_at,
                reset_attempts=reset_attempts,
            )
            await sess.commit()
            return item
