# backend/omweb/automation/application/support/draft.py

"""Use case: record an AI-drafted reply on a case.

Phase 13 splits "compose" from "send" on purpose:

    draft  ->  CaseMessage(direction=DRAFT)   (this module)
    send   ->  CaseMessage(OUTBOUND) + outbox  (reply.py)

A draft is a first-class row, not a string held in memory, because
the operator must be able to review it minutes later -- after a
reload, after the run that produced it has long finished. Storing
it as a ``case_messages`` row also means the case timeline shows
the draft in place, next to the inbound message it answers.

Provenance
----------

The draft carries:

  * ``related_run_id`` -- the run that generated it, so a reviewer
    can open the run and inspect the retrieved context.
  * ``context_references`` -- the ``ContextReference`` dicts the
    resolver collected. This is what makes "which knowledge base
    chunk did this sentence come from?" answerable after the fact.

Both are optional: a human-authored draft (a template the operator
pastes in) has no run and no references.

Case status
-----------

Creating a draft moves the case to ``WAITING_APPROVAL`` when the
current status allows it. The transition is applied through
``Case.with_status`` so the state machine in ``lifecycle.py`` stays
the single source of truth. When the transition is not allowed
(e.g. the case is ``CLOSED``), the draft is still recorded -- a
closed case that receives a draft is a workflow bug the operator
must see, not something to hide by failing the write.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.support_repo import (
    SqlSupportRepository,
)
from omweb.automation.domain.automation.status import (
    CaseStatus,
    MessageDirection,
)
from omweb.automation.domain.support.case import Case
from omweb.automation.domain.support.lifecycle import (
    ALLOWED_CASE_TRANSITIONS,
)
from omweb.automation.domain.support.message import (
    CaseMessage,
    new_draft_message,
)
from omweb.automation.shared.errors import (
    NotFoundError,
    ValidationError,
)
from omweb.automation.shared.logging import get_logger


logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class DraftResult:
    """Outcome of ``create_draft_reply``."""

    case: Case
    message: CaseMessage
    #: ``True`` when the case moved to ``WAITING_APPROVAL`` as part
    #: of this call.
    case_waiting_approval: bool


async def create_draft_reply(
    *,
    session: AsyncSession,
    case_id: str,
    content_text: str,
    sender: str,
    channel: str,
    now_iso: str,
    related_run_id: str | None = None,
    context_references: tuple[dict, ...] = (),
    move_case_to_waiting_approval: bool = True,
) -> DraftResult:
    """Persist one draft reply on a case.

    Args:
        session: Open ``AsyncSession``. Caller commits.
        case_id: Target case.
        content_text: The draft body. Must be non-empty -- an empty
            draft would be indistinguishable from "no draft" in the
            UI and would produce an empty outbound message if
            promoted by mistake.
        sender: Who wrote it. ``"automation:{automation_id}"`` for
            generated drafts, ``"operator:{user_id}"`` for manual
            ones.
        channel: Channel the reply will be sent on. Normally the
            case's channel (the latest inbound message's channel);
            passed explicitly so email replies can use a different
            channel than the original contact.
        now_iso: ISO 8601 UTC timestamp.
        related_run_id: Run that generated the draft, when any.
        context_references: Provenance dicts collected by the
            context resolver.
        move_case_to_waiting_approval: When True (default), the
            case transitions to ``WAITING_APPROVAL`` so the operator
            queue picks it up.

    Returns:
        ``DraftResult``.

    Raises:
        ValidationError: empty ``content_text`` / ``sender`` /
            ``channel``.
        NotFoundError: no such case.
    """
    if not content_text or not content_text.strip():
        raise ValidationError("content_text must be non-empty.")
    if not sender or not sender.strip():
        raise ValidationError("sender must be non-empty.")
    if not channel or not channel.strip():
        raise ValidationError("channel must be non-empty.")

    repo = SqlSupportRepository(session)

    case = await repo.get_case(case_id)
    if case is None:
        raise NotFoundError(
            f"Case {case_id!r} not found.",
            extra={"case_id": case_id},
        )

    message = new_draft_message(
        case_id=case.id,
        channel=channel.strip(),
        sender=sender.strip(),
        content_text=content_text.strip(),
        now_iso=now_iso,
        related_run_id=related_run_id,
        context_references=tuple(context_references),
    )
    await repo.add_message(message)

    updated_case = case
    waiting_approval = False
    if (
        move_case_to_waiting_approval
        and case.status is not CaseStatus.WAITING_APPROVAL
        and _can_transition(case, CaseStatus.WAITING_APPROVAL)
    ):
        updated_case = case.with_status(
            CaseStatus.WAITING_APPROVAL, now_iso=now_iso
        )
        await repo.update_case(updated_case)
        waiting_approval = True

    logger.info(
        "support.draft_created",
        extra={
            "case_id": case.id,
            "message_id": message.id,
            "run_id": related_run_id,
            "marker": MessageDirection.DRAFT.value,
            "context_refs": len(context_references),
            "case_waiting_approval": waiting_approval,
        },
    )

    return DraftResult(
        case=updated_case,
        message=message,
        case_waiting_approval=waiting_approval,
    )


def _can_transition(case: Case, target: CaseStatus) -> bool:
    """True when ``lifecycle.py`` allows ``case.status -> target``."""
    return target in ALLOWED_CASE_TRANSITIONS.get(
        case.status, frozenset()
    )


__all__ = ["DraftResult", "create_draft_reply"]
