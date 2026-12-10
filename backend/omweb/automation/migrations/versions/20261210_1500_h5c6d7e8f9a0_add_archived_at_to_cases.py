# backend/omweb/automation/migrations/versions/20261210_1500_h5c6d7e8f9a0_add_archived_at_to_cases.py

"""add archived_at to cases

Revision ID: h5c6d7e8f9a0
Revises: g4b5c6d7e8f9
Create Date: 2026-12-10 15:00:00.000000

Adds ``archived_at`` so the CaseArchiveWorker can hide stale
cases from the active view without deleting them. A partial
index (``WHERE archived_at IS NULL``) keeps the worker's
"find stale candidates" query cheap even at 100k+ cases.
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "h5c6d7e8f9a0"
down_revision: Union[str, Sequence[str], None] = "g4b5c6d7e8f9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("cases") as batch_op:
        batch_op.add_column(
            sa.Column(
                "archived_at",
                sa.String(30),
                nullable=True,
            )
        )
    # Partial index: every "list active cases" query filters on
    # archived_at IS NULL, and the archive worker's candidate
    # query orders by updated_at with the same filter. A partial
    # index on (updated_at) WHERE archived_at IS NULL lets SQLite
    # skip the (much larger) archived tail entirely.
    op.create_index(
        "ix_cases_live_updated_at",
        "cases",
        ["updated_at"],
        sqlite_where=sa.text("archived_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_cases_live_updated_at", table_name="cases"
    )
    with op.batch_alter_table("cases") as batch_op:
        batch_op.drop_column("archived_at")
