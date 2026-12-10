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
from types import SimpleNamespace
from typing import Any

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
# Global-scope sentinel
# ---------------------------------------------------------------------------

GLOBAL_SCOPE_ID: str = "00000000-0000-0000-0000-000000000000"
"""Sentinel UUID representing the "global" (project-less) scope.

The support model (Contact/Case) accepts ``project_id`` as a
non-empty string — the entities themselves accept ``None``, but
``process_inbound_message`` and ``match_or_create_case`` both
reject an empty value. Rather than force every downstream use
case to grow a ``None``-branch today, we substitute this
well-known UUID when the automation has no project.

Properties of this UUID:
  * All-zero — visually unmistakable in the DB.
  * RFC 4122-valid — passes any UUID-column constraint.
  * Reserved: NO real project should ever be created with this
    id. If that ever happens, the migration that retires this
    sentinel will need to disambiguate (see plan §C4).

Migration path (future):
  When ``support_repo`` learns to handle ``project_id IS NULL``
  in its WHERE clauses, this constant is dropped and
  ``process_inbound_message``/``match_or_create_case`` accept
  ``None`` directly. All existing rows with this UUID are then
  rewritten to NULL in one migration step.
"""


def _effective_project_id(project_id: str | None) -> str:
    """Map ``None`` to ``GLOBAL_SCOPE_ID`` for support ingestion.

    Returns ``project_id`` unchanged when non-empty. Centralized
    here so callers do not sprinkle the fallback at every call
    site (three call sites today, more later).
    """
    if project_id is None:
        return GLOBAL_SCOPE_ID
    pid = project_id.strip()
    return pid if pid else GLOBAL_SCOPE_ID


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


# NOTE: ``_inbound_proxy`` was replaced by the shared
# ``inbound_proxy`` in ``payload_proxy.py``, which handles
# multiple historical payload shapes (see its docstring). The
# wrapper below preserves the call sites' signatures while
# delegating to the shared implementation.
from omweb.automation.application.triggers.payload_proxy import (
    inbound_proxy as _shared_inbound_proxy,
    lookup_connection_channel_kind as _lookup_connection_channel_kind,
)


