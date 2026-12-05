# backend/omweb/automation/migrations/versions/20261203_0200_a1b2c3d4e5f6_add_approved_permissions_to_connector_packages.py

"""Add approved_permissions_json to connector_packages.

Revision ID: a1b2c3d4e5f6
Revises: e1f2a3b4c5d6
Create Date: 2026-12-03 02:00:00.000000

Rationale
---------
The connector supervisor holds per-package permission grants
(``network``, ``filesystem``) in memory only. On a service
restart those grants are lost, forcing the operator to re-grant
every package before any connector can start. This column
persists the grants durably:

  * Keyed by package (matching ``supervisor._approved`` keying).
  * ``NULL`` means "no grants" -- the supervisor's fail-closed
    default.
  * Stores a small JSON object
    ``{"network": bool, "filesystem": bool}`` in canonical form
    (``sort_keys=True``, compact separators).

No backfill is required: every existing row is implicitly
"nothing granted", which matches the pre-migration behavior.

Downgrade is safe under any SQLite build because we use
``batch_alter_table`` -- DROP COLUMN support is not assumed.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "a1b2c3d4e5f6"
down_revision = "e1f2a3b4c5d6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "connector_packages",
        sa.Column(
            "approved_permissions_json",
            sa.Text(),
            nullable=True,
        ),
    )


def downgrade() -> None:
    # batch_alter_table is used so the migration is portable across
    # SQLite builds that predate native DROP COLUMN (3.35+). The
    # operation is otherwise a plain column drop.
    with op.batch_alter_table("connector_packages") as batch_op:
        batch_op.drop_column("approved_permissions_json")
