# backend/omweb/automation/application/support/reply.py

"""Use case: send a reply on a case through the transactional outbox.

The send path is deliberately indirect:

    operator approves draft
        -> promote CaseMessage(DRAFT) to CaseMessage(OUTBOUND)
        -> enqueue one outbox item
        -> outbox worker performs the channel call

The API never talks to a channel adapter directly. That is the
whole point of the outbox: a crash between "operator clicked send"
and "Telegram accepted the message" must be recoverable, and the
run/case records must not claim a delivery that never happened.

Delivery state on the message
-----------------------------

``case_messages.external_message_id`` normally holds the channel's
message id. At promotion time that id does not exist yet, so the
outbox item's id is stored instead and ``delivery_status`` is set
to ``queued``. Consequences:

  * The outbox item is the join key between the case message and
    the delivery row -- an operator can go from the case timeline
    to the exact delivery attempt.
  * The value is explicitly NOT a channel id until a receipt
    reconciler (Phase 14) replaces it with
    ``outbox.external_message_id`` after a successful send.

This is recorded here, in code, because it is the kind of detail
that looks like a bug six months later otherwise.

Idempotency
-----------

The outbox idempotency key is ``case_reply:{case_id}:{reply_key}``,
where ``reply_key`` is the caller-supplied token -- the request's
``Idempotency-Key`` header, or a value the API generates once per
click. Replaying the HTTP request (double click, retried fetch)
therefore produces one delivery, not two -- ``enqueue_delivery``
returns the existing item. The message promotion is guarded the
same way: only a DRAFT whose parent case matches can be promoted.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.outbox_repo import (
    SqlOutboxRepository,
)
from omweb.automation.adapters.persistence.repositories.support_repo import (
    SqlSupportRepository,
)
from omweb.automation.application.delivery.enqueue import (
    enqueue_delivery,
)
from omweb.automation.domain.automation.status import (
    CaseStatus,
    MessageDirection,
)
from omweb.automation.domain.support.case import Case
from omweb.automation.domain.support.contact import Contact
from omweb.automation.domain.support.lifecycle import can_transition
from omweb.automation.domain.support.message import (
    CaseMessage,
    new_outbound_message,
)
from omweb.automation.ports.delivery import OutboxItem
from omweb.automation.shared.errors import (
    NotFoundError,
    ValidationError,
)
from omweb.automation.shared.logging import get_logger


logger = get_logger(__name__)


#: ``delivery_status`` written on a message whose send is queued.
QUEUED_STATUS = "queued"


@dataclass(frozen=True, slots=True)
class ReplyResult:
    """Outcome of ``send_case_reply``.

    Attributes:
        case: The case after the reply (status may have moved to
            ``WAITING_CUSTOMER``).
        message: The outbound ``case_messages`` row.
        outbox_item: The queued delivery.
        message_was_draft: True when a draft was promoted rather
            than a new message created.
    """

    case: Case
    message: CaseMessage
    outbox_item: OutboxItem
    message_was_draft: bool


async def send_case_reply(
    *,
    session: AsyncSession,
    case_id: str,
    sender: str,
    now_iso: str,
    reply_key: str,
    draft_message_id: str | None = None,
    content_text: str | None = None,
    subject: str | None = None,
    mark_waiting_customer: bool = True,
) -> ReplyResult:
    """Queue an outbound reply for one case.

    Supply EITHER ``draft_message_id`` (approve an existing draft)
    OR ``content_text`` (write a fresh reply). Both together is
    rejected: silently preferring one would make the other's edits
    disappear.

    Args:
        session: Open ``AsyncSession``. Caller commits.
        case_id: Target case.
        sender: The human/automation sending the reply.
        now_iso: ISO 8601 UTC timestamp.
        reply_key: Caller-supplied idempotency token (the API passes
            the request's ``Idempotency-Key`` header, or a UUID it
            generates once per click). Two calls with the same key
            produce ONE delivery -- this is what makes a double
            click harmless.
        draft_message_id: Draft to promote.
        content_text: Text of a new outbound message.
        subject: Email subject. Ignored on other channels; defaults
            to a reply-prefixed case subject when omitted.
        mark_waiting_customer: Move the case to
            ``WAITING_CUSTOMER`` after replying (default). Turn off
            when the reply is a closing note on a resolved case.

    Returns:
        ``ReplyResult``.

    Raises:
        ValidationError: neither input supplied, both supplied,
            empty text/key, or the message/case combination is
            invalid (draft belongs to another case, case is
            ``CLOSED``, contact has no identity on the channel).
        NotFoundError: case, contact or draft does not exist.
    """
    if bool(draft_message_id) == bool(content_text):
        raise ValidationError(
            "Supply exactly one of draft_message_id or content_text.",
            extra={
                "draft_message_id": draft_message_id,
                "has_content_text": bool(content_text),
            },
        )
    if not sender or not sender.strip():
        raise ValidationError("sender must be non-empty.")
    if not reply_key or not reply_key.strip():
        raise ValidationError("reply_key must be non-empty.")

    repo = SqlSupportRepository(session)
    outbox = SqlOutboxRepository(session)

    case = await repo.get_case(case_id)
    if case is None:
        raise NotFoundError(
            f"Case {case_id!r} not found.",
            extra={"case_id": case_id},
        )
    if case.status is CaseStatus.CLOSED:
        raise ValidationError(
            "Case is closed; reopen it before replying.",
            extra={"case_id": case.id, "status": case.status.value},
        )

    contact = await repo.get_contact(case.contact_id)
    if contact is None:
        raise NotFoundError(
            f"Contact {case.contact_id!r} for case {case.id!r} "
            f"not found.",
            extra={"contact_id": case.contact_id},
        )

    draft: CaseMessage | None = None
    if draft_message_id is not None:
        draft = await repo.get_message(draft_message_id)
        if draft is None:
            raise NotFoundError(
                f"Message {draft_message_id!r} not found.",
                extra={"message_id": draft_message_id},
            )
        if draft.case_id != case.id:
            raise ValidationError(
                "Draft belongs to a different case.",
                extra={
                    "message_id": draft.id,
                    "draft_case_id": draft.case_id,
                    "case_id": case.id,
                },
            )
        if draft.direction is not MessageDirection.DRAFT:
            raise ValidationError(
                "Only DRAFT messages can be promoted.",
                extra={
                    "message_id": draft.id,
                    "direction": draft.direction.value,
                },
            )
        body = draft.content_text
        channel = draft.channel
    else:
        body = (content_text or "").strip()
        if not body:
            raise ValidationError("content_text must be non-empty.")
        channel = await _resolve_case_channel(
            repo=repo, case=case, contact=contact
        )

    # Cross-check the draft channel against the case's *current*
    # channel. A stale draft (created while the customer was still
    # on Telegram, approved after they moved to email) would
    # otherwise be enqueued through the wrong connection -- the
    # outbox stores connection_id and channel_kind independently
    # and does not itself detect the mismatch. The direct-text
    # path derives ``channel`` from the case's messages, so this
    # check is meaningful only for the draft path. Skipped when
    # the case has no determinable channel (degenerate fixtures);
    # the send path fails later with a clearer error in that case.
    if draft is not None:
        try:
            current_channel = await _resolve_case_channel(
                repo=repo, case=case, contact=contact
            )
        except ValidationError:
            current_channel = None
        if (
            current_channel is not None
            and channel != current_channel
        ):
            raise ValidationError(
                f"Draft channel {channel!r} does not match the "
                f"case's current channel {current_channel!r}.",
                extra={
                    "message_id": draft.id,
                    "draft_channel": channel,
                    "case_channel": current_channel,
                    "case_id": case.id,
                },
            )

    recipient = _resolve_recipient(contact=contact, channel=channel)

    payload = _build_payload(
        channel=channel,
        recipient=recipient,
        body=body,
        subject=subject or _default_subject(case),
        external_thread_key=case.external_thread_key,
    )

    # Enqueue first: if the outbox insert fails, nothing has been
    # promoted and the draft stays reviewable.
    outbox_item = await enqueue_delivery(
        case_id=case.id,
        connection_id=case.connection_id,
        channel_kind=channel,
        payload=payload,
        idempotency_key=f"case_reply:{case.id}:{reply_key.strip()}",
        delivery_port=outbox,
        now_iso=now_iso,
        # ``reply.py`` already creates the CaseMessage itself
        # (via ``new_outbound_message`` or ``promote_draft_to_outbound``
        # below). Ask enqueue_delivery to skip its mirror so the
        # timeline does not show a duplicate.
        create_case_message=False,
    )

    if draft is not None:
        message = draft.promote_draft_to_outbound(
            external_message_id=outbox_item.id,
            now_iso=now_iso,
            delivery_status=QUEUED_STATUS,
        )
        await repo.update_message(message)
        was_draft = True
    else:
        message = new_outbound_message(
            case_id=case.id,
            channel=channel,
            sender=sender.strip(),
            content_text=body,
            now_iso=now_iso,
            external_message_id=outbox_item.id,
            delivery_status=QUEUED_STATUS,
        )
        await repo.add_message(message)
        was_draft = False

    updated_case = case
    if mark_waiting_customer and can_transition(
        case.status, CaseStatus.WAITING_CUSTOMER
    ):
        updated_case = case.with_status(
            CaseStatus.WAITING_CUSTOMER, now_iso=now_iso
        )

    # --- Handoff to human mode on operator reply ---
    #
    # A reply whose sender starts with ``operator:`` is a manual
    # action by the human owner of the platform. From that
    # instant, the automation MUST stop answering inbound
    # messages on this case, otherwise the bot and the operator
    # both reply to the same customer -- the exact race the
    # event_intake gate (Batch 9D) blocks.
    #
    # The default human SLA is 24 hours: if the operator does
    # not come back to the conversation within that window, the
    # bot resumes automatically so the customer never sits
    # without an answer indefinitely. Batch 9E will lift the
    # literal to a settings field (``case_human_sla_hours``)
    # so the operator can tune it without a deploy.
    # Accept both "operator" (UI default) and "operator:<id>"
    # (explicit caller). The earlier check `startswith("operator:")`
    # only matched the latter, so the UI's default sender never
    # triggered the handoff -- the exact reason the bot kept
    # answering after a human replied.
    _clean_sender = (sender or "").strip().lower()
    _is_operator = (
        _clean_sender == "operator"
        or _clean_sender.startswith("operator:")
    )
    if _is_operator:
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
        updated_case = updated_case.with_handling_mode(
            "human",
            now_iso=now_iso,
            sla_expires_at=_sla_iso,
        )
        logger.info(
            "support.handoff_to_human",
            extra={
                "case_id": case.id,
                "trigger": "operator_reply",
                "sender": sender,
                "sla_expires_at": _sla_iso,
            },
        )

    if updated_case is not case:
        await repo.update_case(updated_case)

    logger.info(
        "support.reply_queued",
        extra={
            "case_id": case.id,
            "message_id": message.id,
            "outbox_item_id": outbox_item.id,
            "channel": channel,
            "promoted_draft": was_draft,
        },
    )

    return ReplyResult(
        case=updated_case,
        message=message,
        outbox_item=outbox_item,
        message_was_draft=was_draft,
    )


# ---------------------------------------------------------------------------
# Routing helpers
# ---------------------------------------------------------------------------


def _resolve_recipient(
    *, contact: Contact, channel: str
) -> str:
    """Return the contact identity value for ``channel``.

    A contact with no active identity on the case's channel cannot
    be replied to -- that is a data problem the operator must fix
    (add the identity), not something to paper over with a guessed
    address.
    """
    for identity in contact.identities:
        if identity.disabled:
            continue
        if identity.kind == channel:
            return identity.value

    raise ValidationError(
        f"Contact has no active {channel!r} identity to reply to.",
        extra={
            "contact_id": contact.id,
            "channel": channel,
            "available_kinds": sorted(
                {i.kind for i in contact.identities}
            ),
        },
    )


async def _resolve_case_channel(
    *,
    repo: SqlSupportRepository,
    case: Case,
    contact: Contact,
) -> str:
    """Infer the channel for a reply written directly (no draft).

    Order of preference:

      1. The channel of the newest message on the case -- it is the
         channel the customer actually used, so a reply lands where
         they are looking.
      2. The only active identity kind on the contact -- unambiguous
         when the contact is reachable on exactly one channel.
      3. Otherwise the reply needs an explicit draft/channel: raise,
         because guessing between two channels risks answering on a
         channel the customer abandoned.
    """
    messages = await repo.list_messages_for_case(case.id)
    for message in reversed(messages):
        if message.channel and message.channel != "system":
            return message.channel

    kinds = {
        identity.kind
        for identity in contact.identities
        if not identity.disabled
    }
    if len(kinds) == 1:
        return next(iter(kinds))

    raise ValidationError(
        "Cannot determine the reply channel for this case.",
        extra={
            "case_id": case.id,
            "contact_id": contact.id,
            "available_kinds": sorted(kinds),
        },
    )


def _build_payload(
    *,
    channel: str,
    recipient: str,
    body: str,
    subject: str | None,
    external_thread_key: str | None = None,
) -> dict[str, Any]:
    """Build the channel-specific send payload.

    Shapes mirror the bundled channel adapters' validators
    (``adapters/channels/telegram.py``, ``email.py``, and
    ``max.py``). An unknown channel gets a generic ``text``
    payload -- a bundled connector added later can read what it
    needs from ``payload`` without this module changing.

    MAX-specific note: the ``MaxChannel`` connector requires a
    ``chat_id`` field (not ``to``). Moreover, MAX distinguishes
    between the *user_id* (the contact's identity value) and the
    *chat_id* (the conversation/thread id). For direct (1:1)
    chats they are the same; for group chats or federated MAX
    identities they differ. The thread_key stored on the case
    is the conversation id MAX uses for replies, so we prefer
    it here and fall back to the recipient only when the case
    lacks one.
    """
    if channel == "telegram":
        return {"chat_id": recipient, "text": body}
    if channel == "email":
        return {
            "to": [recipient],
            "subject": subject or "Reply from support",
            "body": body,
        }
    if channel == "max":
        # ``MaxChannel.send`` validates for non-empty
        # ``chat_id`` + ``text`` before touching the wire. Using
        # the case's external_thread_key (the MAX conversation
        # id) matches what the connector's MAX API expects.
        return {
            "chat_id": external_thread_key or recipient,
            "text": body,
        }
    return {"to": recipient, "text": body, "subject": subject}


def _default_subject(case: Case) -> str:
    """Reply subject derived from the case subject."""
    base = (case.subject or "your request").strip()
    return base if base.lower().startswith("re:") else f"Re: {base}"


__all__ = [
    "QUEUED_STATUS",
    "ReplyResult",
    "send_case_reply",
]
