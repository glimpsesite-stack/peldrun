# backend/omweb/automation/migrations/versions/20261203_0400_f2a3b4c5d6e7_add_support_tables.py

"""add support tables (contacts, contact_identities, cases, case_messages)

Revision ID: f2a3b4c5d6e7
Revises: a1b2c3d4e5f6
Create Date: 2026-12-03 04:00:00.000000

Introduces the Support Application persistence layer (Phase 11.3).
This is NOT part of Automation Core -- per plan v2.0 §27, the Case
Engine is a specialized application built on top of the runtime.

Schema reflects the domain exactly (see ``domain/support/``):

  * ``Contact``           -- aggregate root; owns a tuple of
                             ``ContactIdentity`` value objects.
                             No ``status`` field, no ``revision``
                             field: merging is expressed via
                             ``merged_into`` only.
  * ``ContactIdentity``   -- channel-scoped external identifier
                             (kind, value). Uniqueness is PER
                             ACTIVE identity, enforced by a
                             partial UNIQUE index
                             (``WHERE disabled = 0``), matching
                             the value object's docstring.
  * ``Case``              -- running conversation container.
                             ``connection_id`` and
                             ``external_thread_key`` are NOT NULL
                             because a case always originates from
                             a specific channel connection.
                             ``priority`` default is ``normal``
                             (matches ``new_case``).
  * ``CaseMessage``       -- one entry in a case's timeline.
                             Carries both ``content_text`` (plain
                             for search/LLM) and ``content_html``
                             (for outbound rendering).
                             ``related_run_id`` links a draft/outbound
                             to the run that produced it; SET NULL
                             on run deletion so cases outlive runs.

Design notes:

1. **No ``status`` or ``revision`` on contacts.** The domain
   ``Contact`` has neither. Merging is expressed via
   ``merged_into``; blocking a contact is a Phase 15 concern that
   will need its own column when the policy lands.

2. **No ``revision`` on cases.** The domain ``Case`` has no
   revision column. State transitions are validated by
   ``lifecycle.assert_case_transition`` at the application layer,
   not via optimistic concurrency. Adding revision later is a
   forward-compatible ALTER, not a migration hazard.

3. **Partial UNIQUE on ``contact_identities(kind, value)``.**
   SQLite >= 3.8 supports ``WHERE`` clauses on CREATE INDEX.
   ``disabled = 0`` scopes the constraint to active identities
   only, so a disabled Telegram id may be re-claimed by a new
   contact later. This is a direct translation of the value
   object's docstring requirement.

4. **``cases.contact_id`` FK uses ``ON DELETE RESTRICT``.**
   Contacts with case history must be merged (Phase 15 UI), not
   deleted. The merge reassigns cases to the surviving contact
   before marking the source.

5. **``cases.connection_id`` FK uses ``ON DELETE RESTRICT``.**
   Unlike ``outbox.connection_id`` (RESTRICT for a different
   reason), cases are permanent history. Deleting a connection
   that still has case history must be blocked; soft-delete via
   ``connections.deleted_at`` is the supported path.

6. **``case_messages.related_run_id`` FK uses ``ON DELETE SET
   NULL``.** Runs are purged by retention policy (Phase 16). A
   message that was drafted by a run must survive the run's
   deletion; the content and provenance are the primary record.
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f2a3b4c5d6e7"
down_revision: Union[str, Sequence[str], None] = "a1b2c3d4e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ------------------------------------------------------------------
    # contacts
    # ------------------------------------------------------------------
    op.create_table(
        "contacts",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("project_id", sa.String(36), nullable=True),
        sa.Column(
            "display_name", sa.String(200), nullable=True
        ),
        sa.Column(
            "merged_into",
            sa.String(36),
            sa.ForeignKey("contacts.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "consent_state", sa.String(40), nullable=True
        ),
        sa.Column(
            "metadata_json",
            sa.Text(),
            nullable=False,
            server_default="{}",
        ),
        sa.Column("created_at", sa.String(30), nullable=False),
        sa.Column("updated_at", sa.String(30), nullable=False),
    )
    op.create_index(
        "ix_contacts_project_id",
        "contacts",
        ["project_id"],
    )
    op.create_index(
        "ix_contacts_merged_into",
        "contacts",
        ["merged_into"],
    )

    # ------------------------------------------------------------------
    # contact_identities
    # ------------------------------------------------------------------
    op.create_table(
        "contact_identities",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column(
            "contact_id",
            sa.String(36),
            sa.ForeignKey("contacts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("value", sa.String(320), nullable=False),
        sa.Column(
            "verified",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "disabled",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.Column("created_at", sa.String(30), nullable=False),
        sa.Column("updated_at", sa.String(30), nullable=False),
    )
    op.create_index(
        "ix_contact_identities_contact_id",
        "contact_identities",
        ["contact_id"],
    )
    # Partial UNIQUE: active identities only.
    op.create_index(
        "uq_contact_identities_active_kind_value",
        "contact_identities",
        ["kind", "value"],
        unique=True,
        sqlite_where=sa.text("disabled = 0"),
    )

    # ------------------------------------------------------------------
    # cases
    # ------------------------------------------------------------------
    op.create_table(
        "cases",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("project_id", sa.String(36), nullable=True),
        sa.Column(
            "contact_id",
            sa.String(36),
            sa.ForeignKey("contacts.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "connection_id",
            sa.String(36),
            sa.ForeignKey("connections.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "external_thread_key",
            sa.String(200),
            nullable=False,
        ),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column(
            "priority",
            sa.String(20),
            nullable=False,
            server_default="normal",
        ),
        sa.Column("subject", sa.String(500), nullable=True),
        sa.Column("category", sa.String(100), nullable=True),
        sa.Column("assigned_to", sa.String(200), nullable=True),
        sa.Column("resolved_at", sa.String(30), nullable=True),
        sa.Column("closed_at", sa.String(30), nullable=True),
        sa.Column(
            "metadata_json",
            sa.Text(),
            nullable=False,
            server_default="{}",
        ),
        sa.Column("created_at", sa.String(30), nullable=False),
        sa.Column("updated_at", sa.String(30), nullable=False),
    )
    op.create_index(
        "ix_cases_project_status",
        "cases",
        ["project_id", "status"],
    )
    op.create_index(
        "ix_cases_contact_status",
        "cases",
        ["contact_id", "status"],
    )
    op.create_index(
        "ix_cases_thread_key",
        "cases",
        ["project_id", "external_thread_key"],
    )
    op.create_index(
        "ix_cases_connection_id",
        "cases",
        ["connection_id"],
    )

    # ------------------------------------------------------------------
    # case_messages
    # ------------------------------------------------------------------
    op.create_table(
        "case_messages",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column(
            "case_id",
            sa.String(36),
            sa.ForeignKey("cases.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "related_run_id",
            sa.String(36),
            sa.ForeignKey("runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "direction", sa.String(20), nullable=False
        ),
        sa.Column("channel", sa.String(20), nullable=False),
        sa.Column("sender", sa.String(200), nullable=False),
        sa.Column("content_text", sa.Text(), nullable=False),
        sa.Column("content_html", sa.Text(), nullable=True),
        sa.Column(
            "external_message_id", sa.String(200), nullable=True
        ),
        sa.Column("thread_id", sa.String(200), nullable=True),
        sa.Column(
            "attachments_json",
            sa.Text(),
            nullable=False,
            server_default="[]",
        ),
        sa.Column(
            "delivery_status", sa.String(20), nullable=True
        ),
        sa.Column(
            "context_references_json",
            sa.Text(),
            nullable=False,
            server_default="[]",
        ),
        sa.Column("created_at", sa.String(30), nullable=False),
        sa.Column("updated_at", sa.String(30), nullable=False),
    )
    op.create_index(
        "ix_case_messages_case_created",
        "case_messages",
        ["case_id", "created_at"],
    )
    op.create_index(
        "ix_case_messages_external_message_id",
        "case_messages",
        ["external_message_id"],
    )
    op.create_index(
        "ix_case_messages_related_run_id",
        "case_messages",
        ["related_run_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_case_messages_related_run_id",
        table_name="case_messages",
    )
    op.drop_index(
        "ix_case_messages_external_message_id",
        table_name="case_messages",
    )
    op.drop_index(
        "ix_case_messages_case_created",
        table_name="case_messages",
    )
    op.drop_table("case_messages")

    op.drop_index(
        "ix_cases_connection_id", table_name="cases"
    )
    op.drop_index(
        "ix_cases_thread_key", table_name="cases"
    )
    op.drop_index(
        "ix_cases_contact_status", table_name="cases"
    )
    op.drop_index(
        "ix_cases_project_status", table_name="cases"
    )
    op.drop_table("cases")

    op.drop_index(
        "uq_contact_identities_active_kind_value",
        table_name="contact_identities",
    )
    op.drop_index(
        "ix_contact_identities_contact_id",
        table_name="contact_identities",
    )
    op.drop_table("contact_identities")

    op.drop_index(
        "ix_contacts_merged_into", table_name="contacts"
    )
    op.drop_index(
        "ix_contacts_project_id", table_name="contacts"
    )
    op.drop_table("contacts")
