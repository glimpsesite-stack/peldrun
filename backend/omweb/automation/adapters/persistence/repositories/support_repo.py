# backend/omweb/automation/adapters/persistence/repositories/support_repo.py

"""SQLAlchemy implementation of the Support Application persistence.

No port yet (a future Phase introduces ``ports/support_repository.py``).
The same temporary exemption that ``connector_repo.py`` documents:
use cases in ``application/support/*`` import the concrete repo
class. When the port lands, only the imports change -- method
signatures stay the same.

Design notes:

1. **Column names match the domain verbatim.**

   The domain entities in ``domain/support/`` are the single source
   of truth for what the schema means. ``ContactIdentity`` uses
   ``(kind, value, verified, disabled)`` -- the repo does NOT
   introduce ``channel_kind`` / ``external_id`` / ``is_primary``
   synonyms. This is deliberate: the round-trip between domain and
   ORM must be lossless, and test_orm_has_* discipline (ADR-001)
   only works when names match.

2. **``flush()`` only, no ``commit()``.** Same as the newer
   ``connector_repo.py`` and ``approval_repo.py``. Use cases own
   the transaction boundary (ADR-005 + HANDOFF §7.1).

3. **``populate_existing=True`` on every SELECT.** Per ADR-001 /
   HANDOFF §7.2 -- the session factory uses
   ``expire_on_commit=False``, so without this a read right after
   a write returns the stale cached instance.

4. **Multi-entity insert: flush between parent and child.**
   ``add_contact`` inserts the contact row, flushes, then inserts
   each ``ContactIdentity`` row. Same for any future
   parent-child pair. ADR-005.

5. **No ``relationship()`` anywhere.** Queries use explicit JOINs
   where needed (``find_contact_by_identity``); everything else
   is a plain ``select`` on a single table. ADR-005.

6. **``updated_at`` comes from the caller.** ``update_case`` and
   ``update_message`` do NOT derive ``now_iso`` internally --
   the caller (the use case) already produced a new entity via
   ``with_status`` / ``promote_draft_to_outbound`` /
   ``with_delivery_status`` which set ``updated_at``. The repo
   writes the value the entity carries.

7. **Merge chain is NOT followed in Phase 11.3.** No code sets
   ``Contact.merged_into`` in Phase 11.3; merge is a Phase 15
   operator action that will need its own use case. When Phase 15
   lands, ``find_contact_by_identity`` gains a bounded merge-chain
   walk (with a ``seen`` set to break cycles). Until then, the
   method returns whatever row the identity JOIN finds -- which is
   correct because ``merged_into`` is always NULL.
"""

from __future__ import annotations

import json
import logging

from sqlalchemy import select, update

from dataclasses import dataclass
from typing import Any

from omweb.automation.adapters.persistence.models.connector import (
    ConnectionModel,
)
from omweb.automation.adapters.persistence.models.support import (
    CaseMessageModel,
    CaseModel,
    ContactIdentityModel,
    ContactModel,
)


@dataclass(frozen=True, slots=True)
class CaseWithContact:
    """A Case row plus its contact and connection metadata.

    The plain ``list_cases`` returns ``Case`` entities only; the
    operator UI needs the contact display name, its identities,
    and the channel kind of the originating connection so it can
    show "Ahmed via telegram" instead of "(no subject)". This
    dataclass carries those extras without changing ``Case``
    itself (which stays a pure domain entity).
    """

    case: Case
    contact_display_name: str | None
    contact_identities: tuple[dict[str, Any], ...]
    connection_channel_kind: str | None
    connection_name: str | None
from omweb.automation.domain.automation.status import (
    CaseStatus,
    MessageDirection,
)
from omweb.automation.domain.support.case import Case
from omweb.automation.domain.support.contact import (
    Contact,
    ContactIdentity,
)
from omweb.automation.domain.support.message import CaseMessage
from omweb.automation.shared.errors import ValidationError


