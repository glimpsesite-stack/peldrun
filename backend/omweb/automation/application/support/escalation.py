# backend/omweb/automation/application/support/escalation.py

"""Use case: escalate a case to a human operator.

Moves a non-terminal case to ``WAITING_HUMAN`` and records a
``SYSTEM_EVENT`` message explaining the reason. Optionally
assigns the case to a specific operator in the same call.

Why this exists in Phase 11.3
-----------------------------

The domain ``CaseStatus`` enum declares ``WAITING_HUMAN`` (see
``domain/automation/status.py``) and ``lifecycle.py`` allows
every non-terminal state to transition into it. But no Phase 11.3
use case produces that transition -- without ``escalate_case``,
the ``WAITING_HUMAN`` state would be unreachable code, and a
future escalation UI (Phase 15) would have nothing to call.

Phase 11.3 scope: the minimal "escalate and record why"
primitive. Full routing (SLA timers, round-robin assignment,
skill matching, notification dispatch) is Phase 13 work -- it
needs the event-intake runtime from Phase 11.5 and the
notification channels from Phase 14.

Callers expected in later phases
--------------------------------

* **Phase 11.5** -- the AI classification step calls
  ``escalate_case`` when confidence falls below a threshold.
* **Phase 13** -- the Policy Broker calls it when a decision
  returns ``require_approval`` on a high-risk action but no
  human is available to approve immediately.
* **Phase 15** -- the Support Desk UI exposes an "Escalate"
  button for operators.

Transaction semantics
---------------------

Same pattern as ``process_message``: caller owns the commit
(ADR-005). This use case performs two writes (update case +
insert system event message) via two ``flush`` calls. If either
fails, the outer ``async with`` rolls back the whole call -- no
half-escalated case.
"""

from __future__ import annotations

from dataclasses import replace

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.support_repo import (
    SqlSupportRepository,
)
from omweb.automation.domain.automation.status import (
    CaseStatus,
    MessageDirection,
)
from omweb.automation.domain.support.case import Case
from omweb.automation.domain.support.message import CaseMessage
from omweb.automation.shared.errors import (
    NotFoundError,
    ValidationError,
)
from omweb.automation.shared.ids import new_id


