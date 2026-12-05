# backend/omweb/automation/adapters/persistence/models/delivery.py

"""SQLAlchemy models for the transactional outbox.

Two tables: ``outbox`` (one row per outbound intent) and
``delivery_attempts`` (one row per dispatch attempt).

Design notes
------------

1. **``outbox`` does NOT use ``RevisionMixin``.** Concurrent edits
   of an outbox row are not a concern -- the row is claimed by
   exactly one worker at a time via the lease. Adding a revision
   column would only produce false positives on every legitimate
   UPDATE (claim, heartbeat, complete, fail, recover).

2. **``outbox.status`` transitions are enforced in SQL, not just
   in the repository.** Every UPDATE issued by
   ``SqlOutboxRepository`` carries ``WHERE status = :expected``,
   so a replayed worker cannot resurrect a terminal item or
   resurrect a ``dead`` row. See the port's state machine
   (``ports/delivery.py``).

3. **``delivery_attempts`` is append-only.** The rows carry
   forensic detail of every attempt; ``outbox.last_error_json``
   only retains the most recent. Both survive retention. No
   UPDATE, no DELETE by code -- only a future retention pass
   purges them in bulk.

4. **No ``relationship()``.** Per ADR-005, relationships are
   expressed as plain FKs and joined explicitly in the
   repository.
"""

from __future__ import annotations

from sqlalchemy import (
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from omweb.automation.shared.db.base import (
    Base,
    IdMixin,
    ISO_TS,
    TimestampMixin,
    UUID_STR,
)


# ---------------------------------------------------------------------------
# outbox
# ---------------------------------------------------------------------------


class OutboxModel(Base, IdMixin, TimestampMixin):
    """One row per outbound delivery intent.

    See ``ports/delivery.py`` for the DTO shape. This model is the
    storage side of the same contract.
    """

    __tablename__ = "outbox"

    # Exactly one of run_id / case_id identifies the origin of the
    # delivery. The XOR is enforced by
    # ``application/delivery/enqueue.py``: run-scoped items come from
    # a workflow step, case-scoped items from a manual operator reply
    # (Phase 13).
    run_id: Mapped[str | None] = mapped_column(
        UUID_STR,
        ForeignKey("runs.id", ondelete="CASCADE"),
        nullable=True,
    )
    case_id: Mapped[str | None] = mapped_column(
        UUID_STR,
        ForeignKey("cases.id", ondelete="CASCADE"),
        nullable=True,
    )
    connection_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("connections.id", ondelete="RESTRICT"),
        nullable=False,
    )
    channel_kind: Mapped[str] = mapped_column(
        String(20), nullable=False
    )
    payload_json: Mapped[str] = mapped_column(
        Text, nullable=False
    )
    idempotency_key: Mapped[str] = mapped_column(
        String(128), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending"
    )
    available_at: Mapped[str] = mapped_column(
        ISO_TS, nullable=False
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3
    )
    lease_owner: Mapped[str | None] = mapped_column(
        String(120), nullable=True
    )
    lease_expires_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )
    last_error_json: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    external_message_id: Mapped[str | None] = mapped_column(
        String(200), nullable=True
    )
    sent_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )

    __table_args__ = (
        UniqueConstraint(
            "idempotency_key",
            name="uq_outbox_idempotency_key",
        ),
        Index(
            "ix_outbox_pickup",
            "status",
            "available_at",
        ),
        Index(
            "ix_outbox_expiry",
            "status",
            "lease_expires_at",
        ),
        Index("ix_outbox_connection", "connection_id"),
        Index("ix_outbox_run_id", "run_id"),
        Index("ix_outbox_case_id", "case_id"),
    )


# ---------------------------------------------------------------------------
# delivery_attempts
# ---------------------------------------------------------------------------


class DeliveryAttemptModel(Base, IdMixin):
    """Append-only row per dispatch attempt of an outbox item."""

    __tablename__ = "delivery_attempts"

    outbox_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("outbox.id", ondelete="CASCADE"),
        nullable=False,
    )
    attempt_number: Mapped[int] = mapped_column(
        Integer, nullable=False
    )
    started_at: Mapped[str] = mapped_column(
        ISO_TS, nullable=False
    )
    finished_at: Mapped[str] = mapped_column(
        ISO_TS, nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False
    )
    error_code: Mapped[str | None] = mapped_column(
        String(80), nullable=True
    )
    error_message: Mapped[str | None] = mapped_column(
        String(500), nullable=True
    )
    external_message_id: Mapped[str | None] = mapped_column(
        String(200), nullable=True
    )

    __table_args__ = (
        UniqueConstraint(
            "outbox_id",
            "attempt_number",
            name="uq_delivery_attempts_outbox_number",
        ),
        Index(
            "ix_delivery_attempts_outbox_id",
            "outbox_id",
        ),
    )
