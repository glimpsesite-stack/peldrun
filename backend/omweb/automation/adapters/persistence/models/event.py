# backend/omweb/automation/adapters/persistence/models/event.py

"""SQLAlchemy models for the Event Intake layer (Phase 11.5).

Two tables: ``inbox_events`` (received events, deduplicated by
``(connection_id, external_event_id)``) and
``event_subscriptions`` (declarative event -> automation wiring).

Design notes:

1. **No ``RevisionMixin`` on either table.**

   ``inbox_events`` is a queue-like row whose state transitions
   are enforced by ``UPDATE ... WHERE status = <expected>`` --
   the same pattern the durable queue uses (see ``queue.py``).
   ``event_subscriptions`` has no concurrent-edit surface; the
   Phase 15 UI edits subscriptions through a single-operator
   endpoint that does not need optimistic concurrency.

2. **``payload_json`` is the full normalized payload.**

   For events originating from a channel (Telegram message,
   email arrival), this is the JSON-serialized
   ``InboundMessage``. For generic webhooks, it is the
   caller-supplied dict. The worker's dispatch step reads
   specific fields from it based on ``event_type``.

3. **``event_subscriptions.event_type`` NULL is wildcard.**

   A subscription with ``event_type IS NULL`` matches every
   event on the same ``connection_id``. The use case
   (``find_matching_subscriptions``) implements the wildcard
   lookup; the DB does not need a magic string.
"""

from __future__ import annotations

from sqlalchemy import (
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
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
# inbox_events
# ---------------------------------------------------------------------------


class InboxEventModel(Base, IdMixin, TimestampMixin):
    """One row per inbound event received from a channel."""

    __tablename__ = "inbox_events"

    connection_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("connections.id", ondelete="RESTRICT"),
        nullable=False,
    )
    external_event_id: Mapped[str] = mapped_column(
        String(200), nullable=False
    )
    event_type: Mapped[str] = mapped_column(
        String(100), nullable=False
    )
    payload_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending"
    )
    attempt: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3
    )
    available_at: Mapped[str] = mapped_column(
        ISO_TS, nullable=False
    )
    lease_owner: Mapped[str | None] = mapped_column(
        String(120), nullable=True
    )
    lease_expires_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )
    processed_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )
    error_json: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )

    __table_args__ = (
        Index(
            "uq_inbox_events_connection_external",
            "connection_id",
            "external_event_id",
            unique=True,
        ),
        Index(
            "ix_inbox_events_pickup",
            "status",
            "available_at",
        ),
        Index(
            "ix_inbox_events_expiry",
            "status",
            "lease_expires_at",
        ),
        Index(
            "ix_inbox_events_event_type",
            "event_type",
            "status",
        ),
    )


# ---------------------------------------------------------------------------
# event_subscriptions
# ---------------------------------------------------------------------------


class EventSubscriptionModel(Base, IdMixin, TimestampMixin):
    """One row per (automation, event_type, connection) tuple."""

    __tablename__ = "event_subscriptions"

    automation_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("automations.id", ondelete="CASCADE"),
        nullable=False,
    )
    project_id: Mapped[str | None] = mapped_column(
        UUID_STR, nullable=True
    )
    event_type: Mapped[str | None] = mapped_column(
        String(100), nullable=True
    )
    connection_id: Mapped[str | None] = mapped_column(
        UUID_STR,
        ForeignKey("connections.id", ondelete="SET NULL"),
        nullable=True,
    )
    enabled: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1
    )

    __table_args__ = (
        Index(
            "uq_event_subs_automation_event_connection",
            "automation_id",
            "event_type",
            "connection_id",
            unique=True,
        ),
        Index(
            "ix_event_subscriptions_event_type",
            "event_type",
            "enabled",
        ),
        Index(
            "ix_event_subscriptions_connection_id",
            "connection_id",
        ),
    )


__all__ = ["EventSubscriptionModel", "InboxEventModel"]
