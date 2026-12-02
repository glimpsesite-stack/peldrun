# backend/omweb/automation/adapters/persistence/models/policy.py

"""SQLAlchemy models for the Policy Broker.

Three tables: ``policies`` (declarative rules),
``decisions`` (append-only audit trail), ``approvals``
(human-in-the-loop requests).

Design notes
------------

1. **``policies.rules_json`` is a JSON array.**

   Each entry: ``{"action_type": str, "decision": "allow"|"deny"|
   "require_approval", "reason": str}``. The broker evaluates
   top-to-bottom, first-match-wins. Storing rules as JSON keeps
   the schema simple for the MVP. A future migration can extract
   them into ``policy_rules`` if the UI needs per-rule foreign
   keys or query-by-rule-kind.

2. **``decisions`` carries the exact rules snapshot.**

   ``reason_detail_json`` includes the policy rules that were in
   effect at evaluation time, so a later edit to
   ``policies.rules_json`` cannot retroactively change what the
   audit trail says happened.

3. **``approvals.status`` is a small string state machine.**

   pending -> approved | denied | expired. Terminal states are
   immutable; the repository's UPDATE clauses carry
   ``WHERE status = 'pending'`` to guard against double
   decisions.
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
    RevisionMixin,
    TimestampMixin,
    UUID_STR,
)


# ---------------------------------------------------------------------------
# policies
# ---------------------------------------------------------------------------


class PolicyModel(Base, IdMixin, TimestampMixin, RevisionMixin):
    """One row per policy document.

    ``scope_type``: ``automation`` | ``project`` | ``global``.
    ``scope_id``: the target id; ``None`` for ``global``.

    Multiple policies may exist for the same scope. The broker
    evaluates them in the order returned by the repository
    (newest first), stopping at the first rule whose
    ``action_type`` matches the request.
    """

    __tablename__ = "policies"

    scope_type: Mapped[str] = mapped_column(
        String(20), nullable=False, default="automation"
    )
    scope_id: Mapped[str | None] = mapped_column(
        String(120), nullable=True
    )
    name: Mapped[str] = mapped_column(
        String(200), nullable=False
    )
    enabled: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1
    )
    rules_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]"
    )

    __table_args__ = (
        Index(
            "ix_policies_scope", "scope_type", "scope_id"
        ),
    )


# ---------------------------------------------------------------------------
# decisions
# ---------------------------------------------------------------------------


class DecisionModel(Base, IdMixin):
    """Append-only audit row for every broker call."""

    __tablename__ = "decisions"

    run_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    automation_id: Mapped[str] = mapped_column(
        String(36), nullable=False
    )
    action_type: Mapped[str] = mapped_column(
        String(120), nullable=False
    )
    action_ref: Mapped[str | None] = mapped_column(
        String(200), nullable=True
    )
    decision: Mapped[str] = mapped_column(
        String(30), nullable=False
    )
    reason_code: Mapped[str] = mapped_column(
        String(60), nullable=False
    )
    reason_detail_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}"
    )
    policy_id: Mapped[str | None] = mapped_column(
        UUID_STR,
        ForeignKey("policies.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[str] = mapped_column(
        ISO_TS, nullable=False
    )

    __table_args__ = (
        Index("ix_decisions_run_id", "run_id"),
        Index(
            "ix_decisions_automation_created",
            "automation_id",
            "created_at",
        ),
    )


# ---------------------------------------------------------------------------
# approvals
# ---------------------------------------------------------------------------


class ApprovalModel(Base, IdMixin):
    """One row per human-in-the-loop request."""

    __tablename__ = "approvals"

    decision_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("decisions.id", ondelete="CASCADE"),
        nullable=False,
    )
    run_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    automation_id: Mapped[str] = mapped_column(
        String(36), nullable=False
    )
    action_type: Mapped[str] = mapped_column(
        String(120), nullable=False
    )
    action_payload_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}"
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending"
    )
    requested_at: Mapped[str] = mapped_column(
        ISO_TS, nullable=False
    )
    expires_at: Mapped[str] = mapped_column(
        ISO_TS, nullable=False
    )
    decided_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )
    decided_by: Mapped[str | None] = mapped_column(
        String(200), nullable=True
    )
    reason: Mapped[str | None] = mapped_column(
        String(500), nullable=True
    )

    __table_args__ = (
        Index(
            "ix_approvals_status_expires",
            "status",
            "expires_at",
        ),
        Index("ix_approvals_decision_id", "decision_id"),
        Index("ix_approvals_run_id", "run_id"),
    )
