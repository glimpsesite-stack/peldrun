# backend/omweb/automation/application/support/process_message.py

"""Use case: ingest one inbound message into the support model.

This is the top-level pipeline the ``InboxWorker`` (Phase 11.5)
calls after normalizing an inbound message. It composes the two
lower-level use cases and appends the message in one transaction:

    resolve_or_create_contact  ->
        match_or_create_case   ->
            append CaseMessage (INBOUND)

All three steps share ONE session. If any step fails, the caller's
``async with`` block rolls back the whole pipeline -- no orphaned
contact, no orphaned case, no orphaned message.

Caller contract
---------------

The endpoint or worker that invokes this MUST:

1. Open a session.
2. Call ``process_inbound_message(...)``.
3. ``await session.commit()`` -- unless an exception surfaced, in
   which case the ``async with`` naturally rolls back.

The use case does NOT commit. This matches the pattern every other
write-side use case follows (ADR-005).

Channel-agnostic
----------------

The ``InboundMessage`` DTO comes from ``ports/channel.py`` and is
already normalized by the Channel adapter. This use case does not
look at raw payloads -- it trusts the DTO's fields:

  * ``channel_kind``            -> ContactIdentity.kind
  * ``sender_external_id``      -> ContactIdentity.value
  * ``sender_display_name``     -> Contact.display_name (only on
                                    first contact creation)
  * ``thread_key``              -> Case.external_thread_key (with
                                    fallback to external_message_id)
  * ``content``                 -> CaseMessage.content_text
  * ``external_message_id``     -> CaseMessage.external_message_id
  * ``attachments``             -> CaseMessage.attachments (as
                                    plain dicts for JSON storage)

Thread-key fallback
-------------------

``InboundMessage.thread_key`` is nullable (ports/channel.py
docstring: "used by the Case engine to correlate replies").
``Case.external_thread_key`` is NOT NULL (domain invariant). This
use case falls back to ``external_message_id`` when ``thread_key``
is missing -- a pragmatic but documented choice:

  * For channels that always provide a thread key (Telegram,
    email), the fallback never fires.
  * For channels that don't (raw webhooks), each message becomes
    its own thread root. Subsequent webhook calls from the same
    source still match the same case through step 2
    (``find_open_case_for_contact``), so the practical effect is
    minor.

If a future phase needs stricter thread semantics (e.g., webhook
resource id parsing), the fallback is a single line to change.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.support_repo import (
    SqlSupportRepository,
)
from omweb.automation.application.support.match_case import (
    match_or_create_case,
)
from omweb.automation.application.support.resolve_contact import (
    resolve_or_create_contact,
)
from omweb.automation.domain.support.case import Case
from omweb.automation.domain.support.contact import Contact
from omweb.automation.domain.support.message import (
    CaseMessage,
    new_inbound_message,
)
from omweb.automation.ports.channel import InboundMessage


@dataclass(frozen=True, slots=True)
class ProcessMessageResult:
    """What ``process_inbound_message`` returns to its caller.

    Attributes:
        contact: The resolved Contact.
        case: The matched or newly created Case.
        message: The persisted CaseMessage row.
        is_new_contact: ``True`` when this call created the Contact.
        is_new_case: ``True`` when this call created the Case.
    """

    contact: Contact
    case: Case
    message: CaseMessage
    is_new_contact: bool
    is_new_case: bool


def _attachment_to_dict(att: Any) -> dict[str, Any]:
    """Convert a Channel ``Attachment`` DTO to a plain dict.

    The message's ``attachments_json`` column stores a list of
    dicts; the domain ``CaseMessage.attachments`` is a tuple of
    dicts. Copy only the fields we want to persist -- never
    blindly ``asdict()`` a domain-boundary object because future
    fields would leak into storage.

    Duck-typed: ``att`` may be an ``Attachment`` DTO, a
    ``SimpleNamespace`` reconstructed from an inbox payload, or
    any object exposing the four named attributes. This is what
    allows ``dispatch_inbound_event`` to replay support
    ingestion from a serialized event payload without importing
    the concrete ``Attachment`` class.
    """
    return {
        "filename": att.filename,
        "mime_type": att.mime_type,
        "size_bytes": int(att.size_bytes),
        "storage_ref": att.storage_ref,
    }


async def process_inbound_message(
    *,
    session: AsyncSession,
    project_id: str,
    connection_id: str,
    inbound: InboundMessage,
    now_iso: str,
) -> ProcessMessageResult:
    """Ingest one inbound message into the support data model.

    Args:
        session: Open ``AsyncSession``. The caller commits (this
            use case performs multiple ``flush`` calls via the
            repository).
        project_id: The project the message belongs to.
        connection_id: The connection the message arrived through.
            Must be a real ``connections.id`` (FK enforced at DB
            level by ``cases.connection_id``).
        inbound: Normalized inbound message from the Channel
            adapter (see ``ports/channel.py``).
        now_iso: ISO 8601 UTC timestamp for Contact/Case/Message
            ``created_at``. Callers that need to preserve the
            channel's arrival time should pass
            ``inbound.received_at``; callers who want processing
            time should pass the wall clock at the call site.

    Returns:
        ``ProcessMessageResult`` with the resolved entities and
        the two ``is_new_*`` flags.

    Raises:
        ValueError: on empty required arguments.
        ValidationError: if the domain rejects any constructed
            entity (e.g., empty content on a non-draft message).
    """
    if not project_id:
        raise ValueError("project_id must be non-empty.")
    if not connection_id:
        raise ValueError("connection_id must be non-empty.")
    if inbound is None:
        raise ValueError("inbound must not be None.")
    if not now_iso:
        raise ValueError("now_iso must be non-empty.")

    repo = SqlSupportRepository(session)

    # ------------------------------------------------------------------
    # Step 1: resolve the Contact.
    # ------------------------------------------------------------------
    contact, is_new_contact = await resolve_or_create_contact(
        session=session,
        project_id=project_id,
        kind=inbound.channel_kind,
        value=inbound.sender_external_id,
        display_name=inbound.sender_display_name,
        now_iso=now_iso,
    )

    # ------------------------------------------------------------------
    # Step 2: match (or create) the Case.
    #
    # The domain requires a non-empty ``external_thread_key``.
    # ``inbound.thread_key`` is optional; fall back to the
    # message id so each message becomes its own thread root
    # (documented trade-off in the module docstring).
    # ------------------------------------------------------------------
    thread_key = (
        inbound.thread_key
        if inbound.thread_key
        else inbound.external_message_id
    )
    case, is_new_case = await match_or_create_case(
        session=session,
        project_id=project_id,
        contact_id=contact.id,
        connection_id=connection_id,
        external_thread_key=thread_key,
        now_iso=now_iso,
    )

    # ------------------------------------------------------------------
    # Step 3: append the message.
    # ------------------------------------------------------------------
    attachments: tuple[dict[str, Any], ...] = tuple(
        _attachment_to_dict(a) for a in inbound.attachments
    )

    message = new_inbound_message(
        case_id=case.id,
        channel=inbound.channel_kind,
        sender=inbound.sender_external_id,
        content_text=inbound.content,
        external_message_id=inbound.external_message_id,
        now_iso=now_iso,
        thread_id=inbound.thread_key,
        attachments=attachments,
    )
    await repo.add_message(message)

    return ProcessMessageResult(
        contact=contact,
        case=case,
        message=message,
        is_new_contact=is_new_contact,
        is_new_case=is_new_case,
    )


__all__ = ["ProcessMessageResult", "process_inbound_message"]
