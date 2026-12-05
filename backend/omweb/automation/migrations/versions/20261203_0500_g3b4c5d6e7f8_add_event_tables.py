# backend/omweb/automation/migrations/versions/20261203_0500_g3b4c5d6e7f8_add_event_tables.py

"""add event tables (inbox_events, event_subscriptions)

Revision ID: g3b4c5d6e7f8
Revises: f2a3b4c5d6e7
Create Date: 2026-12-03 05:00:00.000000

Introduces the Event Intake layer required by Phase 11.5. Two
tables:

  * ``inbox_events`` -- one row per inbound event received from a
    channel (Telegram message, email arrival, generic webhook).
    Uniqueness is ``(connection_id, external_event_id)`` per plan
    §5.3, ensuring redelivery from the channel does not create
    duplicate runs.

  * ``event_subscriptions`` -- declarative mapping: "when event
    type X arrives on connection Y, fire automation Z." A NULL
    ``connection_id`` means "any connection" (wildcard); a NULL
    ``event_type`` means "any event type". Both fields are
    required to be non-empty in practice -- the wildcard is
    expressed as ``connection_id IS NULL``, not as an empty
    string.

Design notes:

1. **``inbox_events.status`` is a 5-state machine.**

       pending --(claim)--> processing --(complete)--> done
                                        --(fail, retry)--> pending
                                        --(fail, exhaust)--> dead

   ``processing`` is a lease state; retries return to ``pending``
   with ``available_at`` pushed forward. ``dead`` is terminal.

2. **``inbox_events.connection_id`` FK uses ``ON DELETE
   RESTRICT``.** An inbox event is a permanent record of what
   arrived; deleting the connection that received it would
   orphan audit history. Soft-delete (``connections.deleted_at``)
   is the supported path.

3. **``event_subscriptions.automation_id`` FK uses ``ON DELETE
   CASCADE``.** A subscription exists only because an automation
   exists. Deleting the automation should sweep its
   subscriptions in the same transaction.

4. **``event_subscriptions.connection_id`` FK uses ``ON DELETE
   SET NULL``.** This is the wildcard path: when the connection
   that scoped the subscription is deleted, the subscription
   silently becomes "any connection" rather than being
   cascade-deleted. Operators who wanted a connection-specific
   subscription must explicitly delete it before deleting the
   connection (surfaced by the FK's SET NULL going from
   non-NULL to NULL).

5. **``event_subscriptions`` uniqueness.** ``(automation_id,
   event_type, connection_id)`` is UNIQUE. Two subscriptions
   with the same triple would double-fire the same automation
   for the same event -- the constraint prevents that
   configuration from existing.
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "g3b4c5d6e7f8"
down_revision: Union[str, Sequence[str], None] = "f2a3b4c5d6e7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ------------------------------------------------------------------
    # inbox_events
    # ------------------------------------------------------------------
    op.create_table(
        "inbox_events",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column(
            "connection_id",
            sa.String(36),
            sa.ForeignKey("connections.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "external_event_id", sa.String(200), nullable=False
        ),
        sa.Column(
            "event_type", sa.String(100), nullable=False
        ),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.String(20),
            nullable=False,
            server_default="pending",
        ),
        sa.Column(
            "attempt",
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
        sa.Column("available_at", sa.String(30), nullable=False),
        sa.Column("lease_owner", sa.String(120), nullable=True),
        sa.Column(
            "lease_expires_at", sa.String(30), nullable=True
        ),
        sa.Column("processed_at", sa.String(30), nullable=True),
        sa.Column("error_json", sa.Text(), nullable=True),
        sa.Column("created_at", sa.String(30), nullable=False),
        sa.Column("updated_at", sa.String(30), nullable=False),
        sa.UniqueConstraint(
            "connection_id",
            "external_event_id",
            name="uq_inbox_events_connection_external",
        ),
    )
    op.create_index(
        "ix_inbox_events_pickup",
        "inbox_events",
        ["status", "available_at"],
    )
    op.create_index(
        "ix_inbox_events_expiry",
        "inbox_events",
        ["status", "lease_expires_at"],
    )
    op.create_index(
        "ix_inbox_events_event_type",
        "inbox_events",
        ["event_type", "status"],
    )

    # ------------------------------------------------------------------
    # event_subscriptions
    # ------------------------------------------------------------------
    op.create_table(
        "event_subscriptions",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column(
            "automation_id",
            sa.String(36),
            sa.ForeignKey("automations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("project_id", sa.String(36), nullable=True),
        sa.Column("event_type", sa.String(100), nullable=True),
        sa.Column(
            "connection_id",
            sa.String(36),
            sa.ForeignKey("connections.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "enabled",
            sa.Integer(),
            nullable=False,
            server_default="1",
        ),
        sa.Column("created_at", sa.String(30), nullable=False),
        sa.Column("updated_at", sa.String(30), nullable=False),
        sa.UniqueConstraint(
            "automation_id",
            "event_type",
            "connection_id",
            name="uq_event_subs_automation_event_connection",
        ),
    )
    op.create_index(
        "ix_event_subscriptions_event_type",
        "event_subscriptions",
        ["event_type", "enabled"],
    )
    op.create_index(
        "ix_event_subscriptions_connection_id",
        "event_subscriptions",
        ["connection_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_event_subscriptions_connection_id",
        table_name="event_subscriptions",
    )
    op.drop_index(
        "ix_event_subscriptions_event_type",
        table_name="event_subscriptions",
    )
    op.drop_table("event_subscriptions")

    op.drop_index(
        "ix_inbox_events_event_type",
        table_name="inbox_events",
    )
    op.drop_index(
        "ix_inbox_events_expiry",
        table_name="inbox_events",
    )
    op.drop_index(
        "ix_inbox_events_pickup",
        table_name="inbox_events",
    )
    op.drop_table("inbox_events")