def _inbound_proxy(payload: dict[str, Any]) -> Any:
    """Backwards-compatible wrapper — see ``payload_proxy.py``."""
    return _shared_inbound_proxy(payload)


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
    session: Any | None = None,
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
        session: Optional ``AsyncSession``. When provided AND
            a subscription carries a ``project_id``, the message
            is ingested into the support model
            (``process_inbound_message``) using this session so
            that contact/case creation and run creation share
            one transaction. Pass ``None`` (default) to skip
            support integration — tests and dry-run dispatches
            use this.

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

            # (P0-5 v2) Support records are registered BEFORE the
            # routing loop, once per distinct EFFECTIVE project
            # scope present across ALL subscriptions of this
            # event -- including subscriptions whose automation
            # has been deleted. Global-scope subscriptions
            # (project_id=None) map to ``GLOBAL_SCOPE_ID`` so
            # contacts/cases are still produced for installations
            # that operate entirely outside the projects system.
            #
            # This decouples "civil registry" (contact/case) from
            # "routing" (run creation): a user who messages a bot
            # whose automation was removed still appears in the
            # contacts list; the operator can act on it manually
            # even though no run fired.
            #
            # Idempotency: process_inbound_message is find-or-
            # create (contact) and match-or-create (case), so
            # re-dispatch after a retry produces no duplicates.
            #
            # Failure isolation: a failure here is logged and
            # skipped; routing still runs. A run without
            # contact_id/case_id in its payload is valid.
            support_by_project: dict[str, tuple[str, str]] = {}
            if session is not None:
                # Determine every effective scope that needs a
                # support record. ``GLOBAL_SCOPE_ID`` is included
                # whenever at least one subscription is
                # global-scope.
                effective_scopes: set[str] = set()
                for sub_for_support in subscriptions:
                    pid = getattr(sub_for_support, "project_id", None)
                    effective_scopes.add(_effective_project_id(pid))
                if not effective_scopes:
                    # No subscriptions at all. Still register the
                    # contact/case under the global scope so a
                    # message arriving on a connection with no
                    # matching automation is not silently lost.
                    effective_scopes.add(GLOBAL_SCOPE_ID)

                # Look up the connection's channel_kind ONCE —
                # it supplies the ``channel_kind`` fallback when
                # the payload lacks it (which is the case for
                # rows written directly by ``connector_poller``).
                _connection_channel_kind = (
                    await _lookup_connection_channel_kind(
                        session, event.connection_id
                    )
                )
                # Build the proxy ONCE per event (not per scope);
                # the scope only affects project_id, not the
                # message shape.
                _proxy = _shared_inbound_proxy(
                    event.payload,
                    event_type=event.event_type,
                    connection_channel_kind=_connection_channel_kind,
                )

                for scope_id in effective_scopes:
                    try:
                        from omweb.automation.application.support.process_message import (
                            process_inbound_message,
                        )
                        support_result = await process_inbound_message(
                            session=session,
                            project_id=scope_id,
                            connection_id=event.connection_id,
                            inbound=_proxy,
                            now_iso=now_iso,
                        )
                        # Apply the operator-configured default
                        # status to brand-NEW cases only. Reused
                        # cases keep their current status -- a
                        # case that was already "waiting_customer"
                        # must not be flipped to "open" just
                        # because a second message arrived.
                        if support_result.is_new_case:
                            try:
                                from omweb.automation.application.settings.automation_settings import (
                                    get_automation_settings_store as _get_store,
                                )
                                from omweb.automation.domain.automation.status import (
                                    CaseStatus as _CS,
                                )

                                _settings = _get_store().load()
                                _desired = _settings.case_default_status
                                if _desired == "waiting_customer":
                                    from omweb.automation.domain.support.lifecycle import (
                                        can_transition as _can_trans,
                                    )
                                    if _can_trans(
                                        support_result.case.status,
                                        _CS.WAITING_CUSTOMER,
                                    ):
                                        _updated = (
                                            support_result.case.with_status(
                                                _CS.WAITING_CUSTOMER,
                                                now_iso=now_iso,
                                            )
                                        )
                                        from omweb.automation.adapters.persistence.repositories.support_repo import (
                                            SqlSupportRepository as _SR,
                                        )
                                        await _SR(session).update_case(
                                            _updated
                                        )
                            except Exception as _status_err:
                                logger.warning(
                                    "event_intake.default_status_apply_failed",
                                    extra={
                                        "event_id": event.id,
                                        "scope_id": scope_id,
                                        "error": str(_status_err),
                                    },
                                )

                        support_by_project[scope_id] = (
                            support_result.contact.id,
                            support_result.case.id,
                        )
                        logger.info(
                            "event_intake.support_records_created",
                            extra={
                                "event_id": event.id,
                                "scope_id": scope_id,
                                "is_global": (
                                    scope_id == GLOBAL_SCOPE_ID
                                ),
                                "contact_id": (
                                    support_result.contact.id
                                ),
                                "case_id": support_result.case.id,
                                "is_new_contact": (
                                    support_result.is_new_contact
                                ),
                                "is_new_case": (
                                    support_result.is_new_case
                                ),
                            },
                        )
                    except Exception as exc:
                        logger.warning(
                            "event_intake.support_ingest_failed",
                            extra={
                                "event_id": event.id,
                                "scope_id": scope_id,
                                "error": str(exc),
                            },
                        )

            # Per-subscription routing. Each run gets the
            # contact/case that belong to ITS OWN scope. A run's
            # payload thus never leaks a cross-scope contact_id.
            idem = run_key(sub.automation_id, event.id)
            run_payload = dict(event.payload)
            _sub_scope = _effective_project_id(
                getattr(sub, "project_id", None)
            )
            _case_id_for_gate: str | None = None
            if _sub_scope in support_by_project:
                contact_id, case_id = support_by_project[_sub_scope]
                run_payload["contact_id"] = contact_id
                run_payload["case_id"] = case_id
                # The ``case.create`` node needs the connection id
                # to build a valid ``cases.connection_id`` FK. It
                # lives on the inbox event, not on the payload, so
                # we surface it here. Harmless for every other
                # node -- the substitution context simply has one
                # more key available as ``{{trigger.connection_id}}``.
                run_payload["connection_id"] = event.connection_id
                _case_id_for_gate = case_id

            # --- Human-handling gate (Batch 9D) ---
            #
            # If a human operator has taken over the case
            # (handling_mode == "human"), DO NOT create a bot
            # run for this subscription. The customer's message
            # was already recorded in the case timeline by the
            # support ingestion step above, so the operator
            # sees it in the UI -- but the automation stays
            # silent. This is the exact defect this batch
            # fixes: without the gate, the bot and the operator
            # reply to the same customer in parallel.
            #
            # SLA expiry: when the human SLA has elapsed (24h
            # default, tunable in Batch 9E), the bot resumes
            # automatically so the customer is never left
            # without a reply indefinitely. The flip is
            # persisted BEFORE the run is created so a crash
            # mid-run does not leave the case in a half-state.
            #
            # Fail-open: a gate failure (e.g. support DB
            # unreachable) MUST NOT drop legitimate messages.
            # The warning log is the signal an operator uses
            # to investigate; the run still proceeds.
            if (
                _case_id_for_gate is not None
                and session is not None
            ):
                try:
                    from omweb.automation.adapters.persistence.repositories.support_repo import (
                        SqlSupportRepository as _SupportRepo,
                    )

                    _support_repo = _SupportRepo(session)
                    _gate_case = await _support_repo.get_case(
                        _case_id_for_gate
                    )
                    if (
                        _gate_case is not None
                        and _gate_case.is_human_handling
                    ):
                        if _gate_case.is_sla_expired(now_iso):
                            # SLA elapsed -- hand back to bot.
                            _gate_case = (
                                _gate_case.with_handling_mode(
                                    "bot", now_iso=now_iso
                                )
                            )
                            await _support_repo.update_case(
                                _gate_case
                            )
                            logger.info(
                                "event_intake.sla_expired_handback",
                                extra={
                                    "event_id": event.id,
                                    "case_id": _case_id_for_gate,
                                    "automation_id": (
                                        sub.automation_id
                                    ),
                                    "previous_sla": (
                                        _gate_case.sla_expires_at
                                    ),
                                },
                            )
                            # Fall through -- create the run so
                            # the bot answers this message.
                        else:
                            # Human is actively handling --
                            # skip run creation entirely.
                            logger.info(
                                "event_intake.skip_human_handling",
                                extra={
                                    "event_id": event.id,
                                    "case_id": _case_id_for_gate,
                                    "automation_id": (
                                        sub.automation_id
                                    ),
                                    "sla_expires_at": (
                                        _gate_case.sla_expires_at
                                    ),
                                },
                            )
                            skipped.append(sub.automation_id)
                            continue
                except Exception as _gate_exc:  # noqa: BLE001
                    logger.warning(
                        "event_intake.handling_mode_gate_failed",
                        extra={
                            "event_id": event.id,
                            "case_id": _case_id_for_gate,
                            "automation_id": (
                                sub.automation_id
                            ),
                            "error": str(_gate_exc),
                        },
                    )
                    # Fail-open: proceed to create_run.

            run = await create_run(
                automation_id=sub.automation_id,
                workflow_version=automation.workflow_version,
                trigger_kind="event",
                idempotency_key=idem,
                trigger_event_id=event.id,
                input_payload=run_payload,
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
    "GLOBAL_SCOPE_ID",
    "DispatchResult",
    "IngestResult",
    "dispatch_inbound_event",
    "ingest_inbound_message",
]
