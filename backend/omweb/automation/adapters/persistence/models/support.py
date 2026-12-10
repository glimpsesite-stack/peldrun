# backend/omweb/automation/adapters/persistence/models/support.py

"""SQLAlchemy models for the Support Application.

Four tables backing the domain entities defined in
``domain/support/``. This package does NOT introduce any new
domain concept -- every column mirrors an attribute on the
corresponding frozen dataclass, plus the timestamp columns the
rest of the codebase uses for audit.

Design notes:

1. **No ``RevisionMixin`` on any of these models.** The domain
   entities deliberately omit a revision field: ``Contact``
   expresses lifecycle via ``merged_into`` only, and ``Case``
   transitions are validated by ``lifecycle.assert_case_transition``
   at the application layer. Adding a revision column here would
   create a DB column the domain never reads -- the exact bug
   class ADR-001 / ADR-005 warn about.

2. **``ContactIdentityModel`` carries ``created_at`` / ``updated_at``
   for audit only.** The domain ``ContactIdentity`` value object
   has no timestamps -- it is embedded in ``Contact.identities``
   as a tuple. The repository maps the identity columns to a
   plain ``ContactIdentity`` value object on read; the
   timestamps are used by Phase 15 verification workflows.

3. **Partial UNIQUE on ``(kind, value) WHERE disabled = 0``.**
   Mirrors the value object's docstring: re-using a disabled
   identity is allowed, but two active identities cannot collide
   on the same ``(kind, value)`` pair.

4. **No ``relationship()`` anywhere.** ADR-005.
"""

from __future__ import annotations

from sqlalchemy import (
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from omweb.automation.shared.db.base import (
    Base,
    IdMixin,
    ISO_TS,
    JSON_TEXT,
    TimestampMixin,
    UUID_STR,
)


# ---------------------------------------------------------------------------
# contacts
# ---------------------------------------------------------------------------


class ContactModel(Base, IdMixin, TimestampMixin):
    """One row per contact (person or entity known to support).

    ``merged_into`` is a self-referencing FK: after a merge, the
    source row points at the surviving contact. Queries that need
    "the current contact for this identity" follow the link.
    """

    __tablename__ = "contacts"

    project_id: Mapped[str | None] = mapped_column(
        UUID_STR, nullable=True
    )
    display_name: Mapped[str | None] = mapped_column(
        String(200), nullable=True
    )
    merged_into: Mapped[str | None] = mapped_column(
        UUID_STR,
        ForeignKey("contacts.id", ondelete="SET NULL"),
        nullable=True,
    )
    consent_state: Mapped[str | None] = mapped_column(
        String(40), nullable=True
    )
    metadata_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False, default="{}"
    )

    __table_args__ = (
        Index("ix_contacts_project_id", "project_id"),
        Index("ix_contacts_merged_into", "merged_into"),
    )


# ---------------------------------------------------------------------------
# contact_identities
# ---------------------------------------------------------------------------


class ContactIdentityModel(Base, IdMixin, TimestampMixin):
    """One row per external identifier a contact uses.

    Column names match the ``ContactIdentity`` value object
    (``kind``, ``value``, ``verified``, ``disabled``). The
    ``verified`` and ``disabled`` flags are stored as integers
    (SQLite convention -- see ``connector.enabled`` for the same
    pattern).
    """

    __tablename__ = "contact_identities"

    contact_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("contacts.id", ondelete="CASCADE"),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(
        String(40), nullable=False
    )
    value: Mapped[str] = mapped_column(
        String(320), nullable=False
    )
    verified: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    disabled: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )

    __table_args__ = (
        Index(
            "ix_contact_identities_contact_id",
            "contact_id",
        ),
        # Partial UNIQUE: active identities only.
        Index(
            "uq_contact_identities_active_kind_value",
            "kind",
            "value",
            unique=True,
            sqlite_where=text("disabled = 0"),
        ),
    )


# ---------------------------------------------------------------------------
# cases
# ---------------------------------------------------------------------------


