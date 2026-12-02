# backend/omweb/automation/adapters/persistence/models/accounting.py

"""SQLAlchemy models for the accounting bounded context.

Two tables:

  * ``usage_ledger``        -- append-only consumption record
  * ``budget_reservations`` -- pre-call reservations

Design notes
------------

1. **No ``TimestampMixin``, no ``RevisionMixin``.**

   Both tables use explicit ``created_at`` / ``recorded_at``
   columns set by the caller (time is injected, never read from
   a clock inside the ORM layer). Optimistic concurrency is not
   applicable: ``usage_ledger`` is append-only, and
   ``budget_reservations`` transitions through a small
   state machine (pending -> settled | released) guarded by the
   repository's WHERE clauses.

2. **No FK to ``automations``.**

   See the migration's design note 2. Automation soft-deletes;
   usage history must survive. ``automation_id`` stays as a
   plain indexed column.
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
    UUID_STR,
)


# ---------------------------------------------------------------------------
# usage_ledger
# ---------------------------------------------------------------------------


class UsageLedgerModel(Base, IdMixin):
    """One row per settled AI step (append-only)."""

    __tablename__ = "usage_ledger"

    run_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    automation_id: Mapped[str] = mapped_column(
        String(36), nullable=False
    )
    step_id: Mapped[str | None] = mapped_column(
        String(120), nullable=True
    )
    provider_id: Mapped[str | None] = mapped_column(
        String(120), nullable=True
    )
    model_id: Mapped[str | None] = mapped_column(
        String(200), nullable=True
    )
    input_tokens: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    output_tokens: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    total_tokens: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    recorded_at: Mapped[str] = mapped_column(
        ISO_TS, nullable=False
    )
    metadata_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}"
    )

    __table_args__ = (
        Index("ix_usage_ledger_run_id", "run_id"),
        Index(
            "ix_usage_ledger_automation_recorded",
            "automation_id",
            "recorded_at",
        ),
        Index("ix_usage_ledger_recorded_at", "recorded_at"),
    )


# ---------------------------------------------------------------------------
# budget_reservations
# ---------------------------------------------------------------------------


class BudgetReservationModel(Base, IdMixin):
    """One row per pre-call reservation.

    State transitions:

        pending --(settle)--> settled
        pending --(release)--> released
        pending --(expired cleanup)--> released

    ``settled`` and ``released`` are terminal. A row is never
    transitioned twice; the repository's WHERE clauses enforce
    this (``WHERE status = 'pending'``).
    """

    __tablename__ = "budget_reservations"

    run_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    automation_id: Mapped[str] = mapped_column(
        String(36), nullable=False
    )
    step_id: Mapped[str] = mapped_column(
        String(120), nullable=False
    )
    reserved_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False
    )
    consumed_tokens: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending"
    )
    created_at: Mapped[str] = mapped_column(
        ISO_TS, nullable=False
    )
    expires_at: Mapped[str] = mapped_column(
        ISO_TS, nullable=False
    )
    settled_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )

    __table_args__ = (
        Index(
            "ix_budget_reservations_run_status",
            "run_id",
            "status",
        ),
        Index(
            "ix_budget_reservations_status_expires",
            "status",
            "expires_at",
        ),
    )