async def escalate_case(
    *,
    session: AsyncSession,
    case_id: str,
    reason: str,
    actor: str,
    now_iso: str,
    assign_to: str | None = None,
) -> Case:
    """Transition a case to ``WAITING_HUMAN`` and record why.

    Args:
        session: Open ``AsyncSession``. Caller commits.
        case_id: The ``cases.id`` UUID.
        reason: Why the case is being escalated. Persisted as the
            body of a ``SYSTEM_EVENT`` message on the case's
            timeline, so an operator who opens the case later sees
            the escalation context. Required -- an escalation
            without a reason is an audit gap.
        actor: Who triggered the escalation. Free-form string;
            typical values are ``"automation:{automation_id}"``,
            ``"operator:{user_id}"``, ``"policy_broker"``,
            ``"classifier_low_confidence"``. Recorded as the
            message's ``sender``.
        now_iso: ISO 8601 UTC timestamp for both the case update
            and the message.
        assign_to: Optional specific operator to assign the case
            to. When ``None``, the case is escalated but
            unassigned -- a routing rule (Phase 13) or an operator
            picks it up later. When provided, the string is
            trimmed and written to ``Case.assigned_to``.

    Returns:
        The updated ``Case`` in ``WAITING_HUMAN`` status.

    Raises:
        ValueError: ``case_id`` empty (programming error).
        ValidationError: ``reason`` empty, ``actor`` empty, case
            already terminal, the transition
            ``current_status -> WAITING_HUMAN`` is not legal
            (should not happen for any non-terminal state -- all
            four have an edge to ``WAITING_HUMAN``), or
            ``assign_to`` provided but empty after trimming.
        NotFoundError: the case does not exist.
    """
    if not case_id or not case_id.strip():
        raise ValueError("case_id must be non-empty.")
    if not reason or not reason.strip():
        raise ValidationError(
            "escalate_case requires a non-empty reason.",
            extra={"case_id": case_id},
        )
    if not actor or not actor.strip():
        raise ValidationError(
            "escalate_case requires a non-empty actor.",
            extra={"case_id": case_id},
        )

    repo = SqlSupportRepository(session)
    case = await repo.get_case(case_id.strip())
    if case is None:
        raise NotFoundError(
            f"Case {case_id} not found.",
            extra={"case_id": case_id},
        )

    # Terminal cases cannot be escalated. ``Case.with_status``
    # would reject this transition (``CLOSED`` has no outgoing
    # edges), but a friendlier error here helps an operator who
    # clicks "Escalate" on a closed case.
    if case.is_terminal:
        raise ValidationError(
            f"Case {case_id} is terminal "
            f"({case.status.value}); cannot escalate.",
            extra={
                "case_id": case_id,
                "current_status": case.status.value,
            },
        )

    # Transition. May raise ``ValidationError`` if the current
    # status cannot reach WAITING_HUMAN -- impossible for any
    # non-terminal state today, but the domain owns that rule.
    transitioned = case.with_status(
        CaseStatus.WAITING_HUMAN, now_iso=now_iso
    )

    # --- Handoff to human mode on escalation ---
    #
    # Escalation is an explicit statement that a human must
    # take over. Setting handling_mode="human" makes the
    # event_intake gate skip subsequent inbound messages -- no
    # bot run is created for a case that a human is actively
    # handling. Without this flip, the bot would keep answering
    # in parallel with the operator, exactly the failure mode
    # this batch fixes.
    #
    # The 24h default SLA mirrors the manual-reply path; a
    # future phase could add a per-escalation ``assign_to``
    # override that also bumps the SLA (e.g. 72h for complex
    # cases). Batch 9E will lift the literal to a settings
    # field.
    from datetime import datetime, timedelta
    # Read the operator-configured SLA. A missing settings
    # store (unit tests) falls back to 24h, matching the
    # pre-settings default.
    _sla_hours = 24
    try:
        from omweb.automation.application.settings.automation_settings import (
            get_automation_settings_store as _get_store,
        )
        _settings = _get_store().load()
        _sla_hours = int(_settings.case_human_sla_hours)
    except Exception:
        pass

    _now_dt = datetime.fromisoformat(
        now_iso.replace("Z", "+00:00")
    )
    _sla_iso = (
        _now_dt + timedelta(hours=_sla_hours)
    ).isoformat().replace("+00:00", "Z")
    transitioned = transitioned.with_handling_mode(
        "human",
        now_iso=now_iso,
        sla_expires_at=_sla_iso,
    )

    # ``with_status`` does not touch ``assigned_to``; when the
    # caller specified an assignee, replace the field explicitly.
    # ``Case`` is frozen, so ``dataclasses.replace`` produces a
    # new instance and re-runs ``__post_init__`` (which validates
    # the full entity again).
    if assign_to is not None:
        cleaned_assignee = assign_to.strip()
        if not cleaned_assignee:
            raise ValidationError(
                "assign_to must be non-empty when provided.",
                extra={"case_id": case_id},
            )
        transitioned = replace(
            transitioned,
            assigned_to=cleaned_assignee,
            updated_at=now_iso,
        )

    await repo.update_case(transitioned)

    # Record the escalation reason as a system event message. This
    # gives the timeline a permanent audit trail; the operator who
    # later opens the case sees "Escalated to human: <reason>".
    #
    # ``channel="system"`` is not a ChannelKind value (the port
    # enum is telegram/email/webhook/fake) -- the CaseMessage
    # domain does not validate against ChannelKind, only against
    # non-empty. The literal "system" makes the marker obvious in
    # query results and DB dumps.
    system_event = CaseMessage(
        id=new_id(),
        case_id=case.id,
        direction=MessageDirection.SYSTEM_EVENT,
        channel="system",
        sender=actor.strip(),
        content_text=f"Escalated to human: {reason.strip()}",
        created_at=now_iso,
        updated_at=now_iso,
    )
    await repo.add_message(system_event)

    return transitioned


__all__ = ["escalate_case"]