class CaseModel(Base, IdMixin, TimestampMixin):
    """One row per support case.

    ``connection_id`` and ``external_thread_key`` are NOT NULL --
    a case always originates from a specific channel connection
    and a specific thread within it (plan v2.0 §29).

    ``priority`` default matches ``new_case``: ``"normal"``. The
    domain's allowed values are ``low``, ``normal``, ``high``,
    ``urgent``.
    """

    __tablename__ = "cases"

    project_id: Mapped[str | None] = mapped_column(
        UUID_STR, nullable=True
    )
    contact_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("contacts.id", ondelete="RESTRICT"),
        nullable=False,
    )
    connection_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("connections.id", ondelete="RESTRICT"),
        nullable=False,
    )
    external_thread_key: Mapped[str] = mapped_column(
        String(200), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(30), nullable=False
    )
    priority: Mapped[str] = mapped_column(
        String(20), nullable=False, default="normal"
    )
    subject: Mapped[str | None] = mapped_column(
        String(500), nullable=True
    )
    category: Mapped[str | None] = mapped_column(
        String(100), nullable=True
    )
    assigned_to: Mapped[str | None] = mapped_column(
        String(200), nullable=True
    )
    resolved_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )
    closed_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )
    # Who is currently driving the conversation.
    #   "bot"   -- automation answers inbound messages
    #   "human" -- a human operator has taken over
    # The server_default ensures the migration is safe on existing
    # rows; the domain also defaults to "bot" when constructing a
    # fresh Case.
    handling_mode: Mapped[str] = mapped_column(
        String(20), nullable=False, default="bot",
        server_default="bot",
    )
    # ISO 8601 UTC of the last handling_mode change. NULL until the
    # first switch (a fresh case created as "bot" has never been
    # switched; a fresh case created as "human" is a rare explicit
    # choice that we do not timestamp here -- the application layer
    # may set it when calling with_handling_mode during creation).
    handling_mode_updated_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )
    # When handling_mode == "human", the instant at which the bot
    # resumes automatically. NULL means "no SLA" (human keeps the
    # case indefinitely). Cleared automatically when handling_mode
    # returns to "bot".
    sla_expires_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )
    # Set by CaseArchiveWorker when a case has been idle longer
    # than ``case_auto_archive_after_hours`` AND auto-archive is
    # enabled. NULL means "live case, shown in the active view".
    # A dedicated partial index lives on the migration so the
    # worker's "stale candidates" query is O(log n).
    archived_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )
    metadata_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False, default="{}"
    )

    __table_args__ = (
        Index(
            "ix_cases_project_status",
            "project_id",
            "status",
        ),
        Index(
            "ix_cases_contact_status",
            "contact_id",
            "status",
        ),
        Index(
            "ix_cases_thread_key",
            "project_id",
            "external_thread_key",
        ),
        Index("ix_cases_connection_id", "connection_id"),
    )


# ---------------------------------------------------------------------------
# case_messages
# ---------------------------------------------------------------------------


class CaseMessageModel(Base, IdMixin, TimestampMixin):
    """One row per message in a case timeline.

    ``direction`` uses ``domain.automation.status.MessageDirection``
    values. ``content_text`` is always required; ``content_html``
    is optional and only set for outbound messages that need rich
    rendering.

    ``external_message_id`` is required by the domain for
    INBOUND/OUTBOUND rows (deduplication), but stays nullable in
    the DB because DRAFT/INTERNAL_NOTE/SYSTEM_EVENT rows have
    none. The domain's ``__post_init__`` enforces the conditional
    requirement; the DB does not attempt to.
    """

    __tablename__ = "case_messages"

    case_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("cases.id", ondelete="CASCADE"),
        nullable=False,
    )
    related_run_id: Mapped[str | None] = mapped_column(
        UUID_STR,
        ForeignKey("runs.id", ondelete="SET NULL"),
        nullable=True,
    )
    direction: Mapped[str] = mapped_column(
        String(20), nullable=False
    )
    channel: Mapped[str] = mapped_column(
        String(20), nullable=False
    )
    sender: Mapped[str] = mapped_column(
        String(200), nullable=False
    )
    content_text: Mapped[str] = mapped_column(
        Text, nullable=False, default=""
    )
    content_html: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    external_message_id: Mapped[str | None] = mapped_column(
        String(200), nullable=True
    )
    thread_id: Mapped[str | None] = mapped_column(
        String(200), nullable=True
    )
    attachments_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False, default="[]"
    )
    delivery_status: Mapped[str | None] = mapped_column(
        String(20), nullable=True
    )
    context_references_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False, default="[]"
    )

    __table_args__ = (
        Index(
            "ix_case_messages_case_created",
            "case_id",
            "created_at",
        ),
        Index(
            "ix_case_messages_external_message_id",
            "external_message_id",
        ),
        Index(
            "ix_case_messages_related_run_id",
            "related_run_id",
        ),
    )


__all__ = [
    "CaseMessageModel",
    "CaseModel",
    "ContactIdentityModel",
    "ContactModel",
]
