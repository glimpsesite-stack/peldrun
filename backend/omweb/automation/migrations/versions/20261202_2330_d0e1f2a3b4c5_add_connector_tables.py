# backend/omweb/automation/migrations/versions/20261202_2330_d0e1f2a3b4c5_add_connector_tables.py

"""add connector tables (packages, connections, secrets, state)

Revision ID: d0e1f2a3b4c5
Revises: c9d0e1f2a3b4
Create Date: 2026-12-02 23:30:00.000000

Introduces the Connector Platform foundation required by Phase 10:

  * ``connector_packages`` -- one row per installed or bundled
    connector package version. The manifest (capabilities,
    permissions, runtime declaration) is stored as JSON so that
    future field additions do not require a schema migration.

  * ``connections`` -- one row per configured connection instance.
    A connection is the combination of a package (which connector
    type), scope (global/project), and configuration (JSON).
    Scope follows the same pattern as ``automations`` -- a
    ``global`` connection has ``project_id = NULL``, while a
    ``project`` connection carries the owning project id.

  * ``connection_secrets`` -- per-connection secret values. Secret
    values are NEVER stored in plaintext. Two backends are
    supported: ``keyring`` (OS keyring reference, no material in
    the DB) and ``encrypted_db`` (AES-256-GCM ciphertext with a
    per-row nonce, master key stored outside the DB). The
    ``backend`` column selects which fields are meaningful.

  * ``connection_state`` -- small key/value store for per-connection
    state that must survive restarts (e.g., Telegram long-polling
    offset, IMAP UIDVALIDITY). NOT for secrets.

Design notes:

1. **FK from ``connections.package_id`` to ``connector_packages.id``
   uses ``ON DELETE RESTRICT``.** A package that still has active
   connections cannot be removed. The Connector Registry must
   explicitly disconnect all connections before uninstalling a
   package. Silently orphaning connections would break runs that
   reference them (see ADR-005 -- explicit dependency order).

2. **``connection_secrets.backend`` is a 2-value enum.**
   ``keyring`` stores only ``storage_ref`` (the keyring entry
   name) -- the actual secret material never touches SQLite.
   ``encrypted_db`` stores ``ciphertext`` + ``nonce`` +
   ``algorithm`` -- the material is encrypted before insert.
   Mixing modes per connection is not allowed; all secrets for a
   single connection use the same backend, chosen at
   connection-creation time.

3. **``connection_state`` is intentionally simple.**
   No revision, no FK beyond ``connections.id``. State updates
   are last-write-wins because they are always produced by a
   single connector instance (the supervisor guarantees at most
   one running process per ``(package_key, version)``). Do NOT
   put secrets here.
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d0e1f2a3b4c5"
down_revision: Union[str, Sequence[str], None] = "c9d0e1f2a3b4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ------------------------------------------------------------------
    # connector_packages
    # ------------------------------------------------------------------
    op.create_table(
        "connector_packages",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("package_key", sa.String(60), nullable=False),
        sa.Column("version", sa.String(40), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("manifest_json", sa.Text(), nullable=False),
        sa.Column(
            "source",
            sa.String(20),
            nullable=False,
            server_default="bundled",
        ),
        sa.Column("source_hash", sa.String(64), nullable=False),
        sa.Column(
            "status",
            sa.String(20),
            nullable=False,
            server_default="active",
        ),
        sa.Column("created_at", sa.String(30), nullable=False),
        sa.Column("updated_at", sa.String(30), nullable=False),
        sa.UniqueConstraint(
            "package_key",
            "version",
            name="uq_connector_packages_key_version",
        ),
    )
    op.create_index(
        "ix_connector_packages_key_status",
        "connector_packages",
        ["package_key", "status"],
    )
    op.create_index(
        "ix_connector_packages_status",
        "connector_packages",
        ["status"],
    )

    # ------------------------------------------------------------------
    # connections
    # ------------------------------------------------------------------
    op.create_table(
        "connections",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column(
            "package_id",
            sa.String(36),
            sa.ForeignKey(
                "connector_packages.id", ondelete="RESTRICT"
            ),
            nullable=False,
        ),
        sa.Column(
            "scope_type",
            sa.String(20),
            nullable=False,
            server_default="project",
        ),
        sa.Column("project_id", sa.String(36), nullable=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column(
            "status",
            sa.String(20),
            nullable=False,
            server_default="active",
        ),
        sa.Column(
            "health",
            sa.String(20),
            nullable=False,
            server_default="unknown",
        ),
        sa.Column(
            "config_json",
            sa.Text(),
            nullable=False,
            server_default="{}",
        ),
        sa.Column(
            "rate_limit_json",
            sa.Text(),
            nullable=False,
            server_default="{}",
        ),
        sa.Column("last_tested_at", sa.String(30), nullable=True),
        sa.Column("last_tested_result_json", sa.Text(), nullable=True),
        sa.Column("created_at", sa.String(30), nullable=False),
        sa.Column("updated_at", sa.String(30), nullable=False),
        sa.Column(
            "revision",
            sa.Integer(),
            nullable=False,
            server_default="1",
        ),
        sa.Column("deleted_at", sa.String(30), nullable=True),
    )
    op.create_index(
        "ix_connections_scope_project",
        "connections",
        ["scope_type", "project_id"],
    )
    op.create_index(
        "ix_connections_package_status",
        "connections",
        ["package_id", "status"],
    )
    op.create_index(
        "ix_connections_status_health",
        "connections",
        ["status", "health"],
    )

    # ------------------------------------------------------------------
    # connection_secrets
    # ------------------------------------------------------------------
    op.create_table(
        "connection_secrets",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column(
            "connection_id",
            sa.String(36),
            sa.ForeignKey("connections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("secret_key", sa.String(120), nullable=False),
        sa.Column(
            "backend",
            sa.String(20),
            nullable=False,
            server_default="keyring",
        ),
        sa.Column("storage_ref", sa.String(200), nullable=True),
        sa.Column("ciphertext", sa.Text(), nullable=True),
        sa.Column("nonce", sa.String(64), nullable=True),
        sa.Column("algorithm", sa.String(40), nullable=True),
        sa.Column("created_at", sa.String(30), nullable=False),
        sa.Column("updated_at", sa.String(30), nullable=False),
        sa.UniqueConstraint(
            "connection_id",
            "secret_key",
            name="uq_connection_secrets_conn_key",
        ),
    )
    op.create_index(
        "ix_connection_secrets_connection_id",
        "connection_secrets",
        ["connection_id"],
    )

    # ------------------------------------------------------------------
    # connection_state
    # ------------------------------------------------------------------
    op.create_table(
        "connection_state",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column(
            "connection_id",
            sa.String(36),
            sa.ForeignKey("connections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("state_key", sa.String(120), nullable=False),
        sa.Column("value_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.String(30), nullable=False),
        sa.Column("updated_at", sa.String(30), nullable=False),
        sa.UniqueConstraint(
            "connection_id",
            "state_key",
            name="uq_connection_state_conn_key",
        ),
    )
    op.create_index(
        "ix_connection_state_connection_id",
        "connection_state",
        ["connection_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_connection_state_connection_id",
        table_name="connection_state",
    )
    op.drop_table("connection_state")

    op.drop_index(
        "ix_connection_secrets_connection_id",
        table_name="connection_secrets",
    )
    op.drop_table("connection_secrets")

    op.drop_index(
        "ix_connections_status_health", table_name="connections"
    )
    op.drop_index(
        "ix_connections_package_status", table_name="connections"
    )
    op.drop_index(
        "ix_connections_scope_project", table_name="connections"
    )
    op.drop_table("connections")

    op.drop_index(
        "ix_connector_packages_status",
        table_name="connector_packages",
    )
    op.drop_index(
        "ix_connector_packages_key_status",
        table_name="connector_packages",
    )
    op.drop_table("connector_packages")