logger = logging.getLogger(
    "omweb.automation.adapters.persistence.repositories.support"
)


#: Case statuses that count as "open" for matching purposes.
#: RESOLVED is excluded -- a follow-up after resolution opens a
#: new case (see ``lifecycle.py``: RESOLVED -> CLOSED only).
_OPEN_CASE_STATUSES: tuple[str, ...] = (
    CaseStatus.OPEN.value,
    CaseStatus.WAITING_CUSTOMER.value,
    CaseStatus.WAITING_HUMAN.value,
    CaseStatus.WAITING_APPROVAL.value,
)


class SqlSupportRepository:
    """SQLAlchemy-backed Support Application persistence."""

    def __init__(self, session) -> None:
        self._session = session

    # ------------------------------------------------------------------
    # Contacts
    # ------------------------------------------------------------------

    async def add_contact(self, contact: Contact) -> None:
        """Insert one ``contacts`` row and its identities.

        Flushes the contact before inserting identities (ADR-005:
        parent before child when an FK is involved).

        ``ContactIdentity`` has no primary key in the domain -- it
        is a value object. The repo generates a fresh UUID for each
        identity row; the natural uniqueness key is
        ``(kind, value)`` (partial UNIQUE, ``WHERE disabled = 0``).
        """
        row = ContactModel(
            id=contact.id,
            project_id=contact.project_id,
            display_name=contact.display_name,
            merged_into=contact.merged_into,
            consent_state=contact.consent_state,
            metadata_json=json.dumps(
                contact.metadata or {},
                ensure_ascii=False,
                sort_keys=True,
            ),
            created_at=contact.created_at,
            updated_at=contact.updated_at,
        )
        self._session.add(row)
        await self._session.flush()

        for identity in contact.identities:
            self._session.add(
                ContactIdentityModel(
                    contact_id=contact.id,
                    kind=identity.kind,
                    value=identity.value,
                    verified=1 if identity.verified else 0,
                    disabled=1 if identity.disabled else 0,
                    created_at=contact.created_at,
                    updated_at=contact.updated_at,
                )
            )
        if contact.identities:
            await self._session.flush()

    async def get_contact(
        self, contact_id: str
    ) -> Contact | None:
        """Return the contact (with identities), or ``None``."""
        if not contact_id:
            raise ValueError("contact_id must be non-empty.")

        stmt = (
            select(ContactModel)
            .where(ContactModel.id == contact_id)
            .execution_options(populate_existing=True)
        )
        row = (
            (await self._session.execute(stmt))
            .scalar_one_or_none()
        )
        if row is None:
            return None
        identities = await self._load_identities(contact_id)
        return self._to_contact(row, identities)

    async def find_contact_by_identity(
        self, *, kind: str, value: str
    ) -> Contact | None:
        """Resolve an external sender to a contact via its identity.

        The identity's ``(kind, value)`` pair is globally unique
        across active identities (partial UNIQUE index, ``WHERE
        disabled = 0``). This method performs a single JOIN on the
        natural key and returns the owning contact with all its
        identities loaded.

        Returns ``None`` when no active identity matches -- the
        ``resolve_or_create_contact`` use case treats that as
        "create a new contact".
        """
        if not kind or not kind.strip():
            raise ValueError("kind must be non-empty.")
        if not value or not value.strip():
            raise ValueError("value must be non-empty.")

        stmt = (
            select(ContactModel.id)
            .join(
                ContactIdentityModel,
                ContactIdentityModel.contact_id
                == ContactModel.id,
            )
            .where(
                ContactIdentityModel.kind == kind,
                ContactIdentityModel.value == value,
                ContactIdentityModel.disabled == 0,
            )
            .limit(1)
        )
        contact_id = (
            (await self._session.execute(stmt)).scalar_one_or_none()
        )
        if contact_id is None:
            return None
        # Reuse get_contact for the full load (identities included).
        return await self.get_contact(contact_id)

    # ------------------------------------------------------------------
    # Cases
    # ------------------------------------------------------------------

    async def add_case(self, case: Case) -> None:
        """Insert one ``cases`` row (flush only; caller commits)."""
        row = CaseModel(
            id=case.id,
            project_id=case.project_id,
            contact_id=case.contact_id,
            connection_id=case.connection_id,
            external_thread_key=case.external_thread_key,
            status=case.status.value,
            priority=case.priority,
            subject=case.subject,
            category=case.category,
            assigned_to=case.assigned_to,
            resolved_at=case.resolved_at,
            closed_at=case.closed_at,
            handling_mode=case.handling_mode,
            handling_mode_updated_at=(
                case.handling_mode_updated_at
            ),
            sla_expires_at=case.sla_expires_at,
            archived_at=case.archived_at,
            metadata_json=json.dumps(
                case.metadata or {},
                ensure_ascii=False,
                sort_keys=True,
            ),
            created_at=case.created_at,
            updated_at=case.updated_at,
        )
        self._session.add(row)
        await self._session.flush()

    async def get_case(self, case_id: str) -> Case | None:
        """Return the case, or ``None``."""
        if not case_id:
            raise ValueError("case_id must be non-empty.")
        stmt = (
            select(CaseModel)
            .where(CaseModel.id == case_id)
            .execution_options(populate_existing=True)
        )
        row = (
            (await self._session.execute(stmt))
            .scalar_one_or_none()
        )
        return self._to_case(row) if row else None

    async def find_open_case_for_contact(
        self, *, contact_id: str, project_id: str
    ) -> Case | None:
        """Return the newest non-terminal case for this contact.

        Filtered to a single project so a contact with cases in
        two projects gets the right one. Newest-first: the most
        recent open case is the natural continuation target when
        no thread key is available.
        """
        if not contact_id:
            raise ValueError("contact_id must be non-empty.")
        if not project_id:
            raise ValueError("project_id must be non-empty.")

        stmt = (
            select(CaseModel)
            .where(
                CaseModel.contact_id == contact_id,
                CaseModel.project_id == project_id,
                CaseModel.status.in_(_OPEN_CASE_STATUSES),
                CaseModel.archived_at.is_(None),
            )
            .order_by(
                CaseModel.updated_at.desc(),
                CaseModel.created_at.desc(),
                CaseModel.id.desc(),
            )
            .limit(1)
            .execution_options(populate_existing=True)
        )
        row = (
            (await self._session.execute(stmt))
            .scalar_one_or_none()
        )
        return self._to_case(row) if row else None

    async def find_case_by_thread_key(
        self, *, project_id: str, external_thread_key: str
    ) -> Case | None:
        """Return the newest non-terminal case for a thread key.

        ``external_thread_key`` is channel-specific (Telegram
        chat_id, email Message-ID root). Scoped to a project so
        the same numeric chat_id in two projects does not collide.
        When a thread key is present, this is the strongest match
        signal -- ``match_or_create_case`` tries it before falling
        back to ``find_open_case_for_contact``.
        """
        if not project_id:
            raise ValueError("project_id must be non-empty.")
        if not external_thread_key:
            raise ValueError(
                "external_thread_key must be non-empty."
            )

        stmt = (
            select(CaseModel)
            .where(
                CaseModel.project_id == project_id,
                CaseModel.external_thread_key
                == external_thread_key,
                CaseModel.status.in_(_OPEN_CASE_STATUSES),
                CaseModel.archived_at.is_(None),
            )
            .order_by(
                CaseModel.updated_at.desc(),
                CaseModel.created_at.desc(),
                CaseModel.id.desc(),
            )
            .limit(1)
            .execution_options(populate_existing=True)
        )
        row = (
            (await self._session.execute(stmt))
            .scalar_one_or_none()
        )
        return self._to_case(row) if row else None

    async def update_case(self, case: Case) -> None:
        """Persist all mutable fields of ``case``.

        Called after ``Case.with_status`` has produced a new
        entity. The entity's ``updated_at`` is the timestamp this
        method writes -- the repo does NOT derive it.

        Raises ``ValidationError`` when the row does not exist --
        a programming error, not a "not found" case (callers
        fetched the case first).
        """
        stmt = (
            update(CaseModel)
            .where(CaseModel.id == case.id)
            .values(
                project_id=case.project_id,
                contact_id=case.contact_id,
                connection_id=case.connection_id,
                external_thread_key=case.external_thread_key,
                status=case.status.value,
                priority=case.priority,
                subject=case.subject,
                category=case.category,
                assigned_to=case.assigned_to,
                resolved_at=case.resolved_at,
                closed_at=case.closed_at,
                handling_mode=case.handling_mode,
                handling_mode_updated_at=(
                    case.handling_mode_updated_at
                ),
                sla_expires_at=case.sla_expires_at,
                archived_at=case.archived_at,
                metadata_json=json.dumps(
                    case.metadata or {},
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                updated_at=case.updated_at,
            )
        )
        result = await self._session.execute(stmt)
        if result.rowcount == 0:
            raise ValidationError(
                f"Case {case.id} not found for update.",
                extra={"case_id": case.id},
            )
        await self._session.flush()

    # ------------------------------------------------------------------
    # Case messages
    # ------------------------------------------------------------------

    async def add_message(self, message: CaseMessage) -> None:
        """Insert one ``case_messages`` row."""
        row = CaseMessageModel(
            id=message.id,
            case_id=message.case_id,
            related_run_id=message.related_run_id,
            direction=message.direction.value,
            channel=message.channel,
            sender=message.sender,
            content_text=message.content_text,
            content_html=message.content_html,
            external_message_id=message.external_message_id,
            thread_id=message.thread_id,
            attachments_json=json.dumps(
                list(message.attachments),
                ensure_ascii=False,
                sort_keys=True,
            ),
            delivery_status=message.delivery_status,
            context_references_json=json.dumps(
                list(message.context_references),
                ensure_ascii=False,
                sort_keys=True,
            ),
            created_at=message.created_at,
            updated_at=message.updated_at,
        )
        self._session.add(row)
        await self._session.flush()

    async def get_message(
        self, message_id: str
    ) -> CaseMessage | None:
        """Return one message, or ``None``."""
        if not message_id:
            raise ValueError("message_id must be non-empty.")
        stmt = (
            select(CaseMessageModel)
            .where(CaseMessageModel.id == message_id)
            .execution_options(populate_existing=True)
        )
        row = (
            (await self._session.execute(stmt))
            .scalar_one_or_none()
        )
        return self._to_message(row) if row else None

    async def list_messages_for_case(
        self, case_id: str
    ) -> list[CaseMessage]:
        """Return the full timeline of a case, oldest first.

        ``created_at ASC`` matches how the UI renders the thread
        (newest at the bottom). Ties on ``created_at`` (same-second
        inserts) fall back to ``id`` for a stable order.
        """
        if not case_id:
            raise ValueError("case_id must be non-empty.")
        stmt = (
            select(CaseMessageModel)
            .where(CaseMessageModel.case_id == case_id)
            .order_by(
                CaseMessageModel.created_at.asc(),
                CaseMessageModel.id.asc(),
            )
            .execution_options(populate_existing=True)
        )
        rows = (
            (await self._session.execute(stmt))
            .scalars()
            .all()
        )
        return [self._to_message(r) for r in rows]

    async def update_message(self, message: CaseMessage) -> None:
        """Persist all mutable fields of ``message``.

        Called after ``promote_draft_to_outbound`` or
        ``with_delivery_status`` has produced a new entity. Same
        pattern as ``update_case``: the entity carries the new
        ``updated_at``.
        """
        stmt = (
            update(CaseMessageModel)
            .where(CaseMessageModel.id == message.id)
            .values(
                related_run_id=message.related_run_id,
                direction=message.direction.value,
                channel=message.channel,
                sender=message.sender,
                content_text=message.content_text,
                content_html=message.content_html,
                external_message_id=message.external_message_id,
                thread_id=message.thread_id,
                attachments_json=json.dumps(
                    list(message.attachments),
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                delivery_status=message.delivery_status,
                context_references_json=json.dumps(
                    list(message.context_references),
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                updated_at=message.updated_at,
            )
        )
        result = await self._session.execute(stmt)
        if result.rowcount == 0:
            raise ValidationError(
                f"CaseMessage {message.id} not found for update.",
                extra={"message_id": message.id},
            )
        await self._session.flush()

    # ------------------------------------------------------------------
    # Listing (Phase 13 -- operator API)
    # ------------------------------------------------------------------

    async def list_stale_case_ids(
        self,
        *,
        cutoff_iso: str,
        limit: int = 500,
    ) -> list[str]:
        """Return IDs of cases eligible for auto-archive.

        Filters:
          * ``archived_at IS NULL`` -- not already archived
          * ``status IN ('open', 'waiting_customer')`` -- active
          * ``handling_mode = 'bot'`` -- a human-controlled case
            is NEVER archived out from under the operator
          * ``updated_at < cutoff_iso`` -- genuinely idle
          * NOT in a pending/sending outbox delivery -- archiving
            a case with an in-flight send would hide the case
            while the outbox still shows "sending"

        Uses a raw UPDATE inside ``mark_cases_archived`` below to
        avoid re-fetching each Case entity (the batch is small but
        the round-trips add up at scale).
        """
        from omweb.automation.adapters.persistence.models.outbox import (
            OutboxModel,
        )
        from sqlalchemy import select as _select

        pending_subq = (
            _select(OutboxModel.case_id)
            .where(
                OutboxModel.status.in_(("pending", "sending")),
                OutboxModel.case_id.isnot(None),
            )
        )
        stmt = (
            _select(CaseModel.id)
            .where(
                CaseModel.archived_at.is_(None),
                CaseModel.status.in_(
                    ("open", "waiting_customer")
                ),
                CaseModel.handling_mode == "bot",
                CaseModel.updated_at < cutoff_iso,
                CaseModel.id.notin_(pending_subq),
            )
            .limit(limit)
        )
        return list(
            (await self._session.execute(stmt)).scalars().all()
        )

    async def mark_cases_archived(
        self,
        *,
        case_ids: list[str],
        now_iso: str,
    ) -> int:
        """Set ``archived_at`` on the given case IDs (batch UPDATE).

        Returns the number of rows actually updated. Callers
        commit the surrounding transaction.
        """
        if not case_ids:
            return 0
        from sqlalchemy import update as _update

        stmt = (
            _update(CaseModel)
            .where(CaseModel.id.in_(case_ids))
            .values(archived_at=now_iso, updated_at=now_iso)
        )
        result = await self._session.execute(stmt)
        await self._session.flush()
        return int(result.rowcount or 0)

    async def list_cases_enriched(
        self,
        *,
        project_id: str | None = None,
        status: str | None = None,
        contact_id: str | None = None,
        connection_id: str | None = None,
        channel: str | None = None,
        contact_query: str | None = None,
        limit: int = 50,
        include_archived: bool = False,
    ) -> list[CaseWithContact]:
        """Return cases with their contact + connection metadata.

        Joins ``contacts`` and ``connections`` in ONE query so the
        operator UI can render "sender via channel" without an
        N+1 fetch. Identities are still loaded per contact (a
        contact rarely has more than 2) — the join covers the
        common single-identity case in a single query.
        """
        if limit < 1:
            raise ValidationError(
                "limit must be >= 1.", extra={"limit": limit}
            )
        if status is not None and status not in {
            s.value for s in CaseStatus
        }:
            raise ValidationError(
                f"Unknown case status {status!r}.",
                extra={"status": status},
            )

        # Correlated scalar subquery: the channel of the FIRST
        # inbound message in the case. This is the most reliable
        # source for the channel kind -- ``connections`` does not
        # carry it, and looking it up via ``connector_packages``
        # assumes the package row exists (which is not true for
        # fake/test connections).
        first_channel_subq = (
            select(CaseMessageModel.channel)
            .where(CaseMessageModel.case_id == CaseModel.id)
            .where(CaseMessageModel.direction == "inbound")
            .order_by(CaseMessageModel.created_at.asc())
            .limit(1)
            .scalar_subquery()
            .label("first_channel")
        )

        stmt = (
            select(
                CaseModel,
                ContactModel,
                ConnectionModel,
                first_channel_subq,
            )
            .outerjoin(
                ContactModel,
                ContactModel.id == CaseModel.contact_id,
            )
            .outerjoin(
                ConnectionModel,
                ConnectionModel.id == CaseModel.connection_id,
            )
        )
        if not include_archived:
            stmt = stmt.where(CaseModel.archived_at.is_(None))
        if project_id is not None:
            stmt = stmt.where(CaseModel.project_id == project_id)
        if status is not None:
            stmt = stmt.where(CaseModel.status == status)
        if contact_id is not None:
            stmt = stmt.where(CaseModel.contact_id == contact_id)
        if connection_id is not None:
            stmt = stmt.where(CaseModel.connection_id == connection_id)
        if channel:
            stmt = stmt.where(first_channel_subq == channel)
        if contact_query:
            pattern = f"%{contact_query.strip()}%"
            matching_ids = (
                select(ContactModel.id)
                .where(ContactModel.display_name.ilike(pattern))
                .union(
                    select(ContactIdentityModel.contact_id)
                    .where(ContactIdentityModel.value.ilike(pattern))
                )
            )
            stmt = stmt.where(CaseModel.contact_id.in_(matching_ids))

        stmt = (
            stmt.order_by(
                CaseModel.updated_at.desc(),
                CaseModel.id.desc(),
            )
            .limit(limit)
            .execution_options(populate_existing=True)
        )

        rows = (await self._session.execute(stmt)).all()

        results: list[CaseWithContact] = []
        for case_row, contact_row, conn_row, first_channel in rows:
            identities: tuple[dict[str, Any], ...] = ()
            if contact_row is not None:
                identity_rows = await self._load_identities(
                    contact_row.id
                )
                identities = tuple(
                    {
                        "kind": i.kind,
                        "value": i.value,
                        "verified": i.verified,
                        "disabled": i.disabled,
                    }
                    for i in identity_rows
                )

            derived_channel = (
                str(first_channel).strip()
                if first_channel
                else None
            )

            results.append(
                CaseWithContact(
                    case=self._to_case(case_row),
                    contact_display_name=(
                        contact_row.display_name
                        if contact_row is not None
                        else None
                    ),
                    contact_identities=identities,
                    connection_channel_kind=derived_channel,
                    connection_name=(
                        getattr(conn_row, "name", None)
                        if conn_row is not None
                        else None
                    ),
                )
            )
        return results

    async def get_case_enriched(
        self, case_id: str
    ) -> CaseWithContact | None:
        """Single-case variant of ``list_cases_enriched``."""
        if not case_id:
            raise ValueError("case_id must be non-empty.")

        first_channel_subq = (
            select(CaseMessageModel.channel)
            .where(CaseMessageModel.case_id == CaseModel.id)
            .where(CaseMessageModel.direction == "inbound")
            .order_by(CaseMessageModel.created_at.asc())
            .limit(1)
            .scalar_subquery()
            .label("first_channel")
        )

        stmt = (
            select(
                CaseModel,
                ContactModel,
                ConnectionModel,
                first_channel_subq,
            )
            .outerjoin(
                ContactModel,
                ContactModel.id == CaseModel.contact_id,
            )
            .outerjoin(
                ConnectionModel,
                ConnectionModel.id == CaseModel.connection_id,
            )
            .where(CaseModel.id == case_id)
            .execution_options(populate_existing=True)
        )
        row = (await self._session.execute(stmt)).first()
        if row is None:
            return None
        case_row, contact_row, conn_row, first_channel = row
        identities: tuple[dict[str, Any], ...] = ()
        if contact_row is not None:
            identity_rows = await self._load_identities(
                contact_row.id
            )
            identities = tuple(
                {
                    "kind": i.kind,
                    "value": i.value,
                    "verified": i.verified,
                    "disabled": i.disabled,
                }
                for i in identity_rows
            )
        derived_channel = (
            str(first_channel).strip()
            if first_channel
            else None
        )
        return CaseWithContact(
            case=self._to_case(case_row),
            contact_display_name=(
                contact_row.display_name
                if contact_row is not None
                else None
            ),
            contact_identities=identities,
            connection_channel_kind=derived_channel,
            connection_name=(
                getattr(conn_row, "name", None)
                if conn_row is not None
                else None
            ),
        )

    async def list_cases(
        self,
        *,
        project_id: str | None = None,
        status: str | None = None,
        contact_id: str | None = None,
        connection_id: str | None = None,
        limit: int = 50,
        include_archived: bool = False,
    ) -> list[Case]:
        """Return cases newest-first, optionally filtered.

        ``status=None`` means "any status"; the operator UI passes
        an explicit status to build its tabs (open / waiting /
        resolved / closed). Filters compose with AND.

        Ordering is ``updated_at DESC, id DESC`` rather than
        ``created_at``: the support desk sorts by "most recently
        active", which is what an operator actually scans for.
        """
        if limit < 1:
            raise ValidationError(
                "limit must be >= 1.", extra={"limit": limit}
            )
        if status is not None and status not in {
            s.value for s in CaseStatus
        }:
            raise ValidationError(
                f"Unknown case status {status!r}.",
                extra={"status": status},
            )

        stmt = select(CaseModel)
        if not include_archived:
            stmt = stmt.where(CaseModel.archived_at.is_(None))
        if project_id is not None:
            stmt = stmt.where(CaseModel.project_id == project_id)
        if status is not None:
            stmt = stmt.where(CaseModel.status == status)
        if contact_id is not None:
            stmt = stmt.where(CaseModel.contact_id == contact_id)
        if connection_id is not None:
            stmt = stmt.where(
                CaseModel.connection_id == connection_id
            )
        stmt = (
            stmt.order_by(
                CaseModel.updated_at.desc(),
                CaseModel.id.desc(),
            )
            .limit(limit)
            .execution_options(populate_existing=True)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._to_case(r) for r in rows]

    async def list_contacts(
        self,
        *,
        project_id: str | None = None,
        merged: bool = False,
        limit: int = 50,
    ) -> list[Contact]:
        """Return contacts newest-first, with identities loaded.

        ``merged=False`` is the default because a merged contact is
        a forwarding stub: it appears only when the caller is
        chasing an old identity, never in the contacts browser.

        Identities are loaded per contact (one query each -- the
        contact list is bounded by ``limit`` and the extra queries
        are trivial on SQLite). A JOIN-based loader would be a
        premature optimization for a single-operator desk.
        """
        if limit < 1:
            raise ValidationError(
                "limit must be >= 1.", extra={"limit": limit}
            )

        stmt = select(ContactModel)
        if project_id is not None:
            stmt = stmt.where(ContactModel.project_id == project_id)
        if merged:
            stmt = stmt.where(ContactModel.merged_into.is_not(None))
        else:
            stmt = stmt.where(ContactModel.merged_into.is_(None))
        stmt = (
            stmt.order_by(
                ContactModel.created_at.desc(),
                ContactModel.id.desc(),
            )
            .limit(limit)
            .execution_options(populate_existing=True)
        )
        rows = (await self._session.execute(stmt)).scalars().all()

        contacts: list[Contact] = []
        for row in rows:
            identities = await self._load_identities(row.id)
            contacts.append(self._to_contact(row, identities))
        return contacts

    # ------------------------------------------------------------------
    # DTO conversion
    # ------------------------------------------------------------------

    async def _load_identities(
        self, contact_id: str
    ) -> tuple[ContactIdentity, ...]:
        """Load all identity rows for one contact as value objects."""
        stmt = (
            select(ContactIdentityModel)
            .where(ContactIdentityModel.contact_id == contact_id)
            .order_by(ContactIdentityModel.created_at.asc())
            .execution_options(populate_existing=True)
        )
        rows = (
            (await self._session.execute(stmt))
            .scalars()
            .all()
        )
        return tuple(self._to_identity(r) for r in rows)

    @staticmethod
    def _to_identity(
        row: ContactIdentityModel,
    ) -> ContactIdentity:
        return ContactIdentity(
            kind=row.kind,
            value=row.value,
            verified=bool(row.verified),
            disabled=bool(row.disabled),
        )

    @staticmethod
    def _to_contact(
        row: ContactModel,
        identities: tuple[ContactIdentity, ...],
    ) -> Contact:
        try:
            metadata = (
                json.loads(row.metadata_json)
                if row.metadata_json
                else {}
            )
        except Exception as exc:
            logger.warning(
                "support_repo.contact_metadata_parse_failed",
                extra={
                    "contact_id": row.id,
                    "error": str(exc),
                },
            )
            metadata = {}
        if not isinstance(metadata, dict):
            metadata = {}

        return Contact(
            id=row.id,
            project_id=row.project_id,
            display_name=row.display_name,
            identities=identities,
            merged_into=row.merged_into,
            consent_state=row.consent_state,
            metadata=metadata,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    @staticmethod
    def _to_case(row: CaseModel) -> Case:
        try:
            metadata = (
                json.loads(row.metadata_json)
                if row.metadata_json
                else {}
            )
        except Exception as exc:
            logger.warning(
                "support_repo.case_metadata_parse_failed",
                extra={"case_id": row.id, "error": str(exc)},
            )
            metadata = {}
        if not isinstance(metadata, dict):
            metadata = {}

        return Case(
            id=row.id,
            project_id=row.project_id,
            contact_id=row.contact_id,
            connection_id=row.connection_id,
            external_thread_key=row.external_thread_key,
            status=CaseStatus(row.status),
            priority=row.priority,
            subject=row.subject,
            category=row.category,
            assigned_to=row.assigned_to,
            resolved_at=row.resolved_at,
            closed_at=row.closed_at,
            # Defensive: pre-migration rows or a manual insert that
            # bypassed the server_default could have NULL. The
            # domain requires a non-empty value, so we coerce to
            # "bot" (the historical behaviour before this column
            # existed).
            handling_mode=(row.handling_mode or "bot"),
            handling_mode_updated_at=(
                row.handling_mode_updated_at
            ),
            sla_expires_at=row.sla_expires_at,
            archived_at=row.archived_at,
            metadata=metadata,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    @staticmethod
    def _to_message(row: CaseMessageModel) -> CaseMessage:
        def _load_list(raw: str | None) -> tuple[dict, ...]:
            if not raw:
                return ()
            try:
                parsed = json.loads(raw)
            except Exception:
                return ()
            if not isinstance(parsed, list):
                return ()
            return tuple(
                item for item in parsed if isinstance(item, dict)
            )

        return CaseMessage(
            id=row.id,
            case_id=row.case_id,
            direction=MessageDirection(row.direction),
            channel=row.channel,
            sender=row.sender,
            content_text=row.content_text,
            content_html=row.content_html,
            external_message_id=row.external_message_id,
            thread_id=row.thread_id,
            attachments=_load_list(row.attachments_json),
            delivery_status=row.delivery_status,
            related_run_id=row.related_run_id,
            context_references=_load_list(
                row.context_references_json
            ),
            created_at=row.created_at,
            updated_at=row.updated_at,
        )


__all__ = ["SqlSupportRepository"]
