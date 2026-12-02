# backend/omweb/automation/adapters/persistence/models/schedule.py

"""SQLAlchemy model for the ``schedules`` table.

One row per schedule trigger attached to an automation. The
``triggers`` concept from the plan (§11.1) is implemented here as
a single table with a ``kind`` discriminator -- event-based triggers
live in a separate table (``event_subscriptions``, added in a later
phase) because their state machine is different.

Design notes
------------

1. **Discriminated by ``kind``, not by inheritance.**

   Three schedule kinds share ~90% of their columns:

       cron       -- ``cron_expression`` + ``timezone``
       interval   -- ``interval_seconds``
       one_time   -- ``one_shot_at`` (the single fire time)

   A single table with nullable kind-specific columns is simpler
   than three joined tables, keeps the atomic claim query to one
   WHERE clause, and matches the plan's §47 grouping under a single
   ``schedules`` table. The domain validator rejects rows that set
   more than one kind-specific column.

2. **State machine is small and explicit.**

   pending   -- normal state, waiting for ``next_fire_at``
   claimed   -- a worker is currently processing this fire
   paused    -- user-paused or automation-disabled; skipped
   completed -- one-shot fired (terminal)

   No ``failed`` state: a failed *fire* releases the claim back to
   ``pending``. The run itself has its own FAILED status; the
   schedule is not affected by a run failure.

3. **Atomic claim via UPDATE ... RETURNING.**

   SQLite's ``RETURNING`` (3.35+) lets the adapter perform the claim
   as a single statement:

       UPDATE schedules SET state='claimed', claimed_at=?, ...
       WHERE id IN (SELECT id FROM schedules WHERE ... LIMIT ?)
       RETURNING id, automation_id, next_fire_at, ...

   No SELECT-then-UPDATE race. Combined with ``BEGIN IMMEDIATE``
   (already used by the queue), this is safe under any concurrency.

4. **``next_fire_at`` is NULL only for paused/completed schedules.**

   The claim query is ``WHERE state='pending' AND next_fire_at <= ?``.
   NULL would break the comparison; the adapter is expected to keep
   paused/completed rows out of the pending pool by the state
   condition alone.

5. **No ``updated_at`` trigger.** ``TimestampMixin`` is applied for
   consistency with the rest of the schema, but the adapter
   explicitly sets ``updated_at`` on every state transition --
   the mixin's ``onupdate`` is not relied upon. This matches the
   explicit-over-implicit rule from ADR-005.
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
    RevisionMixin,
    TimestampMixin,
    UUID_STR,
)


# ---------------------------------------------------------------------------
# Enumerated string values
#
# Kept as plain strings in the DB (not SQLAlchemy Enum) for forward
# compatibility -- adding a new kind or policy in V2 does not require
# a schema migration.
# ---------------------------------------------------------------------------


SCHEDULE_KIND_CRON = "cron"
SCHEDULE_KIND_INTERVAL = "interval"
SCHEDULE_KIND_ONE_TIME = "one_time"

MISFIRE_POLICY_SKIP = "skip"
MISFIRE_POLICY_RUN_ONCE = "run_once"
MISFIRE_POLICY_CATCH_UP = "catch_up"

SCHEDULE_STATE_PENDING = "pending"
SCHEDULE_STATE_CLAIMED = "claimed"
SCHEDULE_STATE_PAUSED = "paused"
SCHEDULE_STATE_COMPLETED = "completed"


# ---------------------------------------------------------------------------
# schedules
# ---------------------------------------------------------------------------


class ScheduleModel(Base, IdMixin, TimestampMixin, RevisionMixin):
    """One row per schedule trigger."""

    __tablename__ = "schedules"

    # -- Identity --------------------------------------------------
    automation_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("automations.id", ondelete="CASCADE"),
        nullable=False,
    )

    # -- Kind discriminator + per-kind config ----------------------
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    cron_expression: Mapped[str | None] = mapped_column(
        String(200), nullable=True
    )
    interval_seconds: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    one_shot_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )
    timezone: Mapped[str] = mapped_column(
        String(60), nullable=False, default="UTC"
    )

    # -- Firing policy ---------------------------------------------
    misfire_policy: Mapped[str] = mapped_column(
        String(20), nullable=False, default=MISFIRE_POLICY_SKIP
    )
    max_catch_up: Mapped[int] = mapped_column(
        Integer, nullable=False, default=10
    )

    # -- Runtime state ---------------------------------------------
    state: Mapped[str] = mapped_column(
        String(20), nullable=False, default=SCHEDULE_STATE_PENDING
    )
    next_fire_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )
    last_fire_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )
    claimed_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )
    claimed_by: Mapped[str | None] = mapped_column(
        String(120), nullable=True
    )

    # -- Escape hatch ----------------------------------------------
    # Free-form JSON for future metadata (labels, notes, links).
    # Never queried by SQL -- loaded whole and passed through.
    metadata_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False, default="{}"
    )

    __table_args__ = (
        # The single hot path: claim-due query filters on both
        # columns together.
        Index(
            "ix_schedules_state_next_fire",
            "state",
            "next_fire_at",
        ),
        # Used by the API to list schedules for an automation.
        Index(
            "ix_schedules_automation_id",
            "automation_id",
        ),
    )
