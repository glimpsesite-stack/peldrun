# backend/omweb/automation/application/schedules/create.py

"""Use cases for the schedule lifecycle.

Three functions, three operations:

  * ``create_schedule`` -- validates a trigger, inserts the row,
    computes the initial ``next_fire_at`` via the scheduler.

  * ``pause_schedule``  -- transitions ``pending -> paused``,
    preserving the historical ``next_fire_at`` for the UI.

  * ``resume_schedule`` -- transitions ``paused -> pending``,
    recomputing ``next_fire_at`` from "now" so a resume does not
    immediately catch-up-fire the entire paused window.

The three share the same invariants:

  * ``schedule.kind`` must match the trigger dict's kind.
  * The automation must exist (a schedule for a phantom
    automation would never fire -- the Scheduler Worker drops
    such rows into ``completed`` on the next due-check, but
    catching it at create time gives a clearer error).

Cron expression validity is NOT checked here -- the scheduler's
``compute_next_fire`` raises on a bad expression, and the use
case propagates that error as ``ValidationError``. Centralizing
cron validation in the scheduler means the same expression is
validated identically at create time, at preview time, and at
fire time.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.automation_repo import (
    SqlAutomationRepository,
)
from omweb.automation.adapters.persistence.repositories.schedule_repo import (
    Schedule,
    SqlScheduleRepository,
)
from omweb.automation.adapters.scheduler.sqlite_scheduler import (
    SqliteScheduler,
)
from omweb.automation.domain.triggers.parser import parse_trigger
from omweb.automation.domain.triggers.schedule import (
    ScheduleTrigger,
)
from omweb.automation.shared.errors import (
    NotFoundError,
    ValidationError,
)
from omweb.automation.shared.logging import get_logger


logger = get_logger(__name__)


async def create_schedule(
    *,
    session: AsyncSession,
    automation_id: str,
    trigger: dict,
    now_iso: str,
) -> Schedule:
    """Create a new schedule from a raw trigger dict.

    The trigger dict is parsed via ``domain/triggers/parser`` so
    every invariant (schedule kind, misfire policy, per-kind
    required fields) is checked before the INSERT.

    Args:
        session: Open ``AsyncSession``. Each repository call
            commits internally.
        automation_id: Owning automation. Must exist.
        trigger: Raw dict (see ``ScheduleTrigger`` for shape).
        now_iso: ISO 8601 UTC timestamp.

    Returns:
        The newly-created ``Schedule`` DTO, with ``next_fire_at``
        computed and persisted.

    Raises:
        NotFoundError: automation does not exist.
        ValidationError: invalid trigger, or cron expression the
            scheduler cannot parse (surfaced by ``compute_next_fire``).
    """
    if not automation_id:
        raise ValidationError("automation_id must be non-empty.")

    parsed = parse_trigger(trigger)
    if not isinstance(parsed, ScheduleTrigger):
        raise ValidationError(
            "Only schedule triggers can back a Schedule row; "
            f"got {parsed.type!r}.",
            extra={"trigger_type": parsed.type},
        )

    # Fail fast on a phantom automation.
    auto_repo = SqlAutomationRepository(session)
    automation = await auto_repo.get(automation_id)
    if automation is None:
        raise NotFoundError(
            f"Automation {automation_id!r} not found.",
            extra={"automation_id": automation_id},
        )

    repo = SqlScheduleRepository(session)
    schedule = await repo.add(
        automation_id=automation_id,
        kind=parsed.kind,
        timezone_name=parsed.timezone,
        misfire_policy=parsed.misfire_policy,
        max_catch_up=parsed.max_catch_up,
        cron_expression=(
            parsed.expression if parsed.kind == "cron" else None
        ),
        interval_seconds=(
            parsed.interval_seconds
            if parsed.kind == "interval"
            else None
        ),
        one_shot_at=(
            parsed.one_shot_at
            if parsed.kind == "one_time"
            else None
        ),
        metadata=parsed.extra or {},
    )

    # Compute initial next_fire_at via the scheduler -- one code
    # path for cron math, shared with fire-time and preview.
    scheduler = SqliteScheduler(session)
    try:
        next_fire = await scheduler.compute_next_fire(
            schedule.schedule_id, after_iso=now_iso
        )
    except Exception as exc:
        # Invalid cron or timezone. Remove the half-created row
        # so the operator can retry with a corrected expression
        # without an orphaned schedule in the DB.
        await repo.delete(schedule.schedule_id)
        raise ValidationError(
            f"Invalid schedule trigger: {exc}",
            extra={
                "automation_id": automation_id,
                "kind": parsed.kind,
            },
        ) from exc

    if next_fire is not None:
        await repo.set_next_fire_at(
            schedule.schedule_id,
            next_fire_at=next_fire,
            now_iso=now_iso,
        )

    refreshed = await repo.get(schedule.schedule_id)
    if refreshed is None:
        raise ValidationError(
            "Schedule disappeared immediately after creation.",
            extra={"schedule_id": schedule.schedule_id},
        )

    logger.info(
        "schedule.created",
        extra={
            "schedule_id": refreshed.schedule_id,
            "automation_id": automation_id,
            "kind": parsed.kind,
            "next_fire_at": refreshed.next_fire_at,
        },
    )
    return refreshed


async def pause_schedule(
    *,
    session: AsyncSession,
    schedule_id: str,
    now_iso: str,
) -> Schedule:
    """Pause a schedule.

    Preserves ``next_fire_at`` so the UI can render "would fire
    at T" while paused. Resume recomputes; see module docstring.
    """
    repo = SqlScheduleRepository(session)
    schedule = await repo.get(schedule_id)
    if schedule is None:
        raise NotFoundError(
            f"Schedule {schedule_id!r} not found.",
            extra={"schedule_id": schedule_id},
        )

    paused = await repo.pause(schedule_id, now_iso=now_iso)
    logger.info(
        "schedule.paused",
        extra={"schedule_id": schedule_id},
    )
    return paused


async def resume_schedule(
    *,
    session: AsyncSession,
    schedule_id: str,
    now_iso: str,
) -> Schedule:
    """Resume a paused schedule.

    Recomputes ``next_fire_at`` from ``now`` so a resume does not
    immediately fire every slot that elapsed while paused --
    that would be a surprise misfire, not a resume.
    """
    repo = SqlScheduleRepository(session)
    schedule = await repo.get(schedule_id)
    if schedule is None:
        raise NotFoundError(
            f"Schedule {schedule_id!r} not found.",
            extra={"schedule_id": schedule_id},
        )

    scheduler = SqliteScheduler(session)
    next_fire = await scheduler.compute_next_fire(
        schedule_id, after_iso=now_iso
    )
    if next_fire is None:
        raise ValidationError(
            f"Cannot resume schedule {schedule_id!r}: no "
            f"future fire time could be computed.",
            extra={"schedule_id": schedule_id},
        )

    resumed = await repo.resume(
        schedule_id,
        next_fire_at=next_fire,
        now_iso=now_iso,
    )
    logger.info(
        "schedule.resumed",
        extra={
            "schedule_id": schedule_id,
            "next_fire_at": next_fire,
        },
    )
    return resumed


__all__ = [
    "create_schedule",
    "pause_schedule",
    "resume_schedule",
]
