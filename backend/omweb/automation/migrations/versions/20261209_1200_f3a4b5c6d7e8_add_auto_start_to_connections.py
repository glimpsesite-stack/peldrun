# backend/omweb/automation/migrations/versions/20261209_1200_f3a4b5c6d7e8_add_auto_start_to_connections.py

"""add auto_start to connections

Revision ID: f3a4b5c6d7e8
Revises: 20261206_add_run_graph_states
Create Date: 2026-12-09 12:00:00.000000

Adds ``connections.auto_start`` (BOOLEAN NOT NULL DEFAULT 1).

Semantics:

    * ``auto_start=True``  -- ConnectorPoller restarts this
      connection automatically at server boot. Set by manual
      Start.
    * ``auto_start=False`` -- ConnectorPoller skips this
      connection at boot. Set by manual Stop.
    * ``status='disabled'`` -- permanent off. Independent of
      auto_start; a disabled connection is skipped by the
      poller regardless of the flag value.

Backfill strategy: existing rows receive ``1`` so the behavior
of previously-started connections is preserved across the
upgrade -- a user who had a live connector does not have to
click Start again after deploying this migration.

SQLite implementation strategy -- IMPORTANT:

    This migration uses NATIVE ``ALTER TABLE ADD COLUMN`` (via
    plain ``op.add_column``), NOT ``op.batch_alter_table``.

    Reason: ``outbox.connection_id`` holds a FK to
    ``connections.id`` with ``ON DELETE RESTRICT``. Alembic's
    batch mode on SQLite rebuilds the target table by:

        CREATE _alembic_tmp_connections
        INSERT ... SELECT ... FROM connections
        DROP TABLE connections              <-- fails FK check
        ALTER TABLE _alembic_tmp_connections RENAME TO connections

    SQLite enforces the ``RESTRICT`` rule on ``DROP TABLE``, so
    the rebuild aborts with ``IntegrityError: FOREIGN KEY
    constraint failed``. Native ``ALTER TABLE ADD COLUMN`` has
    been supported by SQLite since 3.2.0 and performs an in-place
    schema mutation that does NOT drop the table, so no FK check
    fires.

    Rule for future migrations on the ``connections`` table:
    use plain ``op.add_column`` / ``op.create_index`` /
    ``op.create_table`` -- never ``batch_alter_table`` -- while
    any ``RESTRICT`` FK targets this table exists. Only
    ``op.drop_column`` may need batch, and modern SQLite
    (3.35+) supports it natively too.
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f3a4b5c6d7e8"
down_revision: Union[str, Sequence[str], None] = "20261206_add_run_graph_states"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add the auto_start column with a server-side default of 1.

    ``server_default=sa.text("1")`` is kept for three reasons:

      1. Existing rows are backfilled atomically by SQLite when
         the column is added -- no separate UPDATE pass needed.
      2. Raw INSERTs that bypass the ORM still produce the
         intended value.
      3. The ORM model declares ``default=True`` (Python-side),
         not ``server_default``, so autogenerate will not flag
         drift between model and schema.

    NOTE: Do NOT wrap this in ``op.batch_alter_table``. See the
    module docstring for the FK-restriction reasoning -- batch
    mode triggers a table rebuild that ``DROP TABLE`` blocks,
    raising ``IntegrityError: FOREIGN KEY constraint failed``.
    """
    op.add_column(
        "connections",
        sa.Column(
            "auto_start",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("1"),
        ),
    )


def downgrade() -> None:
    """Drop the auto_start column.

    Uses plain ``op.drop_column`` which emits native
    ``ALTER TABLE DROP COLUMN`` (SQLite 3.35+). No table rebuild,
    no FK issue -- the column has no children of its own.
    """
    op.drop_column("connections", "auto_start")
