# backend/omweb/automation/application/triggers/intake.py

"""Intake use case: turn due schedules into Runs.

One function, three responsibilities:

    1. Ask the scheduler for the schedules due "now".
    2. For each, decide how many runs to create (misfire policy).
    3. Either complete the fire (advancing next_fire_at) or release
       the claim on failure.

Design notes
------------

1. **The use case owns misfire policy.**

   The scheduler adapter returns one ``ScheduledRunRequest`` per
   claimed schedule; the intake decides whether to backfill missed
   slots (``catch_up``), skip them (``skip``), or fire exactly one
   catch-up run (``run_once``). Keeping policy out of the adapter
   keeps the SQL simple and the policy independently testable.

2. **Idempotency across retries.**

   ``create_run`` is called with the deterministic
   ``request.idempotency_key``. If the intake is retried for the
   same claim, ``create_run`` returns the existing run rather than
   creating a duplicate. This makes the whole pipeline
   effectively-once for schedule fires.

3. **Paused or deleted automations stop the schedule.**

   If the automation was soft-deleted or transitioned to a
   non-ENABLED status since the last fire, the intake calls
   ``complete_fire(next_fire_at=None)`` which moves the schedule
   to ``completed``. This is preferable to firing a run for a
   paused automation (which would either fail or execute
   unexpectedly) or to releasing the claim (which would retry
   indefinitely).

4. **Failure -> release claim.**

   Any exception during run creation (DB error, validation error)
   releases the claim so the next scheduler pass retries the same
   slot. The scheduler's own retry policy is implicit: it keeps
   returning the schedule as due until the intake succeeds.

5. **Clock injection.**

   ``now_iso`` is a required parameter, not read from the clock
   internally. Tests pass a fixed timestamp; production passes
   ``SystemClock().now_iso()``. This is the same rule as Phase 4.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from omweb.automation.application.runs.create import create_run
from omweb.automation.domain.automation.status import (
    AutomationStatus,
    RunStatus,
)
from omweb.automation.domain.execution.run import Run
from omweb.automation.ports.automation_repository import (
    AutomationRepository,
)
from omweb.automation.ports.queue import DurableQueue
from omweb.automation.ports.run_repository import RunRepository
from omweb.automation.ports.scheduler import (
    ScheduledRunRequest,
    Scheduler,
)
from omweb.automation.shared.errors import ExecutionError


logger = logging.getLogger("omweb.automation.triggers.intake")


# ---------------------------------------------------------------------------
# Result container
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class IntakeResult:
    """Summary of one intake pass.

    Attributes:
        claimed: Number of schedules claimed.
        fired: Number of runs actually created (may exceed ``claimed``
            under ``catch_up``).
        skipped: Number of schedules that were claimed but not fired
            (paused / deleted automation, or one-shot already past).
        run_ids: The IDs of every run created in this pass.
        errors: ``(schedule_id, message)`` pairs for schedules whose
            fire failed and were released back to pending.
    """

    claimed: int
    fired: int
    skipped: int
    run_ids: tuple[str, ...]
    errors: tuple[tuple[str, str], ...]


# ---------------------------------------------------------------------------
# Concurrency (overlap) policy -- P1-3
# ---------------------------------------------------------------------------


_CONCURRENCY_DEFAULT_MODE = "queue"


def _resolve_concurrency_mode(automation) -> str:
    """Return the effective overlap policy for ``automation``.

    Reads ``automation.concurrency`` (free-form dict, populated
    by the create/update use cases from the API's ``concurrency``
    field). Accepted keys, in priority order:

      1. ``on_overlap`` -- primary key.
      2. ``mode``       -- alias for compact JSON.

    Recognized values (case-insensitive, trimmed):

      * ``"skip"``     -- do NOT create a run when the automation
                        already has an active run (PENDING /
                        RUNNING / WAITING_APPROVAL). Advance the
                        schedule's ``next_fire_at`` to the next
                        slot so the scheduler does not busy-loop.
      * ``"queue"``    -- current behavior: create a run
                        regardless (multiple runs may overlap).
      * ``"cancel_previous"`` -- NOT IMPLEMENTED. Logged and
                        treated as ``"queue"`` so behavior does
                        not regress on a config we cannot honor.

    Defaults to ``"queue"`` when the field is missing, ``None``,
    not a dict, or carries an unrecognized value. The default
    is chosen so that existing automations (which have
    ``concurrency == {}``) keep their current behavior.
    """
    raw = getattr(automation, "concurrency", None)
    if not isinstance(raw, dict):
        return _CONCURRENCY_DEFAULT_MODE
    mode = raw.get("on_overlap") or raw.get("mode")
    if not isinstance(mode, str):
        return _CONCURRENCY_DEFAULT_MODE
    mode = mode.strip().lower()
    if not mode:
        return _CONCURRENCY_DEFAULT_MODE
    if mode in ("skip", "queue"):
        return mode
    if mode in ("cancel_previous", "cancel_old", "replace"):
        logger.warning(
            "intake.concurrency_mode_unsupported",
            extra={
                "automation_id": getattr(automation, "id", "?"),
                "mode": mode,
                "fallback": "queue",
            },
        )
        return _CONCURRENCY_DEFAULT_MODE
    logger.warning(
        "intake.concurrency_mode_unknown",
        extra={
            "automation_id": getattr(automation, "id", "?"),
            "mode": mode,
            "fallback": "queue",
        },
    )
    return _CONCURRENCY_DEFAULT_MODE


async def _has_active_run_in_db(
    *,
    run_repo: RunRepository,
    automation_id: str,
) -> bool:
    """Return True if ``automation_id`` has a non-terminal run.

    Uses the CONFIRMED ``RunRepository.list_by_automation`` method
    (see ``ports/run_repository.py``). For each active status we
    issue one `limit=1` query — existence is enough, no need to
    count. On a typical installation with an index on
    ``(automation_id, status)``, each query is sub-millisecond.

    Active statuses (all four block a "skip" fire):

      * PENDING           — queued, not started
      * RUNNING           — in-flight
      * WAITING_APPROVAL  — paused for human decision (P1-1)
      * WAITING_DELAY     — paused on a ``delay`` node

    Terminal statuses (SUCCEEDED / FAILED / CANCELLED) do NOT
    block — a completed run does not prevent the schedule from
    firing again on its next slot.

    Failure handling: any per-status query error is logged at
    WARNING and the loop continues. If ALL queries fail, we
    return ``False`` — matching the runtime default of "queue"
    so a broken query does not silently suppress runs. The
    upstream ``_resolve_concurrency_mode`` gate is what makes
    this safe: ``"queue"`` mode never calls this function at
    all, so a broken query only affects automations that
    explicitly opted into ``"skip"``.
    """
    active_statuses = (
        RunStatus.PENDING,
        RunStatus.RUNNING,
        RunStatus.WAITING_APPROVAL,
        RunStatus.WAITING_DELAY,
    )
    for status in active_statuses:
        try:
            runs = await run_repo.list_by_automation(
                automation_id,
                status=status,
                limit=1,
            )
        except Exception as exc:
            logger.warning(
                "intake.active_run_query_failed",
                extra={
                    "automation_id": automation_id,
                    "status": status.value,
                    "error": str(exc),
                },
            )
            continue
        if runs:
            return True
    return False


# ---------------------------------------------------------------------------
# Use case
# ---------------------------------------------------------------------------


async def dispatch_due_schedules(
    *,
    scheduler: Scheduler,
    automation_repo: AutomationRepository,
    run_repo: RunRepository,
    queue: DurableQueue,
    now_iso: str,
    max_count: int = 10,
) -> IntakeResult:
    """Claim and fire all currently-due schedules.

    Args:
        scheduler: The scheduler adapter.
        automation_repo: Used to look up each automation's current
            status and workflow version. A schedule fires the
            CURRENT version, not a snapshot -- see plan §4.4 rule 7.
        run_repo: Forwarded to ``create_run``.
        queue: Forwarded to ``create_run``.
        now_iso: The current time (ISO 8601 UTC).
        max_count: Upper bound on schedules claimed per pass.

    Returns:
        An ``IntakeResult`` summarising what happened.
    """
    requests = await scheduler.claim_due_schedules(
        now_iso, max_count=max_count
    )
    if not requests:
        return IntakeResult(
            claimed=0,
            fired=0,
            skipped=0,
            run_ids=(),
            errors=(),
        )

    created_run_ids: list[str] = []
    skipped = 0
    errors: list[tuple[str, str]] = []

    # Tracks automations that fired in THIS pass. Prevents two
    # schedules for the SAME automation from both firing when
    # the policy is "skip" -- the first one creates a run, the
    # second sees the newly-created run through this set
    # before it would see it in the DB (the run is still
    # PENDING and uncommitted within the pass).
    fired_automation_ids: set[str] = set()

    for request in requests:
        try:
            outcome = await _process_one(
                request=request,
                scheduler=scheduler,
                automation_repo=automation_repo,
                run_repo=run_repo,
                queue=queue,
                now_iso=now_iso,
                fired_automation_ids=fired_automation_ids,
            )
        except Exception as exc:
            logger.exception(
                "intake.fire_failed",
                extra={
                    "schedule_id": request.schedule_id,
                    "automation_id": request.automation_id,
                    "error": str(exc),
                },
            )
            errors.append((request.schedule_id, str(exc)))
            # Release the claim so the next pass retries.
            await scheduler.release_claim(
                request, now_iso=now_iso
            )
            continue

        if outcome is None:
            skipped += 1
        else:
            created_run_ids.extend(outcome)
            fired_automation_ids.add(request.automation_id)

    return IntakeResult(
        claimed=len(requests),
        fired=len(created_run_ids),
        skipped=skipped,
        run_ids=tuple(created_run_ids),
        errors=tuple(errors),
    )


# ---------------------------------------------------------------------------
# Per-request logic
# ---------------------------------------------------------------------------


async def _process_one(
    *,
    request: ScheduledRunRequest,
    scheduler: Scheduler,
    automation_repo: AutomationRepository,
    run_repo: RunRepository,
    queue: DurableQueue,
    now_iso: str,
    fired_automation_ids: set[str] | None = None,
) -> list[str] | None:
    """Process one claimed schedule.

    Returns the list of created run IDs, or ``None`` if the
    schedule was intentionally skipped (automation paused or
    deleted). Raises on unexpected errors -- the caller releases
    the claim and records the error.
    """
    automation = await automation_repo.get(request.automation_id)
    if automation is None:
        logger.info(
            "intake.skip_missing_automation",
            extra={
                "schedule_id": request.schedule_id,
                "automation_id": request.automation_id,
            },
        )
        await scheduler.complete_fire(
            request, next_fire_at=None, now_iso=now_iso
        )
        return None

    if automation.status is not AutomationStatus.ENABLED:
        logger.info(
            "intake.skip_disabled_automation",
            extra={
                "schedule_id": request.schedule_id,
                "automation_id": request.automation_id,
                "status": automation.status.value,
            },
        )
        await scheduler.complete_fire(
            request, next_fire_at=None, now_iso=now_iso
        )
        return None

    # P1-3: overlap / concurrency gate. When the automation's
    # ``concurrency.on_overlap`` (or legacy ``concurrency.mode``)
    # is ``"skip"`` and either:
    #
    #   * a previous schedule in THIS pass already fired a run
    #     for the same automation (see ``fired_automation_ids``),
    #   * or the DB reports a non-terminal run for the
    #     automation (PENDING / RUNNING / WAITING_APPROVAL),
    #
    # do NOT create a run. Instead, advance the schedule to
    # its next slot -- the SAME "advance one slot" behavior
    # the ``run_once`` misfire policy already implements. This
    # prevents busy-loop while keeping the schedule's cadence
    # intact once the in-flight run completes.
    #
    # Note: ``"queue"`` (default) short-circuits this entire
    # block, so automations that have not opted in see byte-
    # identical behavior.
    _concurrency_mode = _resolve_concurrency_mode(automation)
    if _concurrency_mode == "skip":
        _should_skip = False
        _skip_reason = ""
        if (
            fired_automation_ids is not None
            and request.automation_id in fired_automation_ids
        ):
            _should_skip = True
            _skip_reason = "fired_earlier_in_same_pass"
        else:
            _has_active = await _has_active_run_in_db(
                run_repo=run_repo,
                automation_id=request.automation_id,
            )
            if _has_active:
                _should_skip = True
                _skip_reason = "active_run_in_db"

        if _should_skip:
            logger.info(
                "intake.skip_for_overlap",
                extra={
                    "schedule_id": request.schedule_id,
                    "automation_id": request.automation_id,
                    "reason": _skip_reason,
                    "scheduled_for": request.scheduled_for,
                },
            )
            # Advance past the skipped slot without firing.
            next_fire = await scheduler.compute_next_fire(
                request.schedule_id,
                after_iso=request.scheduled_for,
            )
            await scheduler.complete_fire(
                request,
                next_fire_at=next_fire,
                now_iso=now_iso,
            )
            return None

    policy = request.misfire_policy
    if policy == "skip":
        return await _fire_skip(
            request=request,
            scheduler=scheduler,
            automation=automation,
            run_repo=run_repo,
            queue=queue,
            now_iso=now_iso,
        )
    if policy == "run_once":
        return await _fire_run_once(
            request=request,
            scheduler=scheduler,
            automation=automation,
            run_repo=run_repo,
            queue=queue,
            now_iso=now_iso,
        )
    if policy == "catch_up":
        return await _fire_catch_up(
            request=request,
            scheduler=scheduler,
            automation=automation,
            run_repo=run_repo,
            queue=queue,
            now_iso=now_iso,
        )

    raise ExecutionError(
        f"Unknown misfire policy {policy!r} for schedule "
        f"{request.schedule_id!r}.",
        extra={
            "schedule_id": request.schedule_id,
            "policy": policy,
        },
    )


async def _fire_skip(
    *,
    request: ScheduledRunRequest,
    scheduler: Scheduler,
    automation,
    run_repo: RunRepository,
    queue: DurableQueue,
    now_iso: str,
) -> list[str]:
    """Skip missed slots: fire one run for the original slot, then
    advance ``next_fire_at`` to the first slot AFTER now."""
    run = await _create_one_run(
        request=request,
        automation=automation,
        run_repo=run_repo,
        queue=queue,
        now_iso=now_iso,
    )
    # Advance past every missed slot up to now.
    next_fire = await _advance_past_now(
        scheduler=scheduler,
        schedule_id=request.schedule_id,
        start_after=request.scheduled_for,
        now_iso=now_iso,
    )
    await scheduler.complete_fire(
        request, next_fire_at=next_fire, now_iso=now_iso
    )
    return [run.id]


async def _fire_run_once(
    *,
    request: ScheduledRunRequest,
    scheduler: Scheduler,
    automation,
    run_repo: RunRepository,
    queue: DurableQueue,
    now_iso: str,
) -> list[str]:
    """Fire one catch-up run, then advance one slot from the
    original scheduled_for (not from now)."""
    run = await _create_one_run(
        request=request,
        automation=automation,
        run_repo=run_repo,
        queue=queue,
        now_iso=now_iso,
    )
    next_fire = await scheduler.compute_next_fire(
        request.schedule_id, after_iso=request.scheduled_for
    )
    await scheduler.complete_fire(
        request, next_fire_at=next_fire, now_iso=now_iso
    )
    return [run.id]


async def _fire_catch_up(
    *,
    request: ScheduledRunRequest,
    scheduler: Scheduler,
    automation,
    run_repo: RunRepository,
    queue: DurableQueue,
    now_iso: str,
) -> list[str]:
    """Backfill every missed slot up to ``max_catch_up``."""
    run_ids: list[str] = []
    slot = request.scheduled_for
    limit = max(1, request.max_catch_up)
    for i in range(limit):
        # The idempotency key must vary per slot.
        slot_request = ScheduledRunRequest(
            schedule_id=request.schedule_id,
            automation_id=request.automation_id,
            scheduled_for=slot,
            idempotency_key=(
                f"sched:{request.schedule_id}:{slot}"
            ),
            misfire_policy=request.misfire_policy,
            max_catch_up=request.max_catch_up,
        )
        run = await _create_one_run(
            request=slot_request,
            automation=automation,
            run_repo=run_repo,
            queue=queue,
            now_iso=now_iso,
        )
        run_ids.append(run.id)

        next_slot = await scheduler.compute_next_fire(
            request.schedule_id, after_iso=slot
        )
        if next_slot is None:
            # One-shot or impossible cron -- done.
            await scheduler.complete_fire(
                request, next_fire_at=None, now_iso=now_iso
            )
            return run_ids
        if next_slot > now_iso:
            # Caught up.
            await scheduler.complete_fire(
                request,
                next_fire_at=next_slot,
                now_iso=now_iso,
            )
            return run_ids
        slot = next_slot

    # Hit the cap before catching up; leave the schedule at the
    # next missed slot so the next intake pass continues.
    await scheduler.complete_fire(
        request, next_fire_at=slot, now_iso=now_iso
    )
    return run_ids


async def _create_one_run(
    *,
    request: ScheduledRunRequest,
    automation,
    run_repo: RunRepository,
    queue: DurableQueue,
    now_iso: str,
) -> Run:
    """Create a single run for the given request."""
    return await create_run(
        automation_id=request.automation_id,
        workflow_version=automation.workflow_version,
        trigger_kind="schedule",
        idempotency_key=request.idempotency_key,
        scheduled_for=request.scheduled_for,
        now_iso=now_iso,
        run_repo=run_repo,
        queue=queue,
    )


async def _advance_past_now(
    *,
    scheduler: Scheduler,
    schedule_id: str,
    start_after: str,
    now_iso: str,
) -> str | None:
    """Advance a schedule past ``now_iso`` (skip policy helper)."""
    cursor = start_after
    # Bounded loop: at most 1000 hops. Realistic schedules catch up
    # in a handful of iterations.
    for _ in range(1000):
        nxt = await scheduler.compute_next_fire(
            schedule_id, after_iso=cursor
        )
        if nxt is None:
            return None
        if nxt > now_iso:
            return nxt
        cursor = nxt
    raise ExecutionError(
        f"Cron schedule {schedule_id!r} did not advance past now "
        f"within 1000 iterations.",
        extra={"schedule_id": schedule_id},
    )


__all__ = ["IntakeResult", "dispatch_due_schedules"]
