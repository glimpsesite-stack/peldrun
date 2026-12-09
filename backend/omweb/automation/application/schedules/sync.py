# backend/omweb/automation/application/schedules/sync.py

"""Best-effort sync of the ``schedules`` table with its owners.

The schedules table has two owners whose state it must reflect:

  1. **The automation's lifecycle status.** When an automation is
     paused or disabled, none of its schedules should fire. When
     it is enabled or resumed, its schedules must fire again.
     Implemented here as ``sync_schedules_for_status_change``.

  2. **The published workflow graph.** Every ``trigger.schedule``
     node in the active version implies exactly one row in the
     schedules table. Adding a trigger on publish creates a row;
     removing one pauses it. Implemented in a follow-up (P0-3b)
     because it requires the workflow_versions graph column,
     which is not yet verified.

Both syncs are invoked from the corresponding primary operation
(``activate._transition``, the publish endpoint) as a best-
effort follow-up. The primary operation succeeds first; the
sync runs second. If the sync fails, the primary operation
stays committed, the failure is logged, and the next publish/
activate cycle retries.

Design notes
------------

1. **No exception escapes.** Every per-schedule transition is
   wrapped in try/except. A broken schedule row must not fail
   an automation status change — the operator's primary intent
   (pause or enable the automation) has already succeeded.

2. **Listing is defensive.** The repository contract for
   listing schedules is not yet finalized. ``_list_for_automation``
   tries the common method names (``list_for_automation``,
   ``list_by_automation``, ``list_schedules_for_automation``)
   and returns ``None`` when none is available. This lets the
   sync land before the repository fully supports listing — a
   single warning points the operator at the missing method.

3. **Resume recomputes next_fire_at.** A resume that reused
   the paused-window ``next_fire_at`` would fire immediately,
   producing a burst of stale runs. We always recompute from
   "now", matching ``create.resume_schedule``'s contract.

4. **Idempotency depends on the repository.** If ``pause`` or
   ``resume`` is not idempotent (raises on already-in-state),
   the exception is logged and the schedule is skipped. No
   corrective action — the operator's next attempt will
   succeed once the repository is fixed.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.schedule_repo import (
    SqlScheduleRepository,
)
from omweb.automation.adapters.scheduler.sqlite_scheduler import (
    SqliteScheduler,
)
from omweb.automation.application.schedules.create import (
    create_schedule,
)
from omweb.automation.domain.automation.entity import Automation
from omweb.automation.domain.automation.status import AutomationStatus
from omweb.automation.domain.triggers.parser import parse_trigger
from omweb.automation.domain.triggers.schedule import (
    ScheduleTrigger,
)
from omweb.automation.shared.errors import ValidationError
from omweb.automation.shared.logging import get_logger


logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


async def sync_schedules_for_status_change(
    *,
    session: AsyncSession,
    automation_id: str,
    target_status: AutomationStatus,
    now_iso: str,
) -> tuple[int, int]:
    """Pause or resume every schedule of ``automation_id``.

    Returns ``(changed, errors)`` — number of successful schedule
    transitions and number of per-schedule failures. A failure is
    logged but never raised.

    Pausing: called when ``target_status`` is PAUSED or DISABLED.
    Resuming: called when ``target_status`` is ENABLED.
    No-op: for any other status (defensive — the state machine
    will not reach here with anything else).
    """
    should_pause = target_status in {
        AutomationStatus.PAUSED,
        AutomationStatus.DISABLED,
    }
    should_resume = target_status is AutomationStatus.ENABLED

    if not (should_pause or should_resume):
        return (0, 0)

    repo = SqlScheduleRepository(session)
    schedules = await _list_for_automation(repo, automation_id)
    if schedules is None:
        # Repo lacks a listing method; already logged by
        # ``_list_for_automation``. Treat as successful no-op so
        # the caller does not warn twice.
        return (0, 0)

    changed = 0
    errors = 0

    for schedule in schedules:
        schedule_id = getattr(schedule, "schedule_id", None)
        if not isinstance(schedule_id, str) or not schedule_id:
            continue

        try:
            if should_pause:
                await repo.pause(schedule_id, now_iso=now_iso)
                changed += 1
            else:  # should_resume
                scheduler = SqliteScheduler(session)
                next_fire = await scheduler.compute_next_fire(
                    schedule_id, after_iso=now_iso
                )
                if next_fire is None:
                    logger.warning(
                        "schedule_sync.no_next_fire",
                        extra={
                            "schedule_id": schedule_id,
                            "automation_id": automation_id,
                        },
                    )
                    errors += 1
                    continue
                await repo.resume(
                    schedule_id,
                    next_fire_at=next_fire,
                    now_iso=now_iso,
                )
                changed += 1
        except Exception as exc:
            errors += 1
            logger.warning(
                "schedule_sync.transition_failed",
                extra={
                    "schedule_id": schedule_id,
                    "automation_id": automation_id,
                    "target_status": target_status.value,
                    "error": str(exc),
                },
            )

    logger.info(
        "schedule_sync.status_change_complete",
        extra={
            "automation_id": automation_id,
            "target_status": target_status.value,
            "changed": changed,
            "errors": errors,
        },
    )
    return (changed, errors)


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------


async def _list_for_automation(
    repo: SqlScheduleRepository,
    automation_id: str,
) -> list[Any] | None:
    """List schedules for an automation, trying common method names.

    Returns ``None`` when no listing method is available. The
    caller treats ``None`` as "sync cannot run" and proceeds
    without error — a single warning is logged here to flag
    the missing method for the operator.
    """
    # ``list_by_automation`` is the confirmed method on
    # ``SqlScheduleRepository`` (see schedule_repo.py). The other
    # names are kept as fallbacks for future-compatible repos.
    for method_name in (
        "list_by_automation",
        "list_for_automation",
        "list_schedules_for_automation",
    ):
        method = getattr(repo, method_name, None)
        if method is None:
            continue

        try:
            result = await method(automation_id)
        except TypeError:
            # Signature mismatch — try keyword form.
            try:
                result = await method(
                    automation_id=automation_id
                )
            except Exception as exc:
                logger.warning(
                    "schedule_sync.list_method_failed",
                    extra={
                        "method": method_name,
                        "error": str(exc),
                    },
                )
                continue
        except Exception as exc:
            logger.warning(
                "schedule_sync.list_method_failed",
                extra={
                    "method": method_name,
                    "error": str(exc),
                },
            )
            continue

        if result is not None:
            return list(result)

    logger.warning(
        "schedule_sync.no_listing_method",
        extra={
            "automation_id": automation_id,
            "hint": (
                "SqlScheduleRepository lacks "
                "list_for_automation(). Automation-status "
                "changes will NOT propagate to schedules until "
                "this method is added."
            ),
        },
    )
    return None


# ---------------------------------------------------------------------------
# Fingerprint helper (P0-3b)
# ---------------------------------------------------------------------------


_FINGERPRINT_METADATA_KEY = "_trigger_fingerprint"
"""Metadata key under which a trigger's fingerprint is stored.

