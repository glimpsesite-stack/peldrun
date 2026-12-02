# backend/omweb/automation/ports/scheduler.py

"""Protocol for the scheduler subsystem.

The scheduler is responsible for turning "it is time" into
"a Run was requested". It owns the durable state of *when* each
schedule should fire next, and exposes an atomic claim primitive
so multiple workers can cooperate without duplicate fires.

Design notes
------------

1. **The port carries a DTO, not the domain Schedule.**

   ``ScheduledRunRequest`` is the minimal information the intake
   use case needs to actually create a Run:

       * which automation to fire,
       * which slot is being fired (``scheduled_for``),
       * which idempotency key to pass to ``create_run``.

   The full ``domain.Schedule`` entity lives inside the adapter.
   The application layer never sees cron expressions, timezone
   strings, or misfire policies directly -- those are the
   scheduler's concern, not the run creator's.

2. **Claim is atomic; completion is separate.**

   ``claim_due_schedules`` MUST atomically transition schedules from
   ``pending`` to ``claimed`` in a single transaction and return the
   claimed rows. Two workers calling it concurrently MUST NOT see the
   same schedule.

   ``complete_fire`` advances the schedule after the run was
   successfully created. ``release_claim`` reverts the claim on
   failure so the next worker pass can retry.

   This split (claim -> do work -> complete/release) is the standard
   outbox/queue pattern; the scheduler reuses it rather than
   inventing a new one.

3. **Computation lives in the adapter.**

   ``compute_next_fire`` and ``preview_next_fires`` are declared on
   the port so the intake use case can drive misfire-policy handling
   (skip / run_once / catch_up) without reimplementing cron math.
   The adapter uses ``croniter`` + ``zoneinfo``; the port never
   imports either.

4. **Timezone-aware by construction.**

   All ``*_iso`` parameters and return values are ISO 8601 strings
   with a UTC offset (the project's canonical ``...+00:00`` or
   ``...Z`` form, see ``shared/clock.py``). Naive timestamps are
   forbidden -- the adapter validates and raises ``ValidationError``
   on violation.

5. **One-shot schedules auto-complete.**

   ``complete_fire`` with ``next_fire_at=None`` on a ``one_time``
   schedule transitions it to ``completed``. The intake use case
   does not need a special branch; it always passes the
   ``compute_next_fire`` result, which is ``None`` for one-shots.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


# ---------------------------------------------------------------------------
# DTO carried by the port
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ScheduledRunRequest:
    """One due-schedule fire request.

    Attributes:
        schedule_id: The primary key of the ``schedules`` row.
        automation_id: The automation this schedule fires runs for.
        scheduled_for: The fire slot being fired, as an ISO 8601 UTC
            string. This is the ORIGINAL scheduled time, not ``now``
            -- idempotency and audit rely on the original slot even
            when the fire is late.
        idempotency_key: A deterministic key derived from
            ``(schedule_id, scheduled_for)``. Passed verbatim to
            ``create_run`` so that retrying the same claim yields
            the same Run instead of a duplicate.
        misfire_policy: ``"skip"``, ``"run_once"``, or
            ``"catch_up"``. The intake use case uses this to decide
            how many missed slots (if any) to backfill.
        max_catch_up: The upper bound on backfilled runs for
            ``catch_up``. Ignored by the other policies.
    """

    schedule_id: str
    automation_id: str
    scheduled_for: str
    idempotency_key: str
    misfire_policy: str = "skip"
    max_catch_up: int = 10


# ---------------------------------------------------------------------------
# Port
# ---------------------------------------------------------------------------


@runtime_checkable
class Scheduler(Protocol):
    """Durable schedule state + next-fire computation."""

    async def claim_due_schedules(
        self,
        now_iso: str,
        *,
        max_count: int = 10,
    ) -> list[ScheduledRunRequest]:
        """Atomically claim up to ``max_count`` due schedules.

        A schedule is "due" when its ``next_fire_at <= now_iso`` and
        its ``state == 'pending'``. Claimed schedules transition to
        ``state='claimed'`` with the caller's worker id and a
        claim timestamp so another worker pass cannot pick them up.

        Returns one ``ScheduledRunRequest`` per claimed schedule.
        Returns an empty list when no schedules are due.

        ``max_count`` bounds the number of rows claimed per call so
        a large backlog does not starve other workers.
        """
        ...

    async def complete_fire(
        self,
        request: ScheduledRunRequest,
        *,
        next_fire_at: str | None,
        now_iso: str,
    ) -> None:
        """Record a successful fire and advance ``next_fire_at``.

        ``next_fire_at=None`` completes a one-shot schedule
        (transitions to ``state='completed'``). Non-None advances
        to ``state='pending'`` with the new ``next_fire_at``.

        Idempotent: a second call for the same request after the
        row already moved past ``claimed`` is a no-op (the row's
        state guard rejects the update).
        """
        ...

    async def release_claim(
        self,
        request: ScheduledRunRequest,
        *,
        now_iso: str,
    ) -> None:
        """Revert a claim after a failed fire attempt.

        Transitions the row back to ``state='pending'`` without
        touching ``next_fire_at``. The next claim pass will retry
        the same slot.

        Used when the run could not be created (e.g., automation
        lookup failed transiently). Not used when the automation is
        paused or deleted -- in that case ``complete_fire`` with
        ``next_fire_at=None`` is preferred to stop the schedule.
        """
        ...

    async def compute_next_fire(
        self,
        schedule_id: str,
        *,
        after_iso: str,
    ) -> str | None:
        """Compute the FIRST fire strictly after ``after_iso``.

        Returns ``None`` when the schedule is a one-shot that already
        fired, when it is paused, or when no further fire is
        representable (cron with an impossible expression).

        Used by the intake use case to advance ``next_fire_at`` and
        to backfill missed slots under ``catch_up``.
        """
        ...

    async def preview_next_fires(
        self,
        schedule_id: str,
        *,
        count: int = 5,
        from_iso: str | None = None,
    ) -> list[str]:
        """Preview the next ``count`` fire times for a schedule.

        Returns a list of ISO 8601 UTC strings, in ascending order.
        ``from_iso=None`` starts from "now". Used by the API's
        schedule preview endpoint and by tests; never used in
        production fire paths.
        """
        ...


__all__ = ["ScheduledRunRequest", "Scheduler"]
