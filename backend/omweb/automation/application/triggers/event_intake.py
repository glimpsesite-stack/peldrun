# backend/omweb/automation/application/triggers/event_intake.py

"""Event intake use cases: ingest + dispatch.

Two functions, two responsibilities:

  * ``ingest_inbound_message`` -- store a normalized ``InboundMessage``
                                  as an ``inbox_events`` row. Called by
                                  the channel-fetch worker (Phase 14)
                                  after ``ChannelPort.fetch_inbound``.

  * ``dispatch_inbound_event``  -- turn one claimed ``inbox_events``
                                  row into zero or more Runs. Called
                                  by ``InboxWorker`` after
                                  ``EventIntakePort.claim_next``.

The split reflects the durable-inbox pattern: ingestion is a
simple write; dispatch is a fan-out that may fail and need
retry. Keeping them separate means a failed dispatch does not
prevent the next message from being ingested.

Design notes:

1. **Ingestion is idempotent by DB constraint.**

   ``UNIQUE(connection_id, external_event_id)`` guarantees a
   channel that redelivers the same message does not create two
   inbox rows -- and therefore does not create two runs. The
   caller sees ``was_created=False`` and can decide whether to
   log or ignore.

2. **Dispatch fans out per subscription.**

   Each matching subscription creates ONE run. Multiple
   subscriptions for the same (event, automation) pair are
   rejected by the subscriptions table's UNIQUE constraint, but
   two different automations subscribing to the same event get
   two independent runs. Idempotency is per-run
   (``run_key(automation_id, event.id)``), so re-dispatching
   the same event is safe -- ``create_run`` returns the existing
   run.

3. **Paused / deleted automations are skipped silently.**

   A subscription pointing to a disabled automation is
   effectively dead. Skipping it (rather than failing) lets
   other subscriptions proceed. The audit trail already exists:
   the subscription row itself is the evidence the automation
   was wired; whether it fires depends on the automation's
   status.

4. **The event's ``input_payload`` for each run is the event
   payload.**

   The workflow step that processes a message reads
   ``run.input_payload["content"]``, ``run.input_payload[
   "sender_external_id"]``, etc. Storing the full payload on the
   run makes the run self-contained for audit; a future
   optimization could store just an event reference, but that
   trades audit clarity for storage.

5. **Complete on success, fail on error.**

   ``dispatch_inbound_event`` performs the state transition
   itself (via ``event_port.complete`` or ``event_port.fail``),
   matching the pattern of ``dispatch_due_schedules``. The
   worker's only jobs are: claim, call dispatch, loop. This
   keeps the state machine centralized in the use case.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from omweb.automation.application.runs.create import create_run
from omweb.automation.domain.automation.status import AutomationStatus
from omweb.automation.domain.execution.run import Run
from omweb.automation.ports.automation_repository import (
    AutomationRepository,
)
from omweb.automation.ports.channel import InboundMessage
from omweb.automation.ports.event_intake import (
    EventIntakePort,
    InboxEvent,
)
from omweb.automation.ports.queue import DurableQueue
from omweb.automation.ports.run_repository import RunRepository
from omweb.automation.shared.errors import ValidationError
from omweb.automation.shared.idempotency import run_key


logger = logging.getLogger(
    "omweb.automation.triggers.event_intake"
)


# ---------------------------------------------------------------------------
# Result DTOs
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class IngestResult:
    """Result of ``ingest_inbound_message``."""

    event: InboxEvent
    was_created: bool


@dataclass(frozen=True, slots=True)
class DispatchResult:
    """Result of ``dispatch_inbound_event``.

    Attributes:
        event_id: The dispatched event.
        run_ids: IDs of every run created (or reused).
        skipped_automation_ids: Automations that matched a
            subscription but were paused / disabled / deleted.
    """

    event_id: str
    run_ids: tuple[str, ...]
    skipped_automation_ids: tuple[str, ...]


# ---------------------------------------------------------------------------
# Ingest
# ---------------------------------------------------------------------------


async def ingest_inbound_message(
    *,
    project_id: str,
    connection_id: str,
    inbound: InboundMessage,
    event_port: EventIntakePort,
    now_iso: str,
) -> IngestResult:
    """Store a normalized ``InboundMessage`` as an inbox event.

    Args:
        project_id: The project the message belongs to. Kept on
            the result for logging; the inbox_events table does
            not carry a project_id (connection_id resolves it
            via ``connections.project_id``).
        connection_id: The connection the message arrived
            through. Must reference a real ``connections.id``
            (FK enforced at DB level).
        inbound: The normalized message from the channel adapter.
        event_port: Bound ``EventIntakePort``.
        now_iso: ISO 8601 UTC timestamp.

    Returns:
        ``IngestResult`` with the persisted event and the
        ``was_created`` flag (False when a duplicate was seen).

    Raises:
        ValueError: on empty ``project_id`` or ``connection_id``.
        ValidationError: on an inbound message missing required
            fields (missing ``external_message_id`` -- dedup key).
    """
    if not project_id or not project_id.strip():
        raise ValueError("project_id must be non-empty.")
    if not connection_id or not connection_id.strip():
        raise ValueError("connection_id must be non-empty.")
    if not inbound.external_message_id:
        raise ValidationError(
            "inbound.external_message_id must be non-empty -- "
            "it is the deduplication key.",
            extra={"channel_kind": inbound.channel_kind},
        )

    # Serialize the InboundMessage to a JSON-safe payload. The
    # workflow step that processes this event reconstructs the
    # message from this dict -- so include every observable
    # field the step might need.
    payload = {
        "channel_kind": inbound.channel_kind,
        "external_message_id": inbound.external_message_id,
        "sender_external_id": inbound.sender_external_id,
        "sender_display_name": inbound.sender_display_name,
        "content": inbound.content,
        "received_at": inbound.received_at,
        "attachments": [
            {
                "filename": a.filename,
                "mime_type": a.mime_type,
                "size_bytes": int(a.size_bytes),
                "storage_ref": a.storage_ref,
            }
            for a in inbound.attachments
        ],
        "reply_to_external_id": inbound.reply_to_external_id,
        "thread_key": inbound.thread_key,
        "raw_payload": dict(inbound.raw_payload or {}),
    }

    # ``event_type`` is derived from the channel kind. A future
    # Phase (14) may refine this to include more specific types
    # (e.g., ``"message.command"`` vs ``"message.text"``).
    event_type = f"{inbound.channel_kind}.message.received"

    event, was_created = await event_port.add_event(
        connection_id=connection_id,
        external_event_id=inbound.external_message_id,
        event_type=event_type,
        payload=payload,
        now_iso=now_iso,
    )

    if was_created:
        logger.info(
            "event_intake.ingested",
            extra={
                "event_id": event.id,
                "connection_id": connection_id,
                "event_type": event_type,
                "project_id": project_id,
            },
        )
    else:
        logger.info(
            "event_intake.duplicate_delivery",
            extra={
                "event_id": event.id,
                "connection_id": connection_id,
                "external_event_id": inbound.external_message_id,
            },
        )

    return IngestResult(event=event, was_created=was_created)


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------


async def dispatch_inbound_event(
    *,
    event: InboxEvent,
    worker_id: str,
    event_port: EventIntakePort,
    automation_repo: AutomationRepository,
    run_repo: RunRepository,
    queue: DurableQueue,
    now_iso: str,
    retry_after_seconds: int = 30,
) -> DispatchResult:
    """Fan a claimed event out to every matching subscription.

    Args:
        event: The claimed ``InboxEvent`` (status
            ``processing``, lease held by ``worker_id``).
        worker_id: The worker's id -- passed through so
            ``event_port.complete`` / ``fail`` can prove lease
            ownership.
        event_port: Bound ``EventIntakePort``.
        automation_repo: Used to look up each subscription's
            automation. A subscription for a disabled automation
            is skipped, not failed.
        run_repo: Forwarded to ``create_run``.
        queue: Forwarded to ``create_run``.
        now_iso: ISO 8601 UTC timestamp.
        retry_after_seconds: Backoff for the failed attempt.

    Returns:
        ``DispatchResult`` with the run ids and skipped ids.

    Raises:
        Any exception raised by the steps above is re-raised
        AFTER the event has been marked as failed. The worker's
        outer try/except logs it; the event's ``attempt`` is
        already incremented, so retry semantics are preserved.
    """
    try:
        subscriptions = await event_port.find_subscriptions(
            event_type=event.event_type,
            connection_id=event.connection_id,
        )

        run_ids: list[str] = []
        skipped: list[str] = []

        for sub in subscriptions:
            automation = await automation_repo.get(
                sub.automation_id
            )
            if automation is None:
                skipped.append(sub.automation_id)
                logger.info(
                    "event_intake.skip_missing_automation",
                    extra={
                        "event_id": event.id,
                        "automation_id": sub.automation_id,
                    },
                )
                continue

            if automation.status is not AutomationStatus.ENABLED:
                skipped.append(sub.automation_id)
                logger.info(
                    "event_intake.skip_disabled_automation",
                    extra={
                        "event_id": event.id,
                        "automation_id": sub.automation_id,
                        "status": automation.status.value,
                    },
                )
                continue

            idem = run_key(sub.automation_id, event.id)
            run = await create_run(
                automation_id=sub.automation_id,
                workflow_version=automation.workflow_version,
                trigger_kind="event",
                idempotency_key=idem,
                trigger_event_id=event.id,
                input_payload=event.payload,
                now_iso=now_iso,
                run_repo=run_repo,
                queue=queue,
                project_id=sub.project_id,
            )
            run_ids.append(run.id)

        await event_port.complete(
            event_id=event.id,
            worker_id=worker_id,
            now_iso=now_iso,
        )

        logger.info(
            "event_intake.dispatched",
            extra={
                "event_id": event.id,
                "runs_created": len(run_ids),
                "skipped": len(skipped),
            },
        )

        return DispatchResult(
            event_id=event.id,
            run_ids=tuple(run_ids),
            skipped_automation_ids=tuple(skipped),
        )

    except Exception as exc:
        logger.exception(
            "event_intake.dispatch_failed",
            extra={
                "event_id": event.id,
                "worker_id": worker_id,
                "error": str(exc),
            },
        )
        try:
            await event_port.fail(
                event_id=event.id,
                worker_id=worker_id,
                error={
                    "code": "dispatch_failed",
                    "message": str(exc),
                },
                now_iso=now_iso,
                retry_after_seconds=retry_after_seconds,
            )
        except Exception as fail_exc:
            # Lease lost or DB down -- nothing more we can do
            # from here. The recovery pass in the next worker
            # iteration will clean up expired leases.
            logger.exception(
                "event_intake.fail_failed",
                extra={
                    "event_id": event.id,
                    "error": str(fail_exc),
                },
            )
        raise


__all__ = [
    "DispatchResult",
    "IngestResult",
    "dispatch_inbound_event",
    "ingest_inbound_message",
]
