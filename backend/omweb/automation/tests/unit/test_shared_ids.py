# backend/omweb/automation/tests/unit/test_shared_ids.py

"""Unit tests for `shared.ids`.

Verifies the three guarantees the rest of the codebase relies on:
  * IDs are UUIDv7 (version=7) and canonical strings.
  * IDs generated in a loop are lexicographically sortable (time-ordered).
  * `is_valid_id` accepts real UUIDs and rejects anything else.
"""

from __future__ import annotations

from uuid import UUID

from omweb.automation.shared.ids import is_valid_id, new_id, normalize_id


def test_new_id_is_uuid7_and_canonical() -> None:
    value = new_id()
    assert isinstance(value, str)
    parsed = UUID(value)
    assert parsed.version == 7
    assert str(parsed) == value
    assert len(value) == 36


def test_new_id_is_lexicographically_sortable() -> None:
    """UUIDv7 guarantees monotonicity within a millisecond window."""
    ids = [new_id() for _ in range(50)]
    assert ids == sorted(ids), (
        "UUIDv7 IDs must be lexicographically sortable to preserve "
        "SQLite index locality (plan §3.4)."
    )


def test_is_valid_id_accepts_real_uuid() -> None:
    assert is_valid_id(new_id()) is True


def test_is_valid_id_rejects_non_uuid() -> None:
    assert is_valid_id("") is False
    assert is_valid_id("not-a-uuid") is False
    assert is_valid_id(None) is False
    assert is_valid_id(123) is False


def test_normalize_id() -> None:
    raw = new_id().upper()
    assert normalize_id(raw) == raw.lower()
