# backend/omweb/automation/adapters/persistence/models/connector.py

"""SQLAlchemy models for the Connector Platform.

Four tables: ``connector_packages`` (installed or bundled
connector versions), ``connections`` (configured instances),
and two per-connection auxiliary tables:

  * ``connection_secrets`` -- encrypted secret material or
    keyring references. NEVER plaintext.
  * ``connection_state``   -- small key/value store for per-
    connection runtime state (Telegram offset, IMAP
    UIDVALIDITY, ...).

Design notes
------------

1. **``connections`` uses ``RevisionMixin``.** Users edit
   connection config through the UI; two concurrent edits must
   not silently lose one. The revision column drives optimistic
   concurrency in the repository layer (``UPDATE ... WHERE
   revision = :expected``). Same pattern as ``automations``.

2. **``connector_packages`` does NOT use ``RevisionMixin``.**
   Packages are installed or removed by the system, not edited
   in place. "Installing a new version" creates a new row, not
   an UPDATE. There is no user-facing "edit the manifest"
   operation.

3. **``connection_state`` is last-write-wins.** No revision.
   The supervisor guarantees at most one running process per
   ``(package_key, version)``, so state updates for a given
   connection are serialized by construction. Adding a
   revision column would only detect a race that cannot occur.

4. **``connections.deleted_at`` enables soft delete.** Deleting
   a connection that history references (runs, outbox items)
   must not violate FK constraints. Hard delete is only
   possible after retention purges all referencing rows.

5. **No ``relationship()`` between the four models.** Per
   ADR-005, ORM relationship declarations are avoided; load
   paths are explicit in the repository. ``connections``
   referencing ``connector_packages`` is expressed as a plain
   FK -- the repository joins explicitly when it needs the
   package row.
"""

from __future__ import annotations

from sqlalchemy import (
    Boolean,
    ForeignKey,
    Index,
    String,
    Text,
    Integer,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from omweb.automation.shared.db.base import (
    Base,
    IdMixin,
    ISO_TS,
    RevisionMixin,
    TimestampMixin,
    UUID_STR,
)


# ---------------------------------------------------------------------------
# connector_packages
# ---------------------------------------------------------------------------


class ConnectorPackageModel(Base, IdMixin, TimestampMixin):
    """One row per installed or bundled connector package version."""

    __tablename__ = "connector_packages"

    package_key: Mapped[str] = mapped_column(
        String(60), nullable=False
    )
    version: Mapped[str] = mapped_column(
        String(40), nullable=False
    )
    name: Mapped[str] = mapped_column(
        String(200), nullable=False
    )
    manifest_json: Mapped[str] = mapped_column(
        Text, nullable=False
    )
    # Per-package operator permission grants. NULL means "nothing
    # granted" -- the supervisor's fail-closed default. Stored as a
    # small canonical-JSON object: {"network": bool, "filesystem": bool}.
    # See migration a1b2c3d4e5f6 for the rationale and the
    # supervisor module docstring for the in-memory contract.
    approved_permissions_json: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    source: Mapped[str] = mapped_column(
        String(20), nullable=False, default="bundled"
    )
    source_hash: Mapped[str] = mapped_column(
        String(64), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="active"
    )

    __table_args__ = (
        UniqueConstraint(
            "package_key",
            "version",
            name="uq_connector_packages_key_version",
        ),
        Index(
            "ix_connector_packages_key_status",
            "package_key",
            "status",
        ),
        Index("ix_connector_packages_status", "status"),
    )


# ---------------------------------------------------------------------------
# connections
# ---------------------------------------------------------------------------


class ConnectionModel(
    Base, IdMixin, TimestampMixin, RevisionMixin
):
    """One row per configured connection instance."""

    __tablename__ = "connections"

    package_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey(
            "connector_packages.id", ondelete="RESTRICT"
        ),
        nullable=False,
    )
    scope_type: Mapped[str] = mapped_column(
        String(20), nullable=False, default="project"
    )
    project_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True
    )
    name: Mapped[str] = mapped_column(
        String(200), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="active"
    )
    health: Mapped[str] = mapped_column(
        String(20), nullable=False, default="unknown"
    )
    config_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}"
    )
    rate_limit_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}"
    )
    last_tested_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )
    last_tested_result_json: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    # When True, the connector poller auto-restarts the process at
    # server boot. Set to True on manual start, False on manual
    # stop — so a user who explicitly stops a connection does not
    # get it back on the next restart. Disabling the connection
    # (status='disabled') is the "permanent off" action.
    auto_start: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    deleted_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )

    __table_args__ = (
        Index(
            "ix_connections_scope_project",
            "scope_type",
            "project_id",
        ),
        Index(
            "ix_connections_package_status",
            "package_id",
            "status",
        ),
        Index(
            "ix_connections_status_health",
            "status",
            "health",
        ),
    )


# ---------------------------------------------------------------------------
# connection_secrets
# ---------------------------------------------------------------------------


class ConnectionSecretModel(Base, IdMixin, TimestampMixin):
    """Encrypted secret material or keyring reference.

    ``backend == "keyring"``      -> ``storage_ref`` populated;
                                     ``ciphertext`` / ``nonce`` /
                                     ``algorithm`` NULL.

    ``backend == "encrypted_db"`` -> ``ciphertext`` + ``nonce`` +
                                     ``algorithm`` populated;
                                     ``storage_ref`` NULL.

    The invariant is enforced by the writer (Connection Manager),
    not by a DB CHECK constraint -- a future third backend (e.g.,
    a KMS reference) must not require a migration to introduce.
    """

    __tablename__ = "connection_secrets"

    connection_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("connections.id", ondelete="CASCADE"),
        nullable=False,
    )
    secret_key: Mapped[str] = mapped_column(
        String(120), nullable=False
    )
    backend: Mapped[str] = mapped_column(
        String(20), nullable=False, default="keyring"
    )
    storage_ref: Mapped[str | None] = mapped_column(
        String(200), nullable=True
    )
    ciphertext: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    nonce: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )
    algorithm: Mapped[str | None] = mapped_column(
        String(40), nullable=True
    )

    __table_args__ = (
        UniqueConstraint(
            "connection_id",
            "secret_key",
            name="uq_connection_secrets_conn_key",
        ),
        Index(
            "ix_connection_secrets_connection_id",
            "connection_id",
        ),
    )


# ---------------------------------------------------------------------------
# connection_state
# ---------------------------------------------------------------------------


class ConnectionStateModel(Base, IdMixin, TimestampMixin):
    """Per-connection runtime state (NOT secrets).

    Examples of ``state_key`` values used by bundled channels:

      * ``telegram.polling_offset``  -- last acknowledged update id
      * ``email.imap.uidvalidity``   -- mailbox UIDVALIDITY stamp
      * ``email.imap.last_uid``      -- last processed UID

    Values are stored as JSON so scalar and structured state can
    share the column. Read-modify-write is safe because the
    supervisor guarantees a single running process per
    (package_key, version) for any given connection.
    """

    __tablename__ = "connection_state"

    connection_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("connections.id", ondelete="CASCADE"),
        nullable=False,
    )
    state_key: Mapped[str] = mapped_column(
        String(120), nullable=False
    )
    value_json: Mapped[str] = mapped_column(
        Text, nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "connection_id",
            "state_key",
            name="uq_connection_state_conn_key",
        ),
        Index(
            "ix_connection_state_connection_id",
            "connection_id",
        ),
    )
