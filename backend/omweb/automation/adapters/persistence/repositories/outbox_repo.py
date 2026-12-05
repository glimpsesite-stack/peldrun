# backend/omweb/automation/adapters/persistence/repositories/outbox_repo.py

"""SQLAlchemy implementation of ``DeliveryPort`` (the outbox).

The port's state machine is enforced in SQL, not in Python. Every
state transition issues an ``UPDATE ... WHERE id = ? AND status =
?`` and inspects ``rowcount``. A zero result means either the
item has already moved (another worker beat us) or the lease was
lost -- both are surfaced as exceptions rather than silent no-ops.

Design notes
------------

1. **``claim_next`` uses ``UPDATE ... RETURNING`` in one
   statement.** SQLite 3.35+ (shipped with Python 3.12) supports
   RETURNING, so the claim is atomic without a separate SELECT +
   UPDATE. The sub-select picks the next eligible id; the outer
   UPDATE promotes it to ``sending`` and stamps the lease.

2. **Leases expire, they do not block.** A crashed worker leaves
   a ``sending`` row whose ``lease_expires_at`` is in the past.
   ``recover_expired`` transitions such rows back to ``pending``
   and increments ``attempts``. The outbox worker runs
   ``recover_expired`` at the start of every poll cycle (plan
   §36).

3. **``attempts`` counts *completed* attempts.** It starts at 0
   on insert and increments on ``fail``. ``complete`` and
   ``mark_uncertain`` do not touch it. ``recover_expired`` DOES
   increment it (a lost lease is an attempt that failed
   implicitly).

4. **``failed`` is not a status.** A failed attempt either moves
   the item back to ``pending`` (retry) or to ``dead`` (exhausted
   or non-retryable). The caller distinguishes "permanent
   failure" from "uncertain" via the ``retry_at`` argument:
   ``retry_at is None`` AND ``attempts >= max_attempts`` → dead;
   ``retry_at`` non-None → pending with available_at reset.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update

from omweb.automation.adapters.persistence.models.delivery import (
    DeliveryAttemptModel,
    OutboxModel,
)
from omweb.automation.ports.delivery import (
    OutboxDuplicateError,
    OutboxItem,
    OutboxLeaseLostError,
    OutboxNotFoundError,
)
from omweb.automation.shared.errors import ValidationError
from omweb.automation.shared.ids import new_id


logger = logging.getLogger(
    "omweb.automation.adapters.persistence.repositories.outbox"
)


#: Statuses a human may reconcile. ``pending``/``sending`` belong to
#: the worker; ``sent`` is already settled.
_RECONCILABLE_STATUSES: frozenset[str] = frozenset(
    {"uncertain", "dead"}
)

#: Verdicts ``resolve_uncertain`` accepts.
_RECONCILE_RESOLUTIONS: frozenset[str] = frozenset(
    {"sent", "retry", "dead"}
)


# ---------------------------------------------------------------------------
# ISO helpers
# ---------------------------------------------------------------------------


def _parse_iso(value: str) -> datetime:
    base = value[:-1] + "+00:00" if value.endswith("Z") else value
    return datetime.fromisoformat(base)


def _add_seconds(iso: str, seconds: int) -> str:
    dt = _parse_iso(iso) + timedelta(seconds=int(seconds))
    return (
        dt.astimezone(timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


# ---------------------------------------------------------------------------
# Repository
# ---------------------------------------------------------------------------


class SqlOutboxRepository:
    """SQLAlchemy-backed ``DeliveryPort``."""

    def __init__(self, session) -> None:
        self._session = session

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    async def add(self, item: OutboxItem) -> None:
        """Insert a new outbox item.

        Raises ``OutboxDuplicateError`` on idempotency_key conflict.
        """
        existing_stmt = select(OutboxModel).where(
            OutboxModel.idempotency_key == item.idempotency_key
        )
        existing = (
            await self._session.execute(existing_stmt)
        ).scalar_one_or_none()
        if existing is not None:
            raise OutboxDuplicateError(
                f"outbox idempotency key already used: "
                f"{item.idempotency_key}"
            )

        row = OutboxModel(
            id=item.id or new_id(),
            run_id=item.run_id,
            case_id=item.case_id,
            connection_id=item.connection_id,
            channel_kind=item.channel_kind,
            payload_json=item.payload_json,
            idempotency_key=item.idempotency_key,
            status="pending",
            available_at=item.available_at,
            attempts=0,
            max_attempts=item.max_attempts,
            created_at=item.created_at,
            updated_at=item.updated_at,
        )
        self._session.add(row)
        await self._session.flush()

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    async def find_by_id(
        self, item_id: str
    ) -> OutboxItem | None:
        stmt = select(OutboxModel).where(
            OutboxModel.id == item_id
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return self._to_dto(row) if row else None

    async def find_by_idempotency_key(
        self, idempotency_key: str
    ) -> OutboxItem | None:
        stmt = select(OutboxModel).where(
            OutboxModel.idempotency_key == idempotency_key
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return self._to_dto(row) if row else None

    # ------------------------------------------------------------------
    # Lease-bound state transitions
    # ------------------------------------------------------------------

    async def claim_next(
        self,
        *,
        worker_id: str,
        lease_seconds: int = 60,
        now_iso: str | None = None,
    ) -> OutboxItem | None:
        """Atomically transition the next eligible item to ``sending``."""
        if now_iso is None:
            now_iso = (
                datetime.now(tz=timezone.utc)
                .isoformat()
                .replace("+00:00", "Z")
            )
        lease_expires_at = _add_seconds(now_iso, lease_seconds)

        next_id_stmt = (
            select(OutboxModel.id)
            .where(OutboxModel.status == "pending")
            .where(OutboxModel.available_at <= now_iso)
            .order_by(
                OutboxModel.available_at.asc(),
                OutboxModel.created_at.asc(),
            )
            .limit(1)
        )
        candidate_id = (
            await self._session.execute(next_id_stmt)
        ).scalar_one_or_none()
        if candidate_id is None:
            return None

        claim_stmt = (
            update(OutboxModel)
            .where(OutboxModel.id == candidate_id)
            .where(OutboxModel.status == "pending")
            .values(
                status="sending",
                lease_owner=worker_id,
                lease_expires_at=lease_expires_at,
                updated_at=now_iso,
            )
            .returning(OutboxModel)
        )
        row = (
            await self._session.execute(claim_stmt)
        ).scalar_one_or_none()
        if row is None:
            return None
        await self._session.flush()
        return self._to_dto(row)

    async def heartbeat(
        self,
        *,
        item_id: str,
        worker_id: str,
        lease_seconds: int = 60,
        now_iso: str | None = None,
    ) -> None:
        if now_iso is None:
            now_iso = (
                datetime.now(tz=timezone.utc)
                .isoformat()
                .replace("+00:00", "Z")
            )
        lease_expires_at = _add_seconds(now_iso, lease_seconds)
        stmt = (
            update(OutboxModel)
            .where(OutboxModel.id == item_id)
            .where(OutboxModel.lease_owner == worker_id)
            .where(OutboxModel.status == "sending")
            .values(
                lease_expires_at=lease_expires_at,
                updated_at=now_iso,
            )
        )
        result = await self._session.execute(stmt)
        if result.rowcount == 0:
            raise OutboxLeaseLostError(
                f"lease lost on outbox item {item_id}."
            )
        await self._session.flush()

    async def complete(
        self,
        *,
        item_id: str,
        worker_id: str,
        external_message_id: str,
        sent_at: str,
    ) -> None:
        stmt = (
            update(OutboxModel)
            .where(OutboxModel.id == item_id)
            .where(OutboxModel.lease_owner == worker_id)
            .where(OutboxModel.status == "sending")
            .values(
                status="sent",
                external_message_id=external_message_id,
                sent_at=sent_at,
                lease_owner=None,
                lease_expires_at=None,
                updated_at=sent_at,
            )
        )
        result = await self._session.execute(stmt)
        if result.rowcount == 0:
            raise OutboxLeaseLostError(
                f"lease lost on outbox item {item_id} (complete)."
            )
        await self._session.flush()

    async def mark_uncertain(
        self,
        *,
        item_id: str,
        worker_id: str,
        error_json: str,
        now_iso: str,
    ) -> None:
        stmt = (
            update(OutboxModel)
            .where(OutboxModel.id == item_id)
            .where(OutboxModel.lease_owner == worker_id)
            .where(OutboxModel.status == "sending")
            .values(
                status="uncertain",
                last_error_json=error_json,
                lease_owner=None,
                lease_expires_at=None,
                updated_at=now_iso,
            )
        )
        result = await self._session.execute(stmt)
        if result.rowcount == 0:
            raise OutboxLeaseLostError(
                f"lease lost on outbox item {item_id} (uncertain)."
            )
        await self._session.flush()

    async def fail(
        self,
        *,
        item_id: str,
        worker_id: str,
        error_json: str,
        retry_at: str | None,
        now_iso: str,
    ) -> None:
        """Retry or dead-letter, based on ``retry_at`` + attempts."""
        # Fetch current attempts count -- we need it to decide
        # retry vs dead, and to write the delivery_attempts row.
        current_stmt = select(OutboxModel).where(
            OutboxModel.id == item_id
        )
        current = (
            await self._session.execute(current_stmt)
        ).scalar_one_or_none()
        if current is None:
            raise OutboxNotFoundError(
                f"outbox item {item_id} not found."
            )
        if current.lease_owner != worker_id:
            raise OutboxLeaseLostError(
                f"lease lost on outbox item {item_id} (fail)."
            )
        if current.status != "sending":
            raise OutboxLeaseLostError(
                f"outbox item {item_id} not in sending state "
                f"(status={current.status!r})."
            )

        next_attempts = current.attempts + 1
        exhausted = next_attempts >= current.max_attempts
        retryable = retry_at is not None and not exhausted
        new_status = "pending" if retryable else "dead"
        new_available_at = (
            retry_at if retryable else current.available_at
        )

        stmt = (
            update(OutboxModel)
            .where(OutboxModel.id == item_id)
            .where(OutboxModel.lease_owner == worker_id)
            .where(OutboxModel.status == "sending")
            .values(
                status=new_status,
                attempts=next_attempts,
                available_at=new_available_at,
                last_error_json=error_json,
                lease_owner=None,
                lease_expires_at=None,
                updated_at=now_iso,
            )
        )
        result = await self._session.execute(stmt)
        if result.rowcount == 0:
            raise OutboxLeaseLostError(
                f"lease lost on outbox item {item_id} (fail)."
            )

        attempt = DeliveryAttemptModel(
            id=new_id(),
            outbox_id=item_id,
            attempt_number=next_attempts,
            started_at=current.updated_at,
            finished_at=now_iso,
            status=("retry" if retryable else "dead"),
            error_code=None,
            error_message=error_json[:500],
            external_message_id=None,
        )
        self._session.add(attempt)
        await self._session.flush()

    async def recover_expired(
        self,
        *,
        now_iso: str,
    ) -> int:
        """Reclaim every ``sending`` item whose lease has expired.

        Each reclaimed item gets ``attempts += 1`` (a lost lease
        counts as a failed attempt) and returns to ``pending`` with
        ``available_at = now_iso``. Items whose attempts have now
        reached ``max_attempts`` are moved to ``dead``.
        """
        # Retrieve the ids of expired items first, so we can decide
        # retry vs dead per-row without a second scan.
        expired_stmt = select(
            OutboxModel.id,
            OutboxModel.attempts,
            OutboxModel.max_attempts,
        ).where(
            OutboxModel.status == "sending",
            OutboxModel.lease_expires_at <= now_iso,
        )
        expired_rows = (
            await self._session.execute(expired_stmt)
        ).all()
        if not expired_rows:
            return 0

        reclaimed = 0
        for row in expired_rows:
            item_id = row[0]
            attempts = row[1]
            max_attempts = row[2]
            next_attempts = attempts + 1
            new_status = (
                "dead"
                if next_attempts >= max_attempts
                else "pending"
            )
            stmt = (
                update(OutboxModel)
                .where(OutboxModel.id == item_id)
                .where(OutboxModel.status == "sending")
                .values(
                    status=new_status,
                    attempts=next_attempts,
                    available_at=now_iso,
                    lease_owner=None,
                    lease_expires_at=None,
                    updated_at=now_iso,
                )
            )
            result = await self._session.execute(stmt)
            reclaimed += result.rowcount

        await self._session.flush()
        return reclaimed

    # ------------------------------------------------------------------
    # Reconciliation (Phase 12 close-out)
    # ------------------------------------------------------------------

    async def find_uncertain(
        self, *, limit: int = 50
    ) -> list[OutboxItem]:
        """Return ``uncertain`` items, oldest first."""
        if limit < 1:
            raise ValidationError(
                "limit must be >= 1.", extra={"limit": limit}
            )
        stmt = (
            select(OutboxModel)
            .where(OutboxModel.status == "uncertain")
            .order_by(
                OutboxModel.created_at.asc(),
                OutboxModel.id.asc(),
            )
            .limit(limit)
            .execution_options(populate_existing=True)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._to_dto(r) for r in rows]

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
        """Apply an operator's reconciliation verdict to one item.

        Only ``uncertain`` and ``dead`` rows are reconcilable. A
        ``pending`` / ``sending`` / ``sent`` row is rejected: the
        first two are owned by the worker (a human verdict would be
        overwritten on the next poll), and the last is already
        settled.

        The transition is a single conditional UPDATE, so a worker
        that claims the row between the SELECT and the UPDATE
        cannot be overwritten.
        """
        if resolution not in _RECONCILE_RESOLUTIONS:
            raise ValidationError(
                f"Unknown resolution {resolution!r}.",
                extra={
                    "resolution": resolution,
                    "valid": sorted(_RECONCILE_RESOLUTIONS),
                },
            )
        if resolution == "sent" and not (
            receipt_id and receipt_id.strip()
        ):
            raise ValidationError(
                "resolution 'sent' requires a non-empty receipt_id.",
                extra={"item_id": item_id},
            )
        if resolution == "dead" and not (
            reason and reason.strip()
        ):
            raise ValidationError(
                "resolution 'dead' requires a non-empty reason.",
                extra={"item_id": item_id},
            )

        # Re-read for the error/audit payload and for a clean
        # not-found error before the UPDATE.
        current = await self.find_by_id(item_id)
        if current is None:
            raise OutboxNotFoundError(
                f"Outbox item {item_id!r} not found."
            )

        values: dict[str, object] = {"updated_at": now_iso}
        if resolution == "sent":
            values["status"] = "sent"
            values["sent_at"] = now_iso
            values["external_message_id"] = (receipt_id or "").strip()
            values["lease_owner"] = None
            values["lease_expires_at"] = None
        elif resolution == "retry":
            values["status"] = "pending"
            values["available_at"] = available_at or now_iso
            values["lease_owner"] = None
            values["lease_expires_at"] = None
            if reset_attempts:
                values["attempts"] = 0
        else:  # dead
            values["status"] = "dead"
            values["lease_owner"] = None
            values["lease_expires_at"] = None

        values["last_error_json"] = json.dumps(
            {
                "reconcile_resolution": resolution,
                "reconcile_reason": (reason or "").strip() or None,
                "reconcile_at": now_iso,
                "previous_error": (
                    json.loads(current.last_error_json)
                    if current.last_error_json
                    else None
                ),
            },
            ensure_ascii=False,
            sort_keys=True,
        )

        stmt = (
            update(OutboxModel)
            .where(
                OutboxModel.id == item_id,
                OutboxModel.status.in_(tuple(_RECONCILABLE_STATUSES)),
            )
            .values(**values)
        )
        result = await self._session.execute(stmt)
        if result.rowcount == 0:
            raise OutboxLeaseLostError(
                f"Outbox item {item_id!r} is in status "
                f"{current.status!r} and cannot be reconciled."
            )

        await self._session.flush()

        reloaded = await self.find_by_id(item_id)
        if reloaded is None:  # defensive -- row existed a line ago
            raise OutboxNotFoundError(
                f"Outbox item {item_id!r} vanished after "
                f"reconciliation."
            )
        return reloaded

    # ------------------------------------------------------------------
    # DTO conversion
    # ------------------------------------------------------------------

    @staticmethod
    def _to_dto(row: OutboxModel) -> OutboxItem:
        return OutboxItem(
            id=row.id,
            run_id=row.run_id,
            connection_id=row.connection_id,
            channel_kind=row.channel_kind,
            payload_json=row.payload_json,
            idempotency_key=row.idempotency_key,
            status=row.status,  # type: ignore[arg-type]
            available_at=row.available_at,
            attempts=row.attempts,
            max_attempts=row.max_attempts,
            created_at=row.created_at,
            updated_at=row.updated_at,
            case_id=row.case_id,
            lease_owner=row.lease_owner,
            lease_expires_at=row.lease_expires_at,
            last_error_json=row.last_error_json,
            external_message_id=row.external_message_id,
            sent_at=row.sent_at,
        )


__all__ = ["SqlOutboxRepository"]
