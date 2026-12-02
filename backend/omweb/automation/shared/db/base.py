# backend/omweb/automation/shared/db/base.py

"""SQLAlchemy declarative base and shared column mixins.

Design rules (plan §3.4, §13.5):
  * Stable constraint naming convention so Alembic autogenerate produces
    deterministic migration file names.
  * IDs are UUIDv7 strings (TEXT), not integers, so IDs remain globally
    unique across `omweb.db` and `automation.db`.
  * Timestamps are stored as TEXT ISO 8601 in UTC (SQLite has no
    native datetime). Helpers in `shared.clock` handle the boundary.
  * Every versioned/mutable entity includes `revision` for optimistic
    concurrency and `deleted_at` for soft delete when applicable.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import MetaData, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from omweb.automation.shared.clock import to_iso
from omweb.automation.shared.ids import new_id


# ---------------------------------------------------------------------------
# Naming convention (Alembic autogenerate relies on this)
# ---------------------------------------------------------------------------


NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(table_name)s_%(column_0_name)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


# ---------------------------------------------------------------------------
# Declarative base
# ---------------------------------------------------------------------------


class Base(DeclarativeBase):
    """Declarative base shared by all automation ORM models."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


# ---------------------------------------------------------------------------
# Type aliases used across models
# ---------------------------------------------------------------------------


# UUIDv7 canonical string (36 chars). TEXT is used instead of BLOB for
# readability in sqlite CLI and for compatibility with FTS5 rowids.
UUID_STR = String(36)
# ISO 8601 UTC timestamp string.
ISO_TS = String(32)
# JSON payloads are stored as TEXT (canonical JSON) to avoid the
# complexity of SQLite JSONB and to keep migrations simple.
JSON_TEXT = Text


# ---------------------------------------------------------------------------
# Mixins
# ---------------------------------------------------------------------------


class IdMixin:
    """Provides a UUIDv7 `id` primary key, generated client-side.

    We generate IDs client-side rather than via SQLite AUTOINCREMENT so
    that IDs are known before flush (needed for outbox / provenance).
    """

    id: Mapped[str] = mapped_column(
        UUID_STR,
        primary_key=True,
        default=new_id,
    )


class TimestampMixin:
    """Adds `created_at` / `updated_at` ISO 8601 UTC columns.

    We use Python-side defaults so timestamps are always UTC-aware and
    stable regardless of SQLite's localtime behaviour.
    """

    created_at: Mapped[str] = mapped_column(
        ISO_TS,
        nullable=False,
        default=lambda: to_iso(_utcnow()),
    )
    updated_at: Mapped[str] = mapped_column(
        ISO_TS,
        nullable=False,
        default=lambda: to_iso(_utcnow()),
        onupdate=lambda: to_iso(_utcnow()),
    )


class RevisionMixin:
    """Optimistic concurrency via a monotonically increasing `revision`.

    Callers MUST check `WHERE id = ? AND revision = ?` in UPDATEs and
    increment the revision on success. A zero-row result means a
    `ConcurrencyError` should be raised by the repository.
    """

    revision: Mapped[int] = mapped_column(
        default=1,
        nullable=False,
    )


class SoftDeleteMixin:
    """Adds `deleted_at` for soft-deletable entities (plan §3.4)."""

    deleted_at: Mapped[str | None] = mapped_column(
        ISO_TS,
        nullable=True,
        default=None,
    )

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _utcnow() -> datetime:
    """Deferred UTC now — avoids importing clock.SystemClock at module load."""
    from datetime import UTC

    return datetime.now(tz=UTC)


__all__ = [
    "Base",
    "ISO_TS",
    "IdMixin",
    "JSON_TEXT",
    "NAMING_CONVENTION",
    "RevisionMixin",
    "SoftDeleteMixin",
    "TimestampMixin",
    "UUID_STR",
]
