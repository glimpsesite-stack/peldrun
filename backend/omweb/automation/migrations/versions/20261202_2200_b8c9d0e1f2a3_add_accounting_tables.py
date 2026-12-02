# backend/omweb/automation/migrations/versions/20261202_2200_b8c9d0e1f2a3_add_accounting_tables.py

"""add accounting tables (usage_ledger, budget_reservations)

Revision ID: b8c9d0e1f2a3
Revises: a7b8c9d0e1f2
Create Date: 2026-12-02 22:00:00.000000

Introduces the budget/usage accounting layer required by Phase 9
(Policy Broker). The two tables back the reservation pattern:

  * ``budget_reservations`` -- one row per AI step attempt. Created
    before the model call (reserving an estimated token budget),
    settled (or released) after. Enforces the concurrency-safe
    "no more than N tokens reserved at once per run" invariant.

  * ``usage_ledger`` -- append-only record of every consumed token
    once a step settles. Backs the daily budget aggregation and
    the per-run/monthly audit trail the plan requires (§4.5,
    §69).

Design notes:

1. **Both tables are append-only.**

   Reservations move between states (pending -> settled/released)
   but are never deleted -- the retention policy in a later phase
   may purge old rows in bulk, but no code path issues DELETE.
   ``usage_ledger`` rows are never updated after insert. This is
   the correct shape for an audit-grade ledger.

2. **No FK to ``automations`` on either table.**

   Automation soft-deletes, but historical usage must survive. A
   FK to ``automations.id`` would block soft-delete of an
   automation whose usage history we still need for the daily
   limit and for billing. ``automation_id`` stays as a plain
   column. ``run_id`` DOES keep a FK to ``runs.id`` -- runs are
   hard-deleted only via retention, which also removes their
   usage rows correctly.

3. **``expires_at`` on reservations is not advisory.**

   ``BudgetRepository.reserve`` runs a proactive cleanup pass:
   any pending reservation whose ``expires_at < now`` is
   transitioned to ``released`` BEFORE the availability check.
   This is how a crashed worker's stale reservation stops
   blocking future steps without requiring a separate recovery
   worker.
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b8c9d0e1f2a3"
down_revision: Union[str, Sequence[str], None] = "a7b8c9d0e1f2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ------------------------------------------------------------------
    # usage_ledger -- append-only consumption record
    # ------------------------------------------------------------------
    op.create_table(
        "usage_ledger",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column(
            "run_id",
            sa.String(36),
            sa.ForeignKey("runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("automation_id", sa.String(36), nullable=False),
        sa.Column("step_id", sa.String(120), nullable=True),
        sa.Column("provider_id", sa.String(120), nullable=True),
        sa.Column("model_id", sa.String(200), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("total_tokens", sa.Integer(), nullable=True),
        sa.Column("recorded_at", sa.String(30), nullable=False),
        sa.Column(
            "metadata_json",
            sa.Text(),
            nullable=False,
            server_default="{}",
        ),
    )
    op.create_index(
        "ix_usage_ledger_run_id",
        "usage_ledger",
        ["run_id"],
    )
    op.create_index(
        "ix_usage_ledger_automation_recorded",
        "usage_ledger",
        ["automation_id", "recorded_at"],
    )
    op.create_index(
        "ix_usage_ledger_recorded_at",
        "usage_ledger",
        ["recorded_at"],
    )

    # ------------------------------------------------------------------
    # budget_reservations -- pre-call reservations
    # ------------------------------------------------------------------
    op.create_table(
        "budget_reservations",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column(
            "run_id",
            sa.String(36),
            sa.ForeignKey("runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("automation_id", sa.String(36), nullable=False),
        sa.Column("step_id", sa.String(120), nullable=False),
        sa.Column(
            "reserved_tokens", sa.Integer(), nullable=False
        ),
        sa.Column("consumed_tokens", sa.Integer(), nullable=True),
        sa.Column(
            "status",
            sa.String(20),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("created_at", sa.String(30), nullable=False),
        sa.Column("expires_at", sa.String(30), nullable=False),
        sa.Column("settled_at", sa.String(30), nullable=True),
    )
    op.create_index(
        "ix_budget_reservations_run_status",
        "budget_reservations",
        ["run_id", "status"],
    )
    op.create_index(
        "ix_budget_reservations_status_expires",
        "budget_reservations",
        ["status", "expires_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_budget_reservations_status_expires",
        table_name="budget_reservations",
    )
    op.drop_index(
        "ix_budget_reservations_run_status",
        table_name="budget_reservations",
    )
    op.drop_table("budget_reservations")

    op.drop_index(
        "ix_usage_ledger_recorded_at",
        table_name="usage_ledger",
    )
    op.drop_index(
        "ix_usage_ledger_automation_recorded",
        table_name="usage_ledger",
    )
    op.drop_index(
        "ix_usage_ledger_run_id",
        table_name="usage_ledger",
    )
    op.drop_table("usage_ledger")
