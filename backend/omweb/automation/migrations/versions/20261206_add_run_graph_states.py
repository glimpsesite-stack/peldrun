# backend/omweb/automation/migrations/versions/20261206_add_run_graph_states.py

"""Add run_graph_states table (durable graph checkpoint).

Revision ID: 20261206_add_run_graph_states
Revises: 20261206_add_graph_v2_schema
Create Date: 2026-12-06

Additive migration. No existing table is touched. The new table is
a checkpoint store for the graph executor: one row per run, updated
after every node transition.

Rollback safety:
    Dropping this table is safe at any time — the runtime rebuilds
    state from scratch on the next execute if the row is absent.
    No user data is lost. Downgrade is a no-op from a data
    perspective.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "20261206_add_run_graph_states"
down_revision: Union[str, Sequence[str], None] = (
    "20261206_add_graph_v2_schema"
)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "run_graph_states",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "run_id",
            sa.String(length=36),
            sa.ForeignKey("runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "graph_id", sa.String(length=36), nullable=False
        ),
        sa.Column(
            "lifecycle", sa.String(length=30), nullable=False
        ),
        sa.Column(
            "state_json",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column(
            "created_at",
            sa.String(length=40),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.String(length=40),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "run_id", name="uq_run_graph_states_run_id"
        ),
    )
    op.create_index(
        "ix_run_graph_states_lifecycle",
        "run_graph_states",
        ["lifecycle", "updated_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_run_graph_states_lifecycle",
        table_name="run_graph_states",
    )
    op.drop_table("run_graph_states")
