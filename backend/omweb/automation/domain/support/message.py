# backend/omweb/automation/domain/support/message.py

"""Pure domain entity for a CaseMessage.

A CaseMessage represents one entry in a case's timeline: inbound
customer message, outbound reply, AI-generated draft, internal note,
or a system event (e.g. "run completed").

Rules (plan §10.5):
  * `direction` distinguishes inbound vs outbound vs draft vs internal.
  * `external_message_id` correlates with the channel for deduplication.
  * `related_run_id` links an outbound message back to the run that
    produced it, enabling provenance auditing.
  * Drafts are messages with `direction=draft`; they become outbound
    only after explicit approval (the send action moves them).

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from omweb.automation.domain.automation.status import MessageDirection
from omweb.automation.shared.errors import ValidationError
from omweb.automation.shared.ids import new_id


@dataclass(frozen=True, slots=True)
class CaseMessage:
    """Immutable snapshot of a single message in a case.

    Attributes:
        id: UUIDv7 identifier.
        case_id: Owning case.
        direction: See `MessageDirection`.
        channel: Channel identifier (e.g. "telegram", "email").
        external_message_id: Channel-side ID (nullable for drafts).
        thread_id: Channel-side thread identifier.
        sender: Opaque sender identifier (user/contact/external id).
        content_text: Plain-text content (never raw HTML).
        content_html: Optional HTML rendering for outbound.
        attachments: Tuple of attachment metadata dicts.
        delivery_status: Channel-side status (nullable).
        related_run_id: The run that produced this message, if any.
        context_references: Provenance refs for AI-generated content.
        created_at: ISO 8601 UTC.
        updated_at: ISO 8601 UTC.
    """

    id: str
    case_id: str
    direction: MessageDirection
    channel: str
    sender: str
    content_text: str
    created_at: str
    updated_at: str
    external_message_id: str | None = None
    thread_id: str | None = None
    content_html: str | None = None
    attachments: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    delivery_status: str | None = None
    related_run_id: str | None = None
    context_references: tuple[dict[str, Any], ...] = field(
        default_factory=tuple
    )

    def __post_init__(self) -> None:
        if not self.id:
            raise ValidationError("CaseMessage.id must be non-empty.")
        if not self.case_id:
            raise ValidationError("CaseMessage.case_id must be non-empty.")
        if not self.channel:
            raise ValidationError("CaseMessage.channel must be non-empty.")
        if not self.sender:
            raise ValidationError("CaseMessage.sender must be non-empty.")
        # Drafts may be empty (still being generated); others may not.
        if (
            self.direction != MessageDirection.DRAFT
            and not self.content_text.strip()
        ):
            raise ValidationError(
                "Non-draft messages must have non-empty content_text."
            )
        # Inbound/outbound must have an external_message_id (for dedup).
        if self.direction in (
            MessageDirection.INBOUND,
            MessageDirection.OUTBOUND,
        ) and not self.external_message_id:
            raise ValidationError(
                f"{self.direction.value} messages require external_message_id."
            )

    # ------------------------------------------------------------------
    # Transitions
    # ------------------------------------------------------------------

    def promote_draft_to_outbound(
        self,
        *,
        external_message_id: str,
        now_iso: str,
        delivery_status: str = "sending",
    ) -> "CaseMessage":
        """Promote an approved draft to an outbound message."""
        if self.direction != MessageDirection.DRAFT:
            raise ValidationError(
                "Only DRAFT messages can be promoted to OUTBOUND."
            )
        return replace(
            self,
            direction=MessageDirection.OUTBOUND,
            external_message_id=external_message_id,
            delivery_status=delivery_status,
            updated_at=now_iso,
        )

    def with_delivery_status(
        self,
        status: str,
        *,
        now_iso: str,
    ) -> "CaseMessage":
        return replace(
            self,
            delivery_status=status,
            updated_at=now_iso,
        )


def new_inbound_message(
    *,
    case_id: str,
    channel: str,
    sender: str,
    content_text: str,
    external_message_id: str,
    now_iso: str,
    thread_id: str | None = None,
    attachments: tuple[dict[str, Any], ...] = (),
) -> CaseMessage:
    return CaseMessage(
        id=new_id(),
        case_id=case_id,
        direction=MessageDirection.INBOUND,
        channel=channel,
        sender=sender,
        content_text=content_text,
        external_message_id=external_message_id,
        thread_id=thread_id,
        attachments=attachments,
        created_at=now_iso,
        updated_at=now_iso,
    )


def new_draft_message(
    *,
    case_id: str,
    channel: str,
    sender: str,
    content_text: str,
    now_iso: str,
    related_run_id: str | None = None,
    context_references: tuple[dict[str, Any], ...] = (),
) -> CaseMessage:
    return CaseMessage(
        id=new_id(),
        case_id=case_id,
        direction=MessageDirection.DRAFT,
        channel=channel,
        sender=sender,
        content_text=content_text,
        related_run_id=related_run_id,
        context_references=context_references,
        created_at=now_iso,
        updated_at=now_iso,
    )


def new_outbound_message(
    *,
    case_id: str,
    channel: str,
    sender: str,
    content_text: str,
    now_iso: str,
    external_message_id: str | None = None,
    delivery_status: str | None = None,
    thread_id: str | None = None,
    related_run_id: str | None = None,
    context_references: tuple[dict[str, Any], ...] = (),
) -> CaseMessage:
    """Create an outbound message that was not promoted from a draft.

    Used by the manual operator reply path (Phase 13), where the
    text is typed directly in the case view instead of going through
    a reviewed draft. The draft path keeps using
    ``CaseMessage.promote_draft_to_outbound`` so the original draft
    row is mutated in place rather than duplicated.

    ``external_message_id`` is usually the outbox item id at creation
    time (see ``application/support/reply.py``); the channel id
    replaces it once a delivery receipt is reconciled.
    """
    return CaseMessage(
        id=new_id(),
        case_id=case_id,
        direction=MessageDirection.OUTBOUND,
        channel=channel,
        sender=sender,
        content_text=content_text,
        external_message_id=external_message_id,
        thread_id=thread_id,
        delivery_status=delivery_status,
        related_run_id=related_run_id,
        context_references=context_references,
        created_at=now_iso,
        updated_at=now_iso,
    )
