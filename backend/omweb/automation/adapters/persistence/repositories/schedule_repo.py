# backend/omweb/automation/adapters/persistence/repositories/schedule_repo.py

"""Repository for ``schedules`` rows.

Covers the CRUD surface the API needs (list, get, create, patch,
pause, resume, delete). The ACTUAL due-schedule claiming and
next-fire computation stay in ``adapters/scheduler/sqlite_scheduler.py``
because they are the Scheduler port's concern, not the repo's --
splitting them avoids two implementations of the cron math.

Design notes
------------

1. **Two DTOs, not one domain entity.**
   ``ScheduleModel`` has discriminator fields (``kind``,
   ``cron_expression``, ``interval_seconds``, ``one_shot_at``)
   that only make sense together. A single ``Schedule`` DTO
   keeps them bundled so the API layer never has to remember
   "which three fields go with kind=cron" for each response.
   The mapper between DTO and ORM is trivial and stays here.

2. **``add`` commits internally, matching ``SqlAutomationRepository``.**
   The port contract from the automation repo ("every method is
   self-contained") is applied here too: a caller in a worker
   does not have to manage a transaction around a single INSERT.

3. **``pause``/``resume`` do not touch ``next_fire_at`` on pause.**
   Pausing preserves the original ``next_fire_at`` so the
   operator can see "this would fire at T" in the UI. Resuming
   recomputes ``next_fire_at`` from "now" -- the historical
   slot is stale and firing for it would surprise the operator.

4. **``delete`` is hard delete.**
   Schedules carry no inbound FKs (runs reference ``automation_id``
   directly, not ``schedule_id``), so removing a schedule row
   leaves historical runs intact. This differs from automations
   (soft delete) because the schedule row itself carries no
   audit value once the operator has decided to remove it.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.models.schedule import (
    ScheduleModel,
    SCHEDULE_STATE_COMPLETED,
    SCHEDULE_STATE_PAUSED,
    SCHEDULE_STATE_PENDING,
)
from omweb.automation.shared.errors import (
    ConcurrencyError,
    ValidationError,
)


_HARD_LIMIT_CAP = 200


# ---------------------------------------------------------------------------
# DTO
# ---------------------------------------------------------------------------


from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class Schedule:
    """Read-side snapshot of a ``schedules`` row."""

    schedule_id: str
    automation_id: str
    kind: str
    timezone: str
    misfire_policy: str
    max_catch_up: int
    state: str
    next_fire_at: str | None
    last_fire_at: str | None
    claimed_at: str | None
    claimed_by: str | None
    cron_expression: str | None = None
    interval_seconds: int | None = None
    one_shot_at: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Repository
# ---------------------------------------------------------------------------


class SqlScheduleRepository:
    """SQLAlchemy-backed persistence for ``schedules``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    async def get(self, schedule_id: str) -> Schedule | None:
        if not schedule_id:
            raise ValueError("schedule_id must be non-empty.")
        stmt = (
            select(ScheduleModel)
            .where(ScheduleModel.id == schedule_id)
            .execution_options(populate_existing=True)
        )
        row = (
            (await self._session.execute(stmt)).scalar_one_or_none()
        )
        return self._to_dto(row) if row else None

    async def list_by_automation(
        self,
        automation_id: str,
        *,
        state: str | None = None,
        limit: int = 50,
    ) -> list[Schedule]:
        if not automation_id:
            raise ValueError("automation_id must be non-empty.")
        effective = min(limit, _HARD_LIMIT_CAP)
        stmt = (
            select(ScheduleModel)
            .where(
                ScheduleModel.automation_id == automation_id
            )
            .order_by(ScheduleModel.created_at.desc())
            .limit(effective)
            .execution_options(populate_existing=True)
        )
        if state is not None:
            stmt = stmt.where(ScheduleModel.state == state)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._to_dto(r) for r in rows]

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    async def add(
        self,
        *,
        automation_id: str,
        kind: str,
        timezone_name: str,
        misfire_policy: str,
        max_catch_up: int,
        cron_expression: str | None = None,
        interval_seconds: int | None = None,
        one_shot_at: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Schedule:
        """Insert a new schedule in ``pending`` state.

        ``next_fire_at`` is left NULL initially. The caller
        (``application/schedules/create.py``) computes it via
        ``SqliteScheduler.compute_next_fire`` and calls
        ``set_next_fire_at`` immediately after. This two-step
        pattern keeps the cron math in the scheduler, not here.
        """
        from omweb.automation.shared.ids import new_id
        from datetime import datetime, timezone as _tz

        now = datetime.now(tz=_tz.utc).isoformat()
        row = ScheduleModel(
            id=new_id(),
            automation_id=automation_id,
            kind=kind,
            cron_expression=cron_expression,
            interval_seconds=interval_seconds,
            one_shot_at=one_shot_at,
            timezone=timezone_name,
            misfire_policy=misfire_policy,
            max_catch_up=max_catch_up,
            state=SCHEDULE_STATE_PENDING,
            next_fire_at=None,
            metadata_json=json.dumps(
                metadata or {},
                ensure_ascii=False,
                sort_keys=True,
            ),
            created_at=now,
            updated_at=now,
            revision=1,
        )
        self._session.add(row)
        try:
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise ConcurrencyError(
                "Failed to insert schedule.",
                extra={"automation_id": automation_id},
            ) from exc

        # Refresh from DB so caller sees committed state.
        return await self.get(row.id)  # type: ignore[return-value]

    async def set_next_fire_at(
        self,
        schedule_id: str,
        *,
        next_fire_at: str | None,
        now_iso: str,
    ) -> None:
        """Persist the initial ``next_fire_at`` for a fresh schedule.

        When ``next_fire_at`` is None (e.g. a one-shot that has
        already passed), the schedule is moved to
        ``completed`` -- it will never fire.
        """
        new_state = (
            SCHEDULE_STATE_PENDING
            if next_fire_at is not None
            else SCHEDULE_STATE_COMPLETED
        )
        stmt = (
            update(ScheduleModel)
            .where(ScheduleModel.id == schedule_id)
            .values(
                next_fire_at=next_fire_at,
                state=new_state,
                updated_at=now_iso,
                revision=ScheduleModel.revision + 1,
            )
        )
        result = await self._session.execute(stmt)
        if result.rowcount == 0:
            await self._session.rollback()
            raise ValidationError(
                f"Schedule {schedule_id!r} not found.",
                extra={"schedule_id": schedule_id},
            )
        await self._session.commit()

    async def update_config(
        self,
        schedule_id: str,
        *,
        misfire_policy: str | None = None,
        max_catch_up: int | None = None,
        cron_expression: str | None = None,
        interval_seconds: int | None = None,
        one_shot_at: str | None = None,
        timezone_name: str | None = None,
        now_iso: str,
    ) -> Schedule:
        """Patch a subset of a schedule's config fields.

        Firing-adjacent changes (cron expression, interval,
        one-shot time, timezone) invalidate ``next_fire_at`` and
        require recomputation. The caller (API endpoint) does
        that via the scheduler after this returns. This method
        does not compute it -- keeping the cron math out of the
        repository.
        """
        values: dict[str, Any] = {
            "updated_at": now_iso,
            "revision": ScheduleModel.revision + 1,
        }
        if misfire_policy is not None:
            values["misfire_policy"] = misfire_policy
        if max_catch_up is not None:
            values["max_catch_up"] = max_catch_up
        if cron_expression is not None:
            values["cron_expression"] = cron_expression
        if interval_seconds is not None:
            values["interval_seconds"] = interval_seconds
        if one_shot_at is not None:
            values["one_shot_at"] = one_shot_at
        if timezone_name is not None:
            values["timezone"] = timezone_name

        stmt = (
            update(ScheduleModel)
            .where(ScheduleModel.id == schedule_id)
            .values(**values)
        )
        result = await self._session.execute(stmt)
        if result.rowcount == 0:
            await self._session.rollback()
            raise ValidationError(
                f"Schedule {schedule_id!r} not found.",
                extra={"schedule_id": schedule_id},
            )
        await self._session.commit()

        updated = await self.get(schedule_id)
        if updated is None:
            raise ValidationError(
                f"Schedule {schedule_id!r} disappeared after update.",
                extra={"schedule_id": schedule_id},
            )
        return updated

    async def pause(
        self, schedule_id: str, *, now_iso: str
    ) -> Schedule:
        """Move a ``pending`` schedule to ``paused``.

        Idempotent: pausing an already-paused schedule leaves the
        state unchanged (``rowcount`` is 1 because the WHERE
        clause matches the state regardless of the target).

        Rejects schedules in ``completed`` state (nothing to
        pause) and ``claimed`` state (a fire is in progress; the
        operator must wait or fail the claim).
        """
        stmt = (
            update(ScheduleModel)
            .where(ScheduleModel.id == schedule_id)
            .where(
                ScheduleModel.state.in_(
                    (SCHEDULE_STATE_PENDING, SCHEDULE_STATE_PAUSED)
                )
            )
            .values(
                state=SCHEDULE_STATE_PAUSED,
                updated_at=now_iso,
                revision=ScheduleModel.revision + 1,
            )
        )
        result = await self._session.execute(stmt)
        if result.rowcount == 0:
            await self._session.rollback()
            raise ValidationError(
                f"Cannot pause schedule {schedule_id!r}: "
                f"either it does not exist, is completed, or is "
                f"currently being fired.",
                extra={"schedule_id": schedule_id},
            )
        await self._session.commit()

        updated = await self.get(schedule_id)
        if updated is None:
            raise ValidationError(
                f"Schedule {schedule_id!r} disappeared.",
                extra={"schedule_id": schedule_id},
            )
        return updated

    async def resume(
        self,
        schedule_id: str,
        *,
        next_fire_at: str,
        now_iso: str,
    ) -> Schedule:
        """Move a ``paused`` schedule back to ``pending``.

        Requires a freshly-computed ``next_fire_at``; the caller
        computes it via the scheduler so resuming a schedule
        whose old slot has already passed does not immediately
        fire a stale catch-up.
        """
        stmt = (
            update(ScheduleModel)
            .where(ScheduleModel.id == schedule_id)
            .where(ScheduleModel.state == SCHEDULE_STATE_PAUSED)
            .values(
                state=SCHEDULE_STATE_PENDING,
                next_fire_at=next_fire_at,
                updated_at=now_iso,
                revision=ScheduleModel.revision + 1,
            )
        )
        result = await self._session.execute(stmt)
        if result.rowcount == 0:
            await self._session.rollback()
            raise ValidationError(
                f"Cannot resume schedule {schedule_id!r}: "
                f"either it does not exist or is not paused.",
                extra={"schedule_id": schedule_id},
            )
        await self._session.commit()

        updated = await self.get(schedule_id)
        if updated is None:
            raise ValidationError(
                f"Schedule {schedule_id!r} disappeared.",
                extra={"schedule_id": schedule_id},
            )
        return updated

    async def delete(self, schedule_id: str) -> bool:
        """Hard-delete a schedule row.

        Returns True when a row was removed, False when nothing
        matched (already gone). Never raises on "not found" --
        DELETE is idempotent from the caller's perspective.
        """
        stmt = select(ScheduleModel).where(
            ScheduleModel.id == schedule_id
        )
        row = (
            (await self._session.execute(stmt)).scalar_one_or_none()
        )
        if row is None:
            return False
        await self._session.delete(row)
        await self._session.commit()
        return True

    # ------------------------------------------------------------------
    # DTO conversion
    # ------------------------------------------------------------------

    @staticmethod
    def _to_dto(row: ScheduleModel) -> Schedule:
        try:
            metadata = (
                json.loads(row.metadata_json)
                if row.metadata_json
                else {}
            )
            if not isinstance(metadata, dict):
                metadata = {}
        except Exception:
            metadata = {}
        return Schedule(
            schedule_id=row.id,
            automation_id=row.automation_id,
            kind=row.kind,
            timezone=row.timezone,
            misfire_policy=row.misfire_policy,
            max_catch_up=row.max_catch_up,
            state=row.state,
            next_fire_at=row.next_fire_at,
            last_fire_at=row.last_fire_at,
            claimed_at=row.claimed_at,
            claimed_by=row.claimed_by,
            cron_expression=row.cron_expression,
            interval_seconds=row.interval_seconds,
            one_shot_at=row.one_shot_at,
            metadata=metadata,
        )


__all__ = ["Schedule", "SqlScheduleRepository"]
