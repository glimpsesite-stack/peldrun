# backend/omweb/automation/application/triggers/replay.py

"""Use case: replay an inbox event (Phase 11, "Event Replay").

Two modes, because "replay" means two different things to two
different operators:

``requeue`` (default, safe)
    Put the event back to ``pending`` so the inbox worker dispatches
    it again. Run creation is idempotent on
    ``run_key(automation_id, event.id)``, so re-dispatching NEVER
    duplicates a run -- the existing run is returned by
    ``create_run``'s fast path. Use this after fixing the cause of a
    failure (connector back online, subscription corrected).

``rerun`` (explicit, new work)
    Leave the original event untouched and create a NEW run per
    matching subscription, under an idempotency key scoped by a
    caller-supplied ``replay_key``. Use this when the first run
    genuinely completed but the operator wants the work redone
    (e.g. the knowledge base was corrected and the report must be
    regenerated).

Why the modes are separate rather than a boolean flag: the safe
mode is retry semantics, the explicit mode creates side effects
that cost money (model tokens, outbound messages). Collapsing them
into one endpoint with a default would make the expensive behaviour
one typo away.

Transaction ownership
---------------------

This use case does NOT commit. The API endpoint opens a session,
calls this function, and commits. Rerun mode calls ``create_run``
per subscription; ``create_run`` commits its own run + queue rows
(see its module docstring), which is intentional -- a partially
created fan-out is preferable to a silently dropped replay, and
each individual run is idempotent on its own key.

Correlation
-----------

Both modes report ``correlation_id = event_correlation_id(event.id)``.
Requeue mode keeps the original correlation (same external cause);
rerun mode keeps the event anchor too, because the operator's
intent is "this event again" -- the new runs differ by their
idempotency keys, which carry the ``replay_key``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from omweb.automation.application.runs.create import create_run
from omweb.automation.domain.automation.status import AutomationStatus
from omweb.automation.ports.automation_repository import (
    AutomationRepository,
)
from omweb.automation.ports.event_intake import (
    EventIntakePort,
    InboxEvent,
)
from omweb.automation.ports.queue import DurableQueue
from omweb.automation.ports.run_repository import RunRepository
from omweb.automation.shared.correlation import event_correlation_id
from omweb.automation.shared.errors import (
    NotFoundError,
    ValidationError,
)
from omweb.automation.shared.idempotency import run_key
from omweb.automation.shared.logging import get_logger


logger = get_logger(__name__)


#: Replay modes. See the module docstring for the semantics.
ReplayMode = Literal["requeue", "rerun"]

#: Statuses that may be replayed. ``processing`` is rejected by the
#: repository (a worker holds the lease); ``pending`` is a no-op.
_REPLAYABLE_STATUSES: frozenset[str] = frozenset(
    {"pending", "done", "dead"}
)


@dataclass(frozen=True, slots=True)
class ReplayResult:
    """Outcome of ``replay_event``.

    Attributes:
        event_id: The replayed event.
        mode: Which replay mode ran.
        correlation_id: Cross-artifact anchor (``evt:<event id>``).
        requeued: True when the event went back to ``pending``.
        run_ids: Runs created (rerun mode) or reused (requeue mode
            does not touch runs -- the inbox worker creates them).
        skipped_automation_ids: Subscriptions whose automation is
            paused / disabled / missing. Populated in rerun mode
            only; requeue mode delegates the same decision to
            ``dispatch_inbound_event``.
    """

    event_id: str
    mode: ReplayMode
    correlation_id: str
    requeued: bool
    run_ids: tuple[str, ...]
    skipped_automation_ids: tuple[str, ...]


async def replay_event(
    *,
    event_id: str,
    mode: ReplayMode = "requeue",
    replay_key: str | None = None,
    event_port: EventIntakePort,
    automation_repo: AutomationRepository,
    run_repo: RunRepository,
    queue: DurableQueue,
    now_iso: str,
    reset_attempts: bool = True,
) -> ReplayResult:
    """Replay one inbox event.

    Args:
        event_id: The ``inbox_events.id`` to replay.
        mode: ``"requeue"`` (default) or ``"rerun"``.
        replay_key: Required for ``rerun`` mode. A caller-supplied
            stable token (an operator-supplied nonce, or a request
            id) that scopes the new idempotency keys. Two calls
            with the same key produce one run per subscription;
            two calls with different keys produce two runs.
        event_port: Bound ``EventIntakePort``.
        automation_repo: Used to look up each subscription's
            automation in rerun mode.
        run_repo: Forwarded to ``create_run``.
        queue: Forwarded to ``create_run``.
        now_iso: ISO 8601 UTC timestamp.
        reset_attempts: Requeue mode only -- restart the retry
            budget when the event becomes ``pending`` again.

    Returns:
        ``ReplayResult``.

    Raises:
        ValidationError: unknown mode, or rerun without a
            ``replay_key``.
        NotFoundError: no such event.
        ConcurrencyError: the event is currently leased.
    """
    if mode not in ("requeue", "rerun"):
        raise ValidationError(
            f"Unknown replay mode {mode!r}.",
            extra={"mode": mode, "valid": ["requeue", "rerun"]},
        )

    event = await event_port.get_event(event_id)
    if event is None:
        raise NotFoundError(
            f"Event {event_id!r} not found.",
            extra={"event_id": event_id},
        )

    correlation_id = event_correlation_id(event.id)

    if mode == "requeue":
        return await _replay_requeue(
            event=event,
            event_port=event_port,
            correlation_id=correlation_id,
            now_iso=now_iso,
            reset_attempts=reset_attempts,
        )

    return await _replay_rerun(
        event=event,
        replay_key=replay_key,
        event_port=event_port,
        automation_repo=automation_repo,
        run_repo=run_repo,
        queue=queue,
        correlation_id=correlation_id,
        now_iso=now_iso,
    )


# ---------------------------------------------------------------------------
# Mode implementations
# ---------------------------------------------------------------------------


async def _replay_requeue(
    *,
    event: InboxEvent,
    event_port: EventIntakePort,
    correlation_id: str,
    now_iso: str,
    reset_attempts: bool,
) -> ReplayResult:
    """Put the event back in the queue; the inbox worker re-dispatches."""
    if event.status not in _REPLAYABLE_STATUSES:
        # Only reachable for "processing" -- the repo raises for a
        # lost race too, this is the cheap pre-check.
        raise ValidationError(
            f"Event in status {event.status!r} cannot be requeued.",
            extra={
                "event_id": event.id,
                "status": event.status,
                "valid": sorted(_REPLAYABLE_STATUSES),
            },
        )

    requeued = await event_port.requeue(
        event_id=event.id,
        now_iso=now_iso,
        reset_attempts=reset_attempts,
    )

    logger.info(
        "event_replay.requeued",
        extra={
            "event_id": event.id,
            "correlation_id": correlation_id,
            "previous_status": event.status,
            "reset_attempts": reset_attempts,
        },
    )

    return ReplayResult(
        event_id=requeued.id,
        mode="requeue",
        correlation_id=correlation_id,
        requeued=True,
        run_ids=(),
        skipped_automation_ids=(),
    )


async def _replay_rerun(
    *,
    event: InboxEvent,
    replay_key: str | None,
    event_port: EventIntakePort,
    automation_repo: AutomationRepository,
    run_repo: RunRepository,
    queue: DurableQueue,
    correlation_id: str,
    now_iso: str,
) -> ReplayResult:
    """Create fresh runs for every matching subscription."""
    if not replay_key or not replay_key.strip():
        raise ValidationError(
            "rerun mode requires a non-empty replay_key.",
            extra={"event_id": event.id},
        )
    key_token = replay_key.strip()

    subscriptions = await event_port.find_subscriptions(
        event_type=event.event_type,
        connection_id=event.connection_id,
    )

    run_ids: list[str] = []
    skipped: list[str] = []

    for sub in subscriptions:
        automation = await automation_repo.get(sub.automation_id)
        if automation is None:
            skipped.append(sub.automation_id)
            continue
        if not _automation_can_run(automation):
            skipped.append(sub.automation_id)
            continue

        # Scope the key with the replay token: the first dispatch
        # used ``run_key(automation_id, event.id)``; a rerun must
        # not collide with it.
        idempotency_key = run_key(
            sub.automation_id,
            f"{event.id}#replay:{key_token}",
        )

        run = await create_run(
            automation_id=sub.automation_id,
            workflow_version=automation.workflow_version,
            trigger_kind="event",
            idempotency_key=idempotency_key,
            trigger_event_id=event.id,
            input_payload=event.payload,
            now_iso=now_iso,
            run_repo=run_repo,
            queue=queue,
            project_id=sub.project_id,
        )
        run_ids.append(run.id)

    logger.info(
        "event_replay.rerun",
        extra={
            "event_id": event.id,
            "correlation_id": correlation_id,
            "replay_key": key_token,
            "runs_created": len(run_ids),
            "skipped": len(skipped),
        },
    )

    return ReplayResult(
        event_id=event.id,
        mode="rerun",
        correlation_id=correlation_id,
        requeued=False,
        run_ids=tuple(run_ids),
        skipped_automation_ids=tuple(skipped),
    )


def _automation_can_run(automation: object) -> bool:
    """True when the automation's status allows a new run.

    Mirrors ``dispatch_inbound_event``'s gate exactly: paused /
    disabled automations are skipped, never failed. Kept local so
    the two paths are read side by side, but expressed with the
    same predicate (``status is AutomationStatus.ENABLED``) so a
    future change to the dispatch gate has one obvious twin.
    """
    return getattr(automation, "status", None) is AutomationStatus.ENABLED


__all__ = [
    "ReplayMode",
    "ReplayResult",
    "replay_event",
]
