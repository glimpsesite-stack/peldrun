# backend/omweb/automation/shared/ids.py

"""Identifier utilities for the automation module.

All identifiers use UUIDv7 to preserve time-ordered lexicographic sorting,
which improves SQLite B-tree index locality for queue and inbox tables.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from uuid import UUID

from uuid6 import uuid7


def new_id() -> str:
    """Return a new UUIDv7 identifier as a canonical lowercase string."""
    return str(uuid7())


def is_valid_id(value: object) -> bool:
    """Return True if value is a valid UUID string representation."""
    if not isinstance(value, (str, bytes)):
        return False
    try:
        UUID(str(value))
        return True
    except (ValueError, AttributeError, TypeError):
        return False


def normalize_id(value: str) -> str:
    """Normalize a UUID string to its canonical lowercase hyphenated form."""
    return str(UUID(value))
