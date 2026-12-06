# backend/omweb/automation/migrations/versions/20261206_add_graph_v2_schema.py

"""Add Graph V2 schema (workflow_nodes, workflow_edges, schema_version).

Revision ID: 20261206_add_graph_v2_schema
Revises: <HEAD>
Create Date: 2026-12-06

This migration is ADDITIVE and NON-DESTRUCTIVE. It does not touch any
existing V1 data:

  * ``workflow_versions`` gains a ``schema_version`` column with
    ``server_default='1'``. Existing rows get ``1`` automatically.
  * ``workflow_nodes`` and ``workflow_edges`` are created as new,
    empty tables.
  * No column is renamed, dropped, or type-changed.
  * No row is backfilled.

Implication: after running this migration, V1 rows still live in
``workflow_steps`` and continue to be readable through the legacy
path. V2 writes go to the new tables. Both paths coexist until the
legacy path is removed in a future release.

Rollback safety:
    The downgrade drops the two new tables and the ``schema_version``
    column. Because no V1 data was touched, rollback is safe EVEN IF
    V2 rows exist — they are dropped cleanly, and the automation
    falls back to whatever V1 version was active before. Downgrade
    loses V2 data by design; operators should not run downgrade in
    production once V2 versions have been published. This is
    documented in the runbook.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# ---------------------------------------------------------------------------
# Revision identifiers
# ---------------------------------------------------------------------------

# NOTE: replace "<HEAD>" with the current head revision id from
# `alembic heads` when applying this migration to a specific repo.
# Leaving "<HEAD>" in place would fail `alembic upgrade head` with a
# clear "revision not found" error, which is the intended behaviour —
# this prevents silent misattachment to the wrong chain.

revision: str = "20261206_add_graph_v2_schema"
down_revision: Union[str, Sequence[str], None] = "h4c5d6e7f8a9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# ---------------------------------------------------------------------------
# Upgrade
# ---------------------------------------------------------------------------


def upgrade() -> None:
    # ------------------------------------------------------------------
    # 1. Add schema_version to workflow_versions.
    #
    # NOT NULL with server_default='1' so existing rows (all V1) get
    # the correct value with a single ALTER that works on SQLite,
    # Postgres, and MySQL. SQLite implements ALTER ADD COLUMN with
    # a default by rewriting the table internally, which is fine for
    # our row counts.
    # ------------------------------------------------------------------
    op.add_column(
        "workflow_versions",
        sa.Column(
            "schema_version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
    )

    # ------------------------------------------------------------------
    # 2. Create workflow_nodes.
    #
    # Mirrors WorkflowNodeModel. Column types match the shared base
    # types (UUID_STR, JSON_TEXT) so the ORM layer works unchanged.
    # ------------------------------------------------------------------
    op.create_table(
        "workflow_nodes",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "workflow_version_id",
            sa.String(length=36),
            sa.ForeignKey(
                "workflow_versions.id",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("node_id", sa.String(length=120), nullable=False),
        sa.Column("type_id", sa.String(length=120), nullable=False),
        sa.Column("node_version", sa.Integer(), nullable=False),
        sa.Column("position_x", sa.Float(), nullable=False),
        sa.Column("position_y", sa.Float(), nullable=False),
        sa.Column(
            "parameters_json",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column(
            "credential_refs_json",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column("retry_json", sa.Text(), nullable=True),
        sa.Column(
            "timeout_seconds",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "disabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("order_index", sa.Integer(), nullable=False),
        sa.UniqueConstraint(
            "workflow_version_id",
            "node_id",
            name="uq_workflow_nodes_version_node_id",
        ),
    )
    op.create_index(
        "ix_workflow_nodes_version_order",
        "workflow_nodes",
        ["workflow_version_id", "order_index"],
    )
    op.create_index(
        "ix_workflow_nodes_type_id",
        "workflow_nodes",
        ["type_id"],
    )

    # ------------------------------------------------------------------
    # 3. Create workflow_edges.
    # ------------------------------------------------------------------
    op.create_table(
        "workflow_edges",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "workflow_version_id",
            sa.String(length=36),
            sa.ForeignKey(
                "workflow_versions.id",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("edge_id", sa.String(length=160), nullable=False),
        sa.Column(
            "source_node_id", sa.String(length=120), nullable=False
        ),
        sa.Column(
            "source_handle", sa.String(length=120), nullable=False
        ),
        sa.Column(
            "target_node_id", sa.String(length=120), nullable=False
        ),
        sa.Column(
            "target_handle", sa.String(length=120), nullable=False
        ),
        sa.Column(
            "label",
            sa.String(length=200),
            nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column("order_index", sa.Integer(), nullable=False),
        sa.UniqueConstraint(
            "workflow_version_id",
            "edge_id",
            name="uq_workflow_edges_version_edge_id",
        ),
    )
    op.create_index(
        "ix_workflow_edges_version_order",
        "workflow_edges",
        ["workflow_version_id", "order_index"],
    )
    op.create_index(
        "ix_workflow_edges_source",
        "workflow_edges",
        ["workflow_version_id", "source_node_id"],
    )
    op.create_index(
        "ix_workflow_edges_target",
        "workflow_edges",
        ["workflow_version_id", "target_node_id"],
    )


# ---------------------------------------------------------------------------
# Downgrade
# ---------------------------------------------------------------------------


def downgrade() -> None:
    """Reverse the upgrade.

    Order matters: drop indexes before tables, tables before the
    schema_version column (no dependency, but keeps statements
    grouped by intent).

    WARNING: this migration drops all V2 node and edge data. It is
    intended for development and pre-production only. Once a
    published V2 version exists in production, downgrade requires
    explicit operator sign-off (see the runbook). V1 data is
    untouched by both directions.
    """
    op.drop_index(
        "ix_workflow_edges_target", table_name="workflow_edges"
    )
    op.drop_index(
        "ix_workflow_edges_source", table_name="workflow_edges"
    )
    op.drop_index(
        "ix_workflow_edges_version_order", table_name="workflow_edges"
    )
    op.drop_table("workflow_edges")

    op.drop_index(
        "ix_workflow_nodes_type_id", table_name="workflow_nodes"
    )
    op.drop_index(
        "ix_workflow_nodes_version_order", table_name="workflow_nodes"
    )
    op.drop_table("workflow_nodes")

    # SQLite does not support DROP COLUMN before 3.35; Alembic uses
    # batch_alter_table to emulate it. This is safe because the
    # column has no dependents in other tables.
    with op.batch_alter_table("workflow_versions") as batch_op:
        batch_op.drop_column("schema_version")
