# backend/omweb/automation/adapters/persistence/repositories/event_repo.py

"""SQLAlchemy implementation of ``EventIntakePort``.

Design notes:

1. **``flush()`` only, no ``commit()``.** Same pattern as the
   other newer repos (``connector_repo``, ``approval_repo``,
   ``support_repo``). Callers own the transaction boundary.

2. **``populate_existing=True`` on every SELECT.** ADR-001 /
   HANDOFF §7.2.

3. **Two-step claim in ``claim_next``.** Select candidate, then
   atomic UPDATE. Portable across SQLite builds (no reliance on
   RETURNING), same as ``SqliteDurableQueue.lease_one``.

4. **``recover_expired_leases`` is called by the worker, not by
   ``claim_next``.** Keeping recovery separate lets tests
   trigger it deterministically without relying on a
   ``processing`` row aging past its lease.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update

from omweb.automation.adapters.persistence.models.event import (
    EventSubscriptionModel,
    InboxEventModel,
)
from omweb.automation.ports.event_intake import (
    EventSubscription,
    InboxEvent,
)
from omweb.automation.shared.errors import (
    ConcurrencyError,
    NotFoundError,
    ValidationError,
)
from omweb.automation.shared.ids import new_id


logger = logging.getLogger(
    "omweb.automation.adapters.persistence.repositories.event"
)


def _parse_iso(iso: str) -> datetime:
    raw = iso[:-1] + "+00:00" if iso.endswith("Z") else iso
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _to_iso(dt: datetime) -> str:
    return (
        dt.astimezone(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


class SqlEventRepository:
    """SQLAlchemy-backed ``EventIntakePort`` implementation."""

    def __init__(self, session) -> None:
        self._session = session

    # ------------------------------------------------------------------
    # Inbox events
    # ------------------------------------------------------------------

    async def add_event(
        self,
        *,
        connection_id: str,
        external_event_id: str,
        event_type: str,
        payload: dict,
        now_iso: str,
    ) -> tuple[InboxEvent, bool]:
        if not connection_id or not connection_id.strip():
            raise ValidationError(
                "connection_id must be non-empty.",
                extra={"connection_id": connection_id},
            )
        if not external_event_id or not external_event_id.strip():
            raise ValidationError(
                "external_event_id must be non-empty.",
                extra={"external_event_id": external_event_id},
            )
        if not event_type or not event_type.strip():
            raise ValidationError(
                "event_type must be non-empty.",
                extra={"event_type": event_type},
            )
        if not isinstance(payload, dict):
            raise ValidationError(
                "payload must be a dict.",
                extra={"type": type(payload).__name__},
            )

        # Fast path: existing row for this (connection, external_id).
        stmt = (
            select(InboxEventModel)
            .where(
                InboxEventModel.connection_id == connection_id,
                InboxEventModel.external_event_id
                == external_event_id,
            )
            .execution_options(populate_existing=True)
        )
        existing = (
            (await self._session.execute(stmt))
            .scalar_one_or_none()
        )
        if existing is not None:
            return self._to_inbox_dto(existing), False

        row = InboxEventModel(
            id=new_id(),
            connection_id=connection_id.strip(),
            external_event_id=external_event_id.strip(),
            event_type=event_type.strip(),
            payload_json=json.dumps(
                payload, ensure_ascii=False, sort_keys=True
            ),
            status="pending",
            attempt=0,
            max_attempts=3,
            available_at=now_iso,
            lease_owner=None,
            lease_expires_at=None,
            processed_at=None,
            error_json=None,
            created_at=now_iso,
            updated_at=now_iso,
        )
        self._session.add(row)
        try:
            await self._session.flush()
        except Exception as exc:
            # A concurrent insert with the same (connection,
            # external_event_id) raced us. Re-read the winner.
            logger.warning(
                "event_repo.add_event_race",
                extra={
                    "connection_id": connection_id,
                    "external_event_id": external_event_id,
                },
            )
            await self._session.rollback()
            stmt2 = (
                select(InboxEventModel)
                .where(
                    InboxEventModel.connection_id == connection_id,
                    InboxEventModel.external_event_id
                    == external_event_id,
                )
                .execution_options(populate_existing=True)
            )
            winner = (
                (await self._session.execute(stmt2))
                .scalar_one_or_none()
            )
            if winner is None:
                raise exc
            return self._to_inbox_dto(winner), False

        return self._to_inbox_dto(row), True

    async def get_event(
        self, event_id: str
    ) -> InboxEvent | None:
        if not event_id or not event_id.strip():
            raise ValueError("event_id must be non-empty.")

        stmt = (
            select(InboxEventModel)
            .where(InboxEventModel.id == event_id.strip())
            .execution_options(populate_existing=True)
        )
        row = (
            (await self._session.execute(stmt))
            .scalar_one_or_none()
        )
        return self._to_inbox_dto(row) if row else None

    async def claim_next(
        self,
        *,
        worker_id: str,
        now_iso: str,
        lease_duration_seconds: int = 60,
    ) -> InboxEvent | None:
        # 1. Pick the oldest leaseable pending event.
        select_stmt = (
            select(InboxEventModel.id)
            .where(
                InboxEventModel.status == "pending",
                InboxEventModel.available_at <= now_iso,
            )
            .order_by(InboxEventModel.created_at.asc())
            .limit(1)
        )
        candidate_id = (
            (await self._session.execute(select_stmt))
            .scalar_one_or_none()
        )
        if candidate_id is None:
            return None

        # 2. Compute lease expiry.
        lease_expiry = _to_iso(
            _parse_iso(now_iso)
            + timedelta(seconds=lease_duration_seconds)
        )

        # 3. Atomic claim.
        result = await self._session.execute(
            update(InboxEventModel)
            .where(
                InboxEventModel.id == candidate_id,
                InboxEventModel.status == "pending",
            )
            .values(
                status="processing",
                lease_owner=worker_id,
                lease_expires_at=lease_expiry,
                attempt=InboxEventModel.attempt + 1,
                updated_at=now_iso,
            )
        )
        if result.rowcount == 0:
            # Another worker claimed it between SELECT and UPDATE.
            return None

        await self._session.flush()

        # 4. Re-read under populate_existing.
        refresh_stmt = (
            select(InboxEventModel)
            .where(InboxEventModel.id == candidate_id)
            .execution_options(populate_existing=True)
        )
        row = (
            (await self._session.execute(refresh_stmt))
            .scalar_one()
        )
        return self._to_inbox_dto(row)

    async def recover_expired_leases(
        self, *, now_iso: str
    ) -> int:
        result = await self._session.execute(
            update(InboxEventModel)
            .where(
                InboxEventModel.status == "processing",
                InboxEventModel.lease_expires_at < now_iso,
            )
            .values(
                status="pending",
                lease_owner=None,
                lease_expires_at=None,
                available_at=now_iso,
                updated_at=now_iso,
            )
        )
        return int(result.rowcount or 0)

    async def complete(
        self,
        *,
        event_id: str,
        worker_id: str,
        now_iso: str,
    ) -> None:
        result = await self._session.execute(
            update(InboxEventModel)
            .where(
                InboxEventModel.id == event_id,
                InboxEventModel.status == "processing",
                InboxEventModel.lease_owner == worker_id,
            )
            .values(
                status="done",
                processed_at=now_iso,
                lease_owner=None,
                lease_expires_at=None,
                updated_at=now_iso,
            )
        )
        if result.rowcount == 0:
            raise ConcurrencyError(
                f"Event {event_id!r} is no longer leased by "
                f"{worker_id!r}.",
                extra={
                    "event_id": event_id,
                    "worker_id": worker_id,
                },
            )
        await self._session.flush()

    async def fail(
        self,
        *,
        event_id: str,
        worker_id: str,
        error: dict,
        now_iso: str,
        retry_after_seconds: int = 0,
    ) -> bool:
        # Re-read the current attempt / max_attempts to decide
        # requeue vs dead. Read inside the same transaction so the
        # decision is consistent with the UPDATE that follows.
        stmt = (
            select(InboxEventModel)
            .where(InboxEventModel.id == event_id)
            .execution_options(populate_existing=True)
        )
        row = (
            (await self._session.execute(stmt))
            .scalar_one_or_none()
        )
        if row is None:
            raise ConcurrencyError(
                f"Event {event_id!r} not found.",
                extra={"event_id": event_id},
            )

        is_retryable = row.attempt < row.max_attempts
        next_available = (
            _to_iso(
                _parse_iso(now_iso)
                + timedelta(seconds=retry_after_seconds)
            )
            if is_retryable
            else now_iso
        )

        result = await self._session.execute(
            update(InboxEventModel)
            .where(
                InboxEventModel.id == event_id,
                InboxEventModel.status == "processing",
                InboxEventModel.lease_owner == worker_id,
            )
            .values(
                status="pending" if is_retryable else "dead",
                available_at=next_available,
                lease_owner=None,
                lease_expires_at=None,
                error_json=json.dumps(
                    error or {},
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                updated_at=now_iso,
            )
        )
        if result.rowcount == 0:
            raise ConcurrencyError(
                f"Event {event_id!r} is no longer leased by "
                f"{worker_id!r}.",
                extra={
                    "event_id": event_id,
                    "worker_id": worker_id,
                },
            )
        await self._session.flush()
        return is_retryable

    # ------------------------------------------------------------------
    # Read + replay (Phase 11 close-out)
    # ------------------------------------------------------------------

    async def list_events(
        self,
        *,
        status: str | None = None,
        connection_id: str | None = None,
        event_type: str | None = None,
        limit: int = 50,
    ) -> list[InboxEvent]:
        """Return inbox events, newest first.

        Every filter is optional. ``limit`` is clamped by the
        caller (API layer) -- the repo only enforces a sane
        upper bound so a hand-written call cannot scan the whole
        table.
        """
        if limit < 1:
            raise ValidationError(
                "limit must be >= 1.", extra={"limit": limit}
            )

        stmt = select(InboxEventModel)
        if status is not None:
            stmt = stmt.where(InboxEventModel.status == status)
        if connection_id is not None:
            stmt = stmt.where(
                InboxEventModel.connection_id == connection_id
            )
        if event_type is not None:
            stmt = stmt.where(
                InboxEventModel.event_type == event_type
            )
        stmt = (
            stmt.order_by(
                InboxEventModel.created_at.desc(),
                InboxEventModel.id.desc(),
            )
            .limit(limit)
            .execution_options(populate_existing=True)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._to_inbox_dto(r) for r in rows]

    async def requeue(
        self,
        *,
        event_id: str,
        now_iso: str,
        reset_attempts: bool = True,
    ) -> InboxEvent:
        """Move a non-processing event back to ``pending``.

        Uses ``UPDATE ... WHERE status <> 'processing'`` so a
        leased event can never be reset underneath a running
        worker. A zero rowcount is disambiguated with a follow-up
        read: it is either "not found" or "currently leased".

        ``available_at`` is set to ``now_iso`` so the inbox worker
        picks the event up on its next poll instead of waiting for
        the previous backoff to elapse.
        """
        if not event_id or not event_id.strip():
            raise ValidationError("event_id must be non-empty.")

        values: dict[str, object] = {
            "status": "pending",
            "available_at": now_iso,
            "lease_owner": None,
            "lease_expires_at": None,
            "processed_at": None,
            "error_json": None,
            "updated_at": now_iso,
        }
        if reset_attempts:
            values["attempt"] = 0

        result = await self._session.execute(
            update(InboxEventModel)
            .where(
                InboxEventModel.id == event_id,
                InboxEventModel.status != "processing",
            )
            .values(**values)
        )
        if result.rowcount == 0:
            # Either the row does not exist, or a worker holds the
            # lease right now. Distinguish the two so the caller
            # sees 404 vs 409 instead of a generic conflict.
            current = await self.get_event(event_id)
            if current is None:
                raise NotFoundError(
                    f"Event {event_id!r} not found.",
                    extra={"event_id": event_id},
                )
            raise ConcurrencyError(
                f"Event {event_id!r} is currently leased by "
                f"{current.lease_owner!r}; it cannot be requeued.",
                extra={
                    "event_id": event_id,
                    "lease_owner": current.lease_owner,
                },
            )

        await self._session.flush()

        stmt = (
            select(InboxEventModel)
            .where(InboxEventModel.id == event_id)
            .execution_options(populate_existing=True)
        )
        row = (await self._session.execute(stmt)).scalar_one()
        return self._to_inbox_dto(row)

    # ------------------------------------------------------------------
    # Subscriptions
    # ------------------------------------------------------------------

    async def find_subscriptions(
        self,
        *,
        event_type: str,
        connection_id: str,
    ) -> list[EventSubscription]:
        stmt = (
            select(EventSubscriptionModel)
            .where(
                EventSubscriptionModel.enabled == 1,
                (
                    EventSubscriptionModel.event_type.is_(None)
                    | (
                        EventSubscriptionModel.event_type
                        == event_type
                    )
                ),
                (
                    EventSubscriptionModel.connection_id.is_(
                        None
                    )
                    | (
                        EventSubscriptionModel.connection_id
                        == connection_id
                    )
                ),
            )
            .order_by(
                EventSubscriptionModel.created_at.asc()
            )
            .execution_options(populate_existing=True)
        )
        rows = (
            (await self._session.execute(stmt))
            .scalars()
            .all()
        )
        return [self._to_sub_dto(r) for r in rows]

    # ------------------------------------------------------------------
    # DTO conversion
    # ------------------------------------------------------------------

    @staticmethod
    def _to_inbox_dto(row: InboxEventModel) -> InboxEvent:
        try:
            payload = (
                json.loads(row.payload_json)
                if row.payload_json
                else {}
            )
        except Exception:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}

        error: dict | None = None
        if row.error_json:
            try:
                parsed = json.loads(row.error_json)
                if isinstance(parsed, dict):
                    error = parsed
            except Exception:
                error = None

        return InboxEvent(
            id=row.id,
            connection_id=row.connection_id,
            external_event_id=row.external_event_id,
            event_type=row.event_type,
            payload=payload,
            status=row.status,
            attempt=row.attempt,
            max_attempts=row.max_attempts,
            available_at=row.available_at,
            lease_owner=row.lease_owner,
            lease_expires_at=row.lease_expires_at,
            processed_at=row.processed_at,
            error=error,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    @staticmethod
    def _to_sub_dto(
        row: EventSubscriptionModel,
    ) -> EventSubscription:
        return EventSubscription(
            id=row.id,
            automation_id=row.automation_id,
            project_id=row.project_id,
            event_type=row.event_type,
            connection_id=row.connection_id,
            enabled=bool(row.enabled),
            created_at=row.created_at,
            updated_at=row.updated_at,
        )


__all__ = ["SqlEventRepository"]
