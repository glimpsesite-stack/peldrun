# backend/omweb/automation/migrations/versions/20261203_0000_e1f2a3b4c5d6_add_outbox_tables.py

"""add outbox tables (outbox, delivery_attempts)

Revision ID: e1f2a3b4c5d6
Revises: d0e1f2a3b4c5
Create Date: 2026-12-03 00:00:00.000000

Introduces the transactional outbox required by Phase 10. Every
side-effectful outbound action is first written to ``outbox`` in
the same transaction that records the decision to send. A worker
picks items up, dispatches them via ``ChannelPort``, and records
the outcome.

Design notes:

1. **``outbox.status`` is a 5-state machine.**

       pending --(claim)--> sending --(complete)--> sent
                                      --(uncertain)--> uncertain
                                      --(fail, retry)--> pending
                                      --(fail, exhaust)--> dead

   ``sending`` is a lease state; ``pending`` after a fail carries
   ``available_at = retry_at`` and ``attempts += 1``. ``uncertain``
   and ``dead`` are terminal.

2. **``connection_id`` FK uses ``ON DELETE RESTRICT``.**

   A connection that still has live outbox items cannot be
   hard-deleted. Soft-delete (``connections.deleted_at``) is the
   supported path; hard-delete requires draining or explicitly
   dead-lettering the outbox first.

3. **``idempotency_key`` is globally UNIQUE.** Enqueueing the
   same intent twice must not create two rows. The database
   enforces it; the repository surfaces it as
   ``OutboxDuplicateError``.

4. **``delivery_attempts`` is append-only forensic detail.**

   ``outbox.last_error_json`` overwrites on every retry -- it
   carries the *most recent* error only. ``delivery_attempts``
   keeps the full sequence, one row per attempt, so a future UI
   can show "attempt 1 failed with X, attempt 2 failed with Y".
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e1f2a3b4c5d6"
down_revision: Union[str, Sequence[str], None] = "d0e1f2a3b4c5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ------------------------------------------------------------------
    # outbox
    # ------------------------------------------------------------------
    op.create_table(
        "outbox",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column(
            "run_id",
            sa.String(36),
            sa.ForeignKey("runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "connection_id",
            sa.String(36),
            sa.ForeignKey("connections.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("channel_kind", sa.String(20), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column(
            "status",
            sa.String(20),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("available_at", sa.String(30), nullable=False),
        sa.Column(
            "attempts",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "max_attempts",
            sa.Integer(),
            nullable=False,
            server_default="3",
        ),
        sa.Column("lease_owner", sa.String(120), nullable=True),
        sa.Column("lease_expires_at", sa.String(30), nullable=True),
        sa.Column("last_error_json", sa.Text(), nullable=True),
        sa.Column(
            "external_message_id", sa.String(200), nullable=True
        ),
        sa.Column("sent_at", sa.String(30), nullable=True),
        sa.Column("created_at", sa.String(30), nullable=False),
        sa.Column("updated_at", sa.String(30), nullable=False),
        sa.UniqueConstraint(
            "idempotency_key",
            name="uq_outbox_idempotency_key",
        ),
    )
    op.create_index(
        "ix_outbox_pickup",
        "outbox",
        ["status", "available_at"],
    )
    op.create_index(
        "ix_outbox_expiry",
        "outbox",
        ["status", "lease_expires_at"],
    )
    op.create_index(
        "ix_outbox_connection",
        "outbox",
        ["connection_id"],
    )
    op.create_index(
        "ix_outbox_run_id",
        "outbox",
        ["run_id"],
    )

    # ------------------------------------------------------------------
    # delivery_attempts
    # ------------------------------------------------------------------
    op.create_table(
        "delivery_attempts",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column(
            "outbox_id",
            sa.String(36),
            sa.ForeignKey("outbox.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.String(30), nullable=False),
        sa.Column("finished_at", sa.String(30), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("error_code", sa.String(80), nullable=True),
        sa.Column("error_message", sa.String(500), nullable=True),
        sa.Column(
            "external_message_id", sa.String(200), nullable=True
        ),
        sa.UniqueConstraint(
            "outbox_id",
            "attempt_number",
            name="uq_delivery_attempts_outbox_number",
        ),
    )
    op.create_index(
        "ix_delivery_attempts_outbox_id",
        "delivery_attempts",
        ["outbox_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_delivery_attempts_outbox_id",
        table_name="delivery_attempts",
    )
    op.drop_table("delivery_attempts")

    op.drop_index("ix_outbox_run_id", table_name="outbox")
    op.drop_index("ix_outbox_connection", table_name="outbox")
    op.drop_index("ix_outbox_expiry", table_name="outbox")
    op.drop_index("ix_outbox_pickup", table_name="outbox")
    op.drop_table("outbox")
