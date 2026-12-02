# backend/omweb/automation/adapters/scheduler/sqlite_scheduler.py

"""SQLite-backed implementation of the ``Scheduler`` port.

Design notes
------------

1. **Atomic claim via UPDATE ... RETURNING.**

   One SQL statement both selects the due rows and marks them
   claimed. SQLite 3.35+ supports ``RETURNING``; the project's
   pinned SQLite version has it. No SELECT-then-UPDATE race is
   possible even with multiple concurrent workers.

2. **Cron math with ``croniter`` + ``zoneinfo``.**

   ``croniter`` handles the 5-field cron grammar (and the common
   extensions). ``zoneinfo`` handles DST correctly: a schedule in
   ``Africa/Cairo`` firing at ``0 9 * * *`` fires at 09:00 local
   time year-round, not 09:00 UTC.

   The next-fire computation is timezone-aware in BOTH directions:
   input ``after_iso`` (UTC) -> converted to schedule TZ -> next
   cron tick -> converted back to UTC.

3. **Misfire policy is NOT enforced here.**

   ``claim_due_schedules`` returns exactly one
   ``ScheduledRunRequest`` per due schedule, carrying the
   ``misfire_policy`` and ``max_catch_up`` fields. The intake use
   case decides whether to fire one run, multiple runs (catch-up),
   or skip intermediate slots. This keeps the adapter focused on
   state transitions and pushes policy to the application layer
   where it is easier to test.

4. **Idempotency key is derived deterministically.**

   ``sched:{schedule_id}:{scheduled_for}`` -- stable across
   retries, unique across slots. Uses the project's canonical
   idempotency-key string form so downstream deduplication
   (``Run.idempotency_key``) treats schedule retries as no-ops.

5. **Time strings are ISO 8601 with UTC.**

   All ``*_iso`` parameters and outputs use the project's
   canonical form (``...+00:00`` or ``...Z``). Both accepted on
   input, always emitted as UTC.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import croniter
from sqlalchemy import select, update

from omweb.automation.adapters.persistence.models.schedule import (
    ScheduleModel,
    SCHEDULE_KIND_CRON,
    SCHEDULE_KIND_INTERVAL,
    SCHEDULE_KIND_ONE_TIME,
    SCHEDULE_STATE_CLAIMED,
    SCHEDULE_STATE_COMPLETED,
    SCHEDULE_STATE_PENDING,
)
from omweb.automation.ports.scheduler import (
    ScheduledRunRequest,
    Scheduler,
)
from omweb.automation.shared.errors import (
    ExecutionError,
    ValidationError,
)
from omweb.automation.shared.ids import new_id


logger = logging.getLogger("omweb.automation.sqlite_scheduler")


_UTC = timezone.utc


# ---------------------------------------------------------------------------
# ISO helpers
# ---------------------------------------------------------------------------


def _parse_iso(value: str) -> datetime:
    """Parse an ISO 8601 string into an aware UTC datetime.

    Accepts both ``+00:00`` and ``Z`` suffixes. Rejects naive
    datetimes (no offset) to prevent silent timezone bugs.
    """
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(
            "Expected a non-empty ISO 8601 timestamp.",
            extra={"value": value},
        )
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValidationError(
            f"Invalid ISO 8601 timestamp: {value!r}",
            extra={"value": value},
        ) from exc
    if parsed.tzinfo is None:
        raise ValidationError(
            f"Naive timestamp not allowed: {value!r}",
            extra={"value": value},
        )
    return parsed.astimezone(_UTC)


def _emit_iso(value: datetime) -> str:
    """Serialise an aware datetime as UTC ISO 8601 with Z suffix."""
    return value.astimezone(_UTC).isoformat().replace("+00:00", "Z")


def _idempotency_key(schedule_id: str, scheduled_for_iso: str) -> str:
    """Deterministic idempotency key for a fire slot.

    Length: ``sched:`` (6) + UUID (36) + ``:`` (1) + ISO (25) = 68
    characters. Fits comfortably in the ``runs.idempotency_key``
    column.
    """
    return f"sched:{schedule_id}:{scheduled_for_iso}"


# ---------------------------------------------------------------------------
# Adapter
# ---------------------------------------------------------------------------


class SqliteScheduler:
    """SQLAlchemy-backed ``Scheduler``.

    One instance per worker pass is the expected pattern (mirrors
    ``SqliteDurableQueue``). The scheduler is stateless across
    calls -- every operation opens the passed session, runs its
    statement(s), and returns.
    """

    def __init__(self, session) -> None:
        # ``session`` is an ``AsyncSession``. Typed as ``Any`` in
        # the constructor to avoid importing SQLAlchemy at module
        # top (mirrors the queue adapter's pattern).
        self._session = session

    # ------------------------------------------------------------------
    # Scheduler protocol
    # ------------------------------------------------------------------

    async def claim_due_schedules(
        self,
        now_iso: str,
        *,
        max_count: int = 10,
    ) -> list[ScheduledRunRequest]:
        """Atomically claim due schedules.

        Two-phase implementation:

          1. SELECT the due row IDs in ``next_fire_at`` order.
          2. UPDATE those exact IDs with a ``state='pending'`` guard
             and RETURNING, then re-sort by the SELECT order.

        Rationale for two phases: SQLite's ``RETURNING`` output order
        is NOT guaranteed to match a subquery's ``ORDER BY``. A single
        ``UPDATE ... WHERE id IN (SELECT ... ORDER BY ...) RETURNING``
        returns rows in an implementation-defined order, which broke
        ``test_claims_ordered_by_next_fire``. Splitting into SELECT
        (for order) + UPDATE-by-IDs (for atomicity) gives both.

        The UPDATE's ``WHERE state='pending'`` guard preserves
        concurrent-worker safety: a second worker's UPDATE affects 0
        rows for IDs already claimed by the first.

        The claim is intentionally NOT committed here. ``complete_fire``
        and ``release_claim`` are the commit points. If the caller
        crashes between claim and complete, the transaction rolls back
        and the schedule stays ``pending`` for the next pass.
        """
        if max_count <= 0:
            return []

        now_iso_norm = _emit_iso(_parse_iso(now_iso))

        # Phase 1: SELECT the due row IDs in priority order.
        due_stmt = (
            select(ScheduleModel.id)
            .where(ScheduleModel.state == SCHEDULE_STATE_PENDING)
            .where(ScheduleModel.next_fire_at.is_not(None))
            .where(ScheduleModel.next_fire_at <= now_iso_norm)
            .order_by(ScheduleModel.next_fire_at.asc())
            .limit(max_count)
        )
        due_rows = (await self._session.execute(due_stmt)).all()
        due_ids = [row[0] for row in due_rows]
        if not due_ids:
            return []

        # Phase 2: claim exactly those IDs atomically.
        update_stmt = (
            update(ScheduleModel)
            .where(ScheduleModel.id.in_(due_ids))
            .where(ScheduleModel.state == SCHEDULE_STATE_PENDING)
            .values(
                state=SCHEDULE_STATE_CLAIMED,
                claimed_at=now_iso_norm,
                claimed_by="scheduler",
            )
            .returning(
                ScheduleModel.id,
                ScheduleModel.automation_id,
                ScheduleModel.next_fire_at,
                ScheduleModel.misfire_policy,
                ScheduleModel.max_catch_up,
            )
        )
        rows = (await self._session.execute(update_stmt)).all()

        # Re-sort by SELECT order -- RETURNING order is not guaranteed.
        order_map = {sid: idx for idx, sid in enumerate(due_ids)}
        rows_sorted = sorted(
            rows, key=lambda r: order_map.get(r[0], len(due_ids))
        )

        requests: list[ScheduledRunRequest] = []
        for (
            row_id,
            automation_id,
            next_fire_at,
            misfire,
            max_cu,
        ) in rows_sorted:
            if next_fire_at is None:
                # Defensive: the WHERE clause guarantees non-NULL,
                # but a desynced in-memory ORM object could slip
                # through. Skip rather than crash.
                logger.warning(
                    "sqlite_scheduler.claim.missing_next_fire",
                    extra={"schedule_id": row_id},
                )
                continue
            requests.append(
                ScheduledRunRequest(
                    schedule_id=row_id,
                    automation_id=automation_id,
                    scheduled_for=next_fire_at,
                    idempotency_key=_idempotency_key(
                        row_id, next_fire_at
                    ),
                    misfire_policy=misfire or "skip",
                    max_catch_up=int(max_cu or 10),
                )
            )
        return requests

    async def complete_fire(
        self,
        request: ScheduledRunRequest,
        *,
        next_fire_at: str | None,
        now_iso: str,
    ) -> None:
        """Advance the schedule after a successful fire."""
        now_norm = _emit_iso(_parse_iso(now_iso))
        next_norm = (
            _emit_iso(_parse_iso(next_fire_at))
            if next_fire_at is not None
            else None
        )

        stmt = (
            update(ScheduleModel)
            .where(ScheduleModel.id == request.schedule_id)
            .where(ScheduleModel.state == SCHEDULE_STATE_CLAIMED)
            .values(
                last_fire_at=now_norm,
                next_fire_at=next_norm,
                claimed_at=None,
                claimed_by=None,
                state=(
                    SCHEDULE_STATE_PENDING
                    if next_norm is not None
                    else SCHEDULE_STATE_COMPLETED
                ),
                updated_at=now_norm,
            )
        )
        await self._session.execute(stmt)
        # Self-contained like the repositories (see ADR-002 rationale:
        # "Transaction boundaries: every method is self-contained").
        # This is REQUIRED because intermediate repository calls inside
        # the same worker pass (e.g., ``run_repo.add()`` during
        # ``_fire_*``) issue their own commits, ending the transaction
        # that held the claim. Without an explicit commit here, the
        # ``complete_fire`` UPDATE would be silently lost on session
        # close -- which is exactly the Phase 5 bug that made schedules
        # stick at ``state='claimed'``.
        await self._session.commit()

    async def release_claim(
        self,
        request: ScheduledRunRequest,
        *,
        now_iso: str,
    ) -> None:
        """Return a claimed schedule to ``pending`` for retry.

        Commits explicitly for the same reason as ``complete_fire``:
        the transaction that held the claim may have been ended by an
        intermediate repository commit, so this UPDATE must be durable
        on its own.
        """
        now_norm = _emit_iso(_parse_iso(now_iso))
        stmt = (
            update(ScheduleModel)
            .where(ScheduleModel.id == request.schedule_id)
            .where(ScheduleModel.state == SCHEDULE_STATE_CLAIMED)
            .values(
                claimed_at=None,
                claimed_by=None,
                state=SCHEDULE_STATE_PENDING,
                updated_at=now_norm,
            )
        )
        await self._session.execute(stmt)
        await self._session.commit()

    async def compute_next_fire(
        self,
        schedule_id: str,
        *,
        after_iso: str,
    ) -> str | None:
        """Compute the first fire strictly after ``after_iso``."""
        schedule = await self._load_schedule(schedule_id)
        if schedule is None:
            return None
        return self._compute_next_for_row(schedule, after_iso)

    async def preview_next_fires(
        self,
        schedule_id: str,
        *,
        count: int = 5,
        from_iso: str | None = None,
    ) -> list[str]:
        """Preview the next ``count`` fire times."""
        if count <= 0:
            return []
        schedule = await self._load_schedule(schedule_id)
        if schedule is None:
            return []
        cursor = from_iso or _emit_iso(datetime.now(tz=_UTC))
        out: list[str] = []
        # Cap iterations so a buggy cron expression cannot loop
        # forever.
        for _ in range(count * 3):
            nxt = self._compute_next_for_row(schedule, cursor)
            if nxt is None:
                break
            out.append(nxt)
            cursor = nxt
            if len(out) >= count:
                break
        return out

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _load_schedule(
        self, schedule_id: str
    ) -> ScheduleModel | None:
        if not isinstance(schedule_id, str) or not schedule_id.strip():
            return None
        result = await self._session.execute(
            select(ScheduleModel).where(
                ScheduleModel.id == schedule_id
            )
        )
        return result.scalar_one_or_none()

    def _compute_next_for_row(
        self, schedule: ScheduleModel, after_iso: str
    ) -> str | None:
        """Dispatch to the kind-specific computation."""
        after = _parse_iso(after_iso)
        kind = schedule.kind

        if kind == SCHEDULE_KIND_ONE_TIME:
            return self._one_time_next(schedule, after)
        if kind == SCHEDULE_KIND_INTERVAL:
            return self._interval_next(schedule, after)
        if kind == SCHEDULE_KIND_CRON:
            return self._cron_next(schedule, after)

        raise ExecutionError(
            f"Unknown schedule kind {kind!r} for {schedule.id!r}.",
            extra={
                "schedule_id": schedule.id,
                "kind": kind,
            },
        )

    def _one_time_next(
        self, schedule: ScheduleModel, after: datetime
    ) -> str | None:
        """One-shot: return the configured fire time if still future."""
        if not schedule.one_shot_at:
            return None
        one_shot = _parse_iso(schedule.one_shot_at)
        if one_shot <= after:
            return None
        return _emit_iso(one_shot)

    def _interval_next(
        self, schedule: ScheduleModel, after: datetime
    ) -> str | None:
        """Interval: advance by ``interval_seconds`` until past ``after``."""
        if not schedule.interval_seconds or schedule.interval_seconds <= 0:
            return None
        candidate = after + timedelta(seconds=schedule.interval_seconds)
        return _emit_iso(candidate)

    def _cron_next(
        self, schedule: ScheduleModel, after: datetime
    ) -> str | None:
        """Cron: use ``croniter`` in the schedule's timezone."""
        if not schedule.cron_expression:
            return None
        tz_name = schedule.timezone or "UTC"
        try:
            tz = ZoneInfo(tz_name)
        except ZoneInfoNotFoundError as exc:
            raise ExecutionError(
                f"Unknown timezone {tz_name!r} for schedule "
                f"{schedule.id!r}.",
                extra={
                    "schedule_id": schedule.id,
                    "timezone": tz_name,
                },
            ) from exc

        base_local = after.astimezone(tz)
        try:
            itr = croniter(schedule.cron_expression, base_local)
            nxt_local = itr.get_next(datetime)
        except Exception as exc:
            raise ExecutionError(
                f"Invalid cron expression "
                f"{schedule.cron_expression!r} for schedule "
                f"{schedule.id!r}.",
                extra={
                    "schedule_id": schedule.id,
                    "cron": schedule.cron_expression,
                },
            ) from exc

        if nxt_local.tzinfo is None:
            # croniter sometimes returns a naive datetime if the
            # base was naive. Defensive: treat it as local TZ.
            nxt_local = nxt_local.replace(tzinfo=tz)

        return _emit_iso(nxt_local.astimezone(_UTC))


__all__ = ["SqliteScheduler"]