Underscore-prefixed so the UI's metadata display (which hides
keys beginning with an underscore) does not surface internal
bookkeeping to the operator.
"""


def _trigger_fingerprint(raw_trigger: dict[str, Any]) -> str:
    """Stable SHA-256 fingerprint of a raw trigger dict.

    Two triggers are "the same" iff their canonical JSON
    representations are identical — dict key order, whitespace,
    and float formatting do not affect the result. Used to
    match an entry in ``automation.triggers`` against an
    existing ``schedules`` row across re-syncs.

    Truncated to 32 hex chars (128 bits). Collision probability
    at 10^9 distinct triggers is ~10^-19 per pair, negligible
    for a single-tenant deployment.
    """
    canonical = json.dumps(
        raw_trigger, sort_keys=True, ensure_ascii=False, default=str
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


# ---------------------------------------------------------------------------
# P0-3b: sync automation.triggers -> schedules table
# ---------------------------------------------------------------------------


async def sync_schedules_for_automation(
    *,
    session: AsyncSession,
    automation: Automation,
    now_iso: str,
) -> tuple[int, int, int]:
    """Materialize ``automation.triggers`` into ``schedules`` rows.

    Called from the automation create/update use-cases. This is
    the CORRECT location for P0-3b: schedule config lives on
    ``automation.triggers`` (serialized dicts), NOT in the
    workflow graph. Publishing a workflow does not change when
    the automation fires — only edits to
    ``automation.triggers`` do.

    Returns ``(created, resumed, paused)`` counts.

    Matching strategy
    -----------------
    Each schedule-trigger is fingerprinted (SHA-256 of its
    canonical JSON). The fingerprint is stored in
    ``Schedule.metadata[_trigger_fingerprint]`` at creation
    time. On re-sync:

      * trigger with an existing live row (pending or paused):
        no churn, but a paused row is RESUMED when the
        automation is ENABLED;
      * trigger without a live row: a new row is CREATED
        (paused immediately if the automation is not ENABLED);
      * live row whose fingerprint no longer appears in the
        automation's triggers: PAUSED (not deleted — preserves
        fire history and audit trail).

    Legacy schedules (no fingerprint) are IGNORED. They were
    created manually via the /schedules API before P0-3b, so
    ownership is unclear; leaving them alone is the least
    surprising behavior. Cleanup is available via the schedules
    API.

    Soft-deleted automations short-circuit to "pause every
    schedule" and return ``(0, 0, paused_count)``.
    """
    if automation.is_deleted:
        paused_count, _errors = await sync_schedules_for_status_change(
            session=session,
            automation_id=automation.id,
            target_status=AutomationStatus.PAUSED,
            now_iso=now_iso,
        )
        return (0, 0, paused_count)

    # --------------------------------------------------------------
    # 1. Extract schedule triggers from automation.triggers
    # --------------------------------------------------------------
    desired: dict[str, dict[str, Any]] = {}
    for raw_trigger in automation.triggers:
        if not isinstance(raw_trigger, dict):
            continue
        try:
            parsed = parse_trigger(raw_trigger)
        except ValidationError as exc:
            logger.warning(
                "schedule_sync.malformed_trigger",
                extra={
                    "automation_id": automation.id,
                    "error": str(exc),
                },
            )
            continue
        if not isinstance(parsed, ScheduleTrigger):
            continue
        desired[_trigger_fingerprint(raw_trigger)] = raw_trigger

    # --------------------------------------------------------------
    # 2. Load existing schedules and index by fingerprint
    # --------------------------------------------------------------
    repo = SqlScheduleRepository(session)
    schedules = await _list_for_automation(repo, automation.id) or []

    existing_by_fp: dict[str, list[Any]] = {}
    for schedule in schedules:
        metadata = getattr(schedule, "metadata", None) or {}
        fp = (
            metadata.get(_FINGERPRINT_METADATA_KEY)
            if isinstance(metadata, dict)
            else None
        )
        if isinstance(fp, str) and fp:
            existing_by_fp.setdefault(fp, []).append(schedule)

    created = 0
    resumed = 0
    paused = 0
    is_enabled = automation.status is AutomationStatus.ENABLED

    # --------------------------------------------------------------
    # 3. Create missing / resume paused
    # --------------------------------------------------------------
    for fp, raw_trigger in desired.items():
        live = [
            s
            for s in existing_by_fp.get(fp, ())
            if getattr(s, "state", None) in ("pending", "paused")
        ]

        if live:
            # Trigger already materialized. Resume paused rows
            # only when the automation is enabled — otherwise
            # the sync runs on behalf of a paused automation
            # and must leave the schedules as-is.
            if not is_enabled:
                continue
            for sched in live:
                if getattr(sched, "state", None) != "paused":
                    continue
                try:
                    scheduler = SqliteScheduler(session)
                    next_fire = await scheduler.compute_next_fire(
                        sched.schedule_id, after_iso=now_iso
                    )
                    if next_fire is None:
                        continue
                    await repo.resume(
                        sched.schedule_id,
                        next_fire_at=next_fire,
                        now_iso=now_iso,
                    )
                    resumed += 1
                except Exception as exc:
                    logger.warning(
                        "schedule_sync.resume_failed",
                        extra={
                            "automation_id": automation.id,
                            "schedule_id": sched.schedule_id,
                            "error": str(exc),
                        },
                    )
            continue

        # New trigger → create a schedule row. The fingerprint
        # travels through parse_trigger's ``extra`` bucket into
        # ``Schedule.metadata`` (see create_schedule: it passes
        # ``parsed.extra`` straight through as metadata).
        enriched = dict(raw_trigger)
        enriched[_FINGERPRINT_METADATA_KEY] = fp
        try:
            new_sched = await create_schedule(
                session=session,
                automation_id=automation.id,
                trigger=enriched,
                now_iso=now_iso,
            )
        except Exception as exc:
            logger.warning(
                "schedule_sync.create_failed",
                extra={
                    "automation_id": automation.id,
                    "fingerprint": fp,
                    "error": str(exc),
                },
            )
            continue
        created += 1

        # If the automation is not enabled, pause the new row
        # immediately so it does not fire before the operator's
        # intent is reflected by a status change.
        if not is_enabled:
            try:
                await repo.pause(
                    new_sched.schedule_id, now_iso=now_iso
                )
            except Exception as exc:
                logger.warning(
                    "schedule_sync.pause_new_failed",
                    extra={
                        "automation_id": automation.id,
                        "schedule_id": new_sched.schedule_id,
                        "error": str(exc),
                    },
                )

    # --------------------------------------------------------------
    # 4. Pause stale schedules (fingerprint no longer desired)
    # --------------------------------------------------------------
    for schedule in schedules:
        metadata = getattr(schedule, "metadata", None) or {}
        fp = (
            metadata.get(_FINGERPRINT_METADATA_KEY)
            if isinstance(metadata, dict)
            else None
        )
        # Only touch rows we created (they carry a fingerprint)
        # whose trigger has been removed. Manual schedules and
        # legacy rows are left alone.
        if not isinstance(fp, str) or not fp:
            continue
        if fp in desired:
            continue
        if getattr(schedule, "state", None) != "pending":
            continue
        try:
            await repo.pause(
                schedule.schedule_id, now_iso=now_iso
            )
            paused += 1
        except Exception as exc:
            logger.warning(
                "schedule_sync.pause_failed",
                extra={
                    "automation_id": automation.id,
                    "schedule_id": schedule.schedule_id,
                    "error": str(exc),
                },
            )

    logger.info(
        "schedule_sync.automation_sync_complete",
        extra={
            "automation_id": automation.id,
            "triggers": len(desired),
            "created": created,
            "resumed": resumed,
            "paused": paused,
        },
    )
    return (created, resumed, paused)


__all__ = [
    "sync_schedules_for_automation",
    "sync_schedules_for_status_change",
]
