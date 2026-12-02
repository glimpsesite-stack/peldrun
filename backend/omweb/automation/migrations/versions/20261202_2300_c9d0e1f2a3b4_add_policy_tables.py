# backend/omweb/automation/migrations/versions/20261202_2300_c9d0e1f2a3b4_add_policy_tables.py

"""add policy broker tables (policies, decisions, approvals)

Revision ID: c9d0e1f2a3b4
Revises: b8c9d0e1f2a3
Create Date: 2026-12-02 23:00:00.000000

Introduces the Policy Broker schema required by Phase 9. The
broker is the deterministic gatekeeper between the Workflow
Engine and every external action:

  * policies  -- declarative rules scoped to automation, project,
                 or global. Rules live in ``rules_json`` as an
                 ordered list of ``{action_type, decision, reason}``
                 entries. A future Phase may extract them into a
                 separate ``policy_rules`` table, but for the MVP
                 JSON is simpler and equally auditable (the whole
                 document is snapshotted on each decision).

  * decisions -- append-only audit trail of every broker call.
                 One row per ``authorize_action`` invocation,
                 regardless of outcome. Backs the plan's
                 §40/§41 audit requirements and the future
                 ``decisions_total`` metric.

  * approvals -- human-in-the-loop requests. Created when a
                 decision is ``require_approval``; transitions
                 through ``pending -> approved|denied|expired``.
                 The broker checks for a matching approval on
                 subsequent calls so an APPROVED action is not
                 re-requested.

Design notes:

1. **No ``policy_rules`` table.**

   See the module docstring. Rules are a JSON array inside
   ``policies.rules_json``. The broker evaluates rules
   top-to-bottom, first-match-wins. Adding a rule is a JSON
   edit; auditing a decision records the exact rules document
   that fired (embedded in ``decisions.reason_detail_json``).

2. **``decisions`` is append-only.**

   One row per call. No updates, no deletes (retention pass
   handles purging in a later phase). This is the audit-grade
   shape the plan requires (§41 "منع البيانات الخارجية من
   تغيير Policy" -- we need proof of what was actually seen).

3. **``approvals`` are scoped by ``decision_id``, not
   ``run_id``.**

   A run can produce multiple require_approval decisions; each
   gets its own approval request. Tying approvals to decisions
   (not directly to runs) makes "what was approved and on what
   basis" a single FK traversal.
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c9d0e1f2a3b4"
down_revision: Union[str, Sequence[str], None] = "b8c9d0e1f2a3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ------------------------------------------------------------------
    # policies
    # ------------------------------------------------------------------
    op.create_table(
        "policies",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column(
            "scope_type",
            sa.String(20),
            nullable=False,
            server_default="automation",
        ),
        sa.Column(
            "scope_id",
            sa.String(120),
            nullable=True,
        ),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column(
            "enabled",
            sa.Integer(),
            nullable=False,
            server_default="1",
        ),
        sa.Column(
            "rules_json",
            sa.Text(),
            nullable=False,
            server_default="[]",
        ),
        sa.Column("created_at", sa.String(30), nullable=False),
        sa.Column("updated_at", sa.String(30), nullable=False),
        sa.Column(
            "revision",
            sa.Integer(),
            nullable=False,
            server_default="1",
        ),
    )
    op.create_index(
        "ix_policies_scope",
        "policies",
        ["scope_type", "scope_id"],
    )

    # ------------------------------------------------------------------
    # decisions
    # ------------------------------------------------------------------
    op.create_table(
        "decisions",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column(
            "run_id",
            sa.String(36),
            sa.ForeignKey("runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("automation_id", sa.String(36), nullable=False),
        sa.Column("action_type", sa.String(120), nullable=False),
        sa.Column("action_ref", sa.String(200), nullable=True),
        sa.Column(
            "decision",
            sa.String(30),
            nullable=False,
        ),
        sa.Column("reason_code", sa.String(60), nullable=False),
        sa.Column(
            "reason_detail_json",
            sa.Text(),
            nullable=False,
            server_default="{}",
        ),
        sa.Column(
            "policy_id",
            sa.String(36),
            sa.ForeignKey(
                "policies.id", ondelete="SET NULL"
            ),
            nullable=True,
        ),
        sa.Column("created_at", sa.String(30), nullable=False),
    )
    op.create_index(
        "ix_decisions_run_id", "decisions", ["run_id"]
    )
    op.create_index(
        "ix_decisions_automation_created",
        "decisions",
        ["automation_id", "created_at"],
    )

    # ------------------------------------------------------------------
    # approvals
    # ------------------------------------------------------------------
    op.create_table(
        "approvals",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column(
            "decision_id",
            sa.String(36),
            sa.ForeignKey(
                "decisions.id", ondelete="CASCADE"
            ),
            nullable=False,
        ),
        sa.Column(
            "run_id",
            sa.String(36),
            sa.ForeignKey("runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("automation_id", sa.String(36), nullable=False),
        sa.Column("action_type", sa.String(120), nullable=False),
        sa.Column(
            "action_payload_json",
            sa.Text(),
            nullable=False,
            server_default="{}",
        ),
        sa.Column(
            "status",
            sa.String(20),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("requested_at", sa.String(30), nullable=False),
        sa.Column("expires_at", sa.String(30), nullable=False),
        sa.Column("decided_at", sa.String(30), nullable=True),
        sa.Column("decided_by", sa.String(200), nullable=True),
        sa.Column("reason", sa.String(500), nullable=True),
    )
    op.create_index(
        "ix_approvals_status_expires",
        "approvals",
        ["status", "expires_at"],
    )
    op.create_index(
        "ix_approvals_decision_id",
        "approvals",
        ["decision_id"],
    )
    op.create_index(
        "ix_approvals_run_id",
        "approvals",
        ["run_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_approvals_run_id", table_name="approvals"
    )
    op.drop_index(
        "ix_approvals_decision_id", table_name="approvals"
    )
    op.drop_index(
        "ix_approvals_status_expires", table_name="approvals"
    )
    op.drop_table("approvals")

    op.drop_index(
        "ix_decisions_automation_created",
        table_name="decisions",
    )
    op.drop_index(
        "ix_decisions_run_id", table_name="decisions"
    )
    op.drop_table("decisions")

    op.drop_index(
        "ix_policies_scope", table_name="policies"
    )
    op.drop_table("policies")
