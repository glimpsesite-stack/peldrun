# backend/omweb/automation/migrations/versions/20261210_1900_i6d7e8f9a0b1_add_unique_open_thread_key.py

"""add unique constraint on (project_id, external_thread_key) for open cases

Revision ID: i6d7e8f9a0b1
Revises: h5c6d7e8f9a0
Create Date: 2026-12-10 19:00:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = "i6d7e8f9a0b1"
down_revision = "h5c6d7e8f9a0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Partial unique index: at most ONE non-terminal case per
    # (project_id, external_thread_key) pair. Prevents the exact
    # duplication bug where a customer's ongoing thread ends up
    # split across two cases.
    op.create_index(
        "uq_cases_open_thread_key",
        "cases",
        ["project_id", "external_thread_key"],
        unique=True,
        sqlite_where=sa.text(
            "archived_at IS NULL AND status IN "
            "('open', 'waiting_customer', 'waiting_human', 'waiting_approval')"
        ),
    )


def downgrade() -> None:
    op.drop_index("uq_cases_open_thread_key", table_name="cases")
