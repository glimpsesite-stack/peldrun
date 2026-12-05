# backend/omweb/automation/migrations/versions/20261203_0600_h4c5d6e7f8a9_add_case_scope_to_outbox.py

"""add case scope to outbox (nullable run_id + case_id)

Revision ID: h4c5d6e7f8a9
Revises: g3b4c5d6e7f8
Create Date: 2026-12-03 06:00:00.000000

Phase 13 introduces manual operator replies: an operator approves a
draft on a case and the reply must go through the transactional
outbox like every other external side effect (plan v2.0 section 38:
"every external action is written to the outbox first").

Until now every outbox row belonged to a run, so ``run_id`` was NOT
NULL with a CASCADE FK. A manual reply has no run -- the operator
clicked a button, not a workflow step. Two options existed:

  a. Bypass the outbox for manual replies (call the channel directly
     from the API). Rejected: it breaks the single delivery path and
     loses retry / uncertain / reconciliation semantics for exactly
     the messages a human cared enough to write.
  b. Generalize the outbox: exactly one of ``run_id`` / ``case_id``
     identifies the origin of the delivery.

This migration takes (b).

Schema changes:

  * ``outbox.run_id`` becomes NULLABLE. The FK to ``runs.id``
    (CASCADE) is preserved -- a run-scoped delivery still dies with
    its run.
  * ``outbox.case_id`` is added, NULLABLE, FK to ``cases.id``
    (CASCADE): a case-scoped delivery dies with its case.
  * ``ix_outbox_case_id`` indexes the new column so the support desk
    can list "pending deliveries for this case" without a scan.

The XOR invariant ("exactly one owner") is enforced in the
application layer (``application/delivery/enqueue.py``), not by a
CHECK constraint: SQLite CHECK constraints on rebuilt tables are
hard to evolve, and the only writer is a single use case that
already validates its inputs.

SQLite cannot ALTER a column, so the change runs through
``batch_alter_table`` (table rebuild).

Foreign-key hazard handled explicitly
-------------------------------------

``migrations/env.py`` turns ``PRAGMA foreign_keys=ON`` on, which is
the right default for normal operation. It matters here because
Alembic's SQLite batch mode rebuilds the table by dropping the old
one: with FK enforcement on, ``DROP TABLE outbox`` runs an implicit
``DELETE FROM outbox`` and therefore fires the
``delivery_attempts.outbox_id`` CASCADE, wiping the append-only
attempt history.

The pragmatic fix inside this migration (rather than weakening the
PRAGMA for every migration in the project):

  1. snapshot ``delivery_attempts`` into a scratch table,
  2. rebuild ``outbox``,
  3. wipe and restore ``delivery_attempts`` from the snapshot,
  4. drop the scratch table.

Step 3 is unconditional, so it is also correct on builds where the
cascade did not fire. No row is invented and no column changes, so
the plain ``INSERT ... SELECT *`` is safe.
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "h4c5d6e7f8a9"
down_revision: Union[str, Sequence[str], None] = "g3b4c5d6e7f8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


#: Scratch table used to survive the outbox rebuild. Named with a
#: leading underscore so it is obvious in a schema dump that it is
#: not part of the domain model.
_ATTEMPT_BACKUP = "_delivery_attempts_backup"


def _snapshot_attempts() -> None:
    op.execute(
        f"CREATE TABLE IF NOT EXISTS {_ATTEMPT_BACKUP} AS "
        f"SELECT * FROM delivery_attempts"
    )


def _restore_attempts() -> None:
    op.execute(f"DELETE FROM delivery_attempts")
    op.execute(
        f"INSERT INTO delivery_attempts SELECT * FROM {_ATTEMPT_BACKUP}"
    )
    op.execute(f"DROP TABLE IF EXISTS {_ATTEMPT_BACKUP}")


def upgrade() -> None:
    _snapshot_attempts()

    with op.batch_alter_table("outbox", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("case_id", sa.String(length=36), nullable=True)
        )
        batch_op.alter_column(
            "run_id",
            existing_type=sa.String(length=36),
            nullable=True,
        )
        batch_op.create_foreign_key(
            "fk_outbox_case_id_cases",
            "cases",
            ["case_id"],
            ["id"],
            ondelete="CASCADE",
        )
        batch_op.create_index("ix_outbox_case_id", ["case_id"])

    _restore_attempts()


def downgrade() -> None:
    # Any case-scoped row cannot survive a NOT NULL run_id, so it is
    # deleted rather than guessed at. Downgrading past Phase 13 is
    # expected to lose manual-reply delivery history; the case
    # messages themselves (the customer-visible record) are
    # untouched.
    _snapshot_attempts()
    op.execute("DELETE FROM outbox WHERE run_id IS NULL")

    with op.batch_alter_table("outbox", schema=None) as batch_op:
        batch_op.drop_index("ix_outbox_case_id")
        batch_op.drop_constraint(
            "fk_outbox_case_id_cases", type_="foreignkey"
        )
        batch_op.drop_column("case_id")
        batch_op.alter_column(
            "run_id",
            existing_type=sa.String(length=36),
            nullable=False,
        )

    # Attempts belonging to the deleted rows are gone by design; the
    # restore only re-inserts rows whose outbox parent still exists.
    op.execute(
        f"DELETE FROM {_ATTEMPT_BACKUP} WHERE outbox_id NOT IN "
        f"(SELECT id FROM outbox)"
    )
    _restore_attempts()
