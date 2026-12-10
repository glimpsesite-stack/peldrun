# backend/omweb/automation/migrations/versions/20261210_1300_g4b5c6d7e8f9_add_handling_mode_to_cases.py

"""add handling_mode, handling_mode_updated_at, sla_expires_at to cases

Revision ID: g4b5c6d7e8f9
Revises: f3a4b5c6d7e8
Create Date: 2026-12-10 13:00:00.000000

Adds three columns to ``cases`` so the platform can distinguish
bot-handled conversations from human-handled ones. This closes
the "manual reply does not stop the bot" loop that was silently
letting the automation reply on top of human operator turns.

  * ``handling_mode``            -- 'bot' (default) or 'human'.
                                    server_default='bot' so
                                    existing rows keep their
                                    pre-migration behaviour:
                                    every automation continues
                                    to answer inbound messages
                                    as before.
  * ``handling_mode_updated_at`` -- ISO 8601 UTC of the last
                                    mode switch. NULL for rows
                                    that have never switched.
  * ``sla_expires_at``           -- when handling_mode='human',
                                    the instant at which the bot
                                    resumes automatically. NULL
                                    means no SLA (human keeps
                                    the case indefinitely).

No index on ``handling_mode`` -- the column has only two values
and is always read as part of a row loaded by ``id`` or
``external_thread_key`` (both already indexed). A dedicated
index would be a no-op for the query patterns the platform uses.
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "g4b5c6d7e8f9"
down_revision: Union[str, Sequence[str], None] = "f3a4b5c6d7e8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # server_default='bot' is essential: without it, existing
    # cases would have NULL and the domain would reject the row
    # on read (Case.handling_mode must be one of the two enum
    # values). SQLite honours the default for rows added before
    # the ALTER completes because it is a constant expression.
    with op.batch_alter_table("cases") as batch_op:
        batch_op.add_column(
            sa.Column(
                "handling_mode",
                sa.String(20),
                nullable=False,
                server_default="bot",
            )
        )
        batch_op.add_column(
            sa.Column(
                "handling_mode_updated_at",
                sa.String(30),
                nullable=True,
            )
        )
        batch_op.add_column(
            sa.Column(
                "sla_expires_at",
                sa.String(30),
                nullable=True,
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("cases") as batch_op:
        batch_op.drop_column("sla_expires_at")
        batch_op.drop_column("handling_mode_updated_at")
        batch_op.drop_column("handling_mode")
