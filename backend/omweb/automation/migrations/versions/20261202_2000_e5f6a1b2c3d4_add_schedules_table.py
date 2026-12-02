# backend/omweb/automation/migrations/versions/20261202_2000_e5f6a1b2c3d4_add_schedules_table.py

"""add schedules table

Revision ID: e5f6a1b2c3d4
Revises: c47658bd6e58
Create Date: 2026-12-02 20:00:00.000000

Adds the ``schedules`` table for Phase 5 (Scheduler). See
``adapters/persistence/models/schedule.py`` for the schema rationale.
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e5f6a1b2c3d4"
down_revision: Union[str, Sequence[str], None] = "c47658bd6e58"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "schedules",
        sa.Column(
            "id",
            sa.String(36),
            primary_key=True,
            nullable=False,
        ),
        sa.Column(
            "automation_id",
            sa.String(36),
            sa.ForeignKey("automations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column(
            "cron_expression", sa.String(200), nullable=True
        ),
        sa.Column(
            "interval_seconds", sa.Integer(), nullable=True
        ),
        sa.Column("one_shot_at", sa.String(30), nullable=True),
        sa.Column(
            "timezone",
            sa.String(60),
            nullable=False,
            server_default="UTC",
        ),
        sa.Column(
            "misfire_policy",
            sa.String(20),
            nullable=False,
            server_default="skip",
        ),
        sa.Column(
            "max_catch_up",
            sa.Integer(),
            nullable=False,
            server_default="10",
        ),
        sa.Column(
            "state",
            sa.String(20),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("next_fire_at", sa.String(30), nullable=True),
        sa.Column("last_fire_at", sa.String(30), nullable=True),
        sa.Column("claimed_at", sa.String(30), nullable=True),
        sa.Column(
            "claimed_by", sa.String(120), nullable=True
        ),
        sa.Column(
            "metadata_json",
            sa.Text(),
            nullable=False,
            server_default="{}",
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
        "ix_schedules_state_next_fire",
        "schedules",
        ["state", "next_fire_at"],
    )
    op.create_index(
        "ix_schedules_automation_id",
        "schedules",
        ["automation_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_schedules_automation_id", table_name="schedules"
    )
    op.drop_index(
        "ix_schedules_state_next_fire", table_name="schedules"
    )
    op.drop_table("schedules")
