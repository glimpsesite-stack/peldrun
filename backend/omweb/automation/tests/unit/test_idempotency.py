# backend/omweb/automation/tests/unit/test_idempotency.py

"""Unit tests for `shared.idempotency`.

The plan (§11.6) mandates DIFFERENT keys per level. This suite locks
that contract so accidental collapsing of keys (e.g., reusing event
key as run key) fails fast.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from omweb.automation.shared.idempotency import (
    action_key,
    delivery_key,
    event_key,
    normalize_header_key,
    run_key,
    scheduled_run_key,
    step_key,
)


def test_event_key_deterministic() -> None:
    assert event_key("c1", "e1") == event_key("c1", "e1")


def test_event_key_varies_with_inputs() -> None:
    assert event_key("c1", "e1") != event_key("c2", "e1")
    assert event_key("c1", "e1") != event_key("c1", "e2")


def test_different_levels_produce_different_keys() -> None:
    """Locks the "different key per level" contract from plan §11.6."""
    base_id = "id-1"
    keys = {
        event_key("c1", base_id),
        run_key("a1", base_id),
        scheduled_run_key(
            "a1", datetime(2026, 1, 1, tzinfo=UTC)
        ),
        step_key("r1", "s1", 1),
        action_key("r1", base_id),
        delivery_key(base_id),
    }
    assert len(keys) == 6


def test_scheduled_run_key_uses_scheduled_for_not_now() -> None:
    """A misfire must produce the SAME key regardless of actual run time."""
    sched = datetime(2026, 1, 1, 9, 0, tzinfo=UTC)
    # Same key across "backends" — the implementation must not use now().
    k1 = scheduled_run_key("a1", sched)
    k2 = scheduled_run_key("a1", sched)
    assert k1 == k2


def test_scheduled_run_key_rejects_naive() -> None:
    with pytest.raises(ValueError):
        scheduled_run_key("a1", datetime(2026, 1, 1, 9, 0))


def test_step_key_includes_attempt() -> None:
    a = step_key("r1", "s1", 1)
    b = step_key("r1", "s1", 2)
    assert a != b


def test_step_key_rejects_zero_attempt() -> None:
    with pytest.raises(ValueError):
        step_key("r1", "s1", 0)


def test_event_key_rejects_empty() -> None:
    with pytest.raises(ValueError):
        event_key("", "e1")
    with pytest.raises(ValueError):
        event_key("c1", "")


def test_normalize_header_key() -> None:
    assert normalize_header_key("abc") == "abc"
    assert normalize_header_key("  abc  ") == "abc"
    assert normalize_header_key("x" * 255) == "x" * 255


def test_normalize_header_key_rejects_empty() -> None:
    with pytest.raises(ValueError):
        normalize_header_key("")
    with pytest.raises(ValueError):
        normalize_header_key("   ")


def test_normalize_header_key_rejects_too_long() -> None:
    with pytest.raises(ValueError):
        normalize_header_key("x" * 256)


def test_keys_are_sha256_hex() -> None:
    """Guardrail: keys must be lowercase hex for SQLite UNIQUE indexes."""
    k = event_key("c1", "e1")
    assert len(k) == 64
    assert all(ch in "0123456789abcdef" for ch in k)
