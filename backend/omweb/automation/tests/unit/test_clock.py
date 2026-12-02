# backend/omweb/automation/tests/unit/test_clock.py

"""Unit tests for `shared.clock`.

Covers the timezone-safety contract: no function in the module may
silently accept or produce a naive datetime, and `to_iso` must
produce the JavaScript-compatible `Z` suffix.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from omweb.automation.shared.clock import (
    FakeClock,
    SystemClock,
    from_iso,
    to_iso,
)


def test_system_clock_now_is_aware_utc() -> None:
    now = SystemClock().now()
    assert now.tzinfo is not None
    assert now.utcoffset() == timedelta(0)


def test_system_clock_monotonic_non_decreasing() -> None:
    c = SystemClock()
    a = c.monotonic()
    b = c.monotonic()
    assert b >= a


def test_fake_clock_advance() -> None:
    c = FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC))
    assert to_iso(c.now()) == "2026-01-01T00:00:00Z"
    c.advance(timedelta(hours=2, minutes=30))
    assert to_iso(c.now()) == "2026-01-01T02:30:00Z"


def test_fake_clock_rejects_naive_start() -> None:
    with pytest.raises(ValueError):
        FakeClock(start=datetime(2026, 1, 1))


def test_fake_clock_set_rejects_naive() -> None:
    c = FakeClock()
    with pytest.raises(ValueError):
        c.set(datetime(2026, 1, 1))


def test_to_iso_rejects_naive() -> None:
    with pytest.raises(ValueError):
        to_iso(datetime(2026, 1, 1))


def test_to_iso_uses_z_suffix() -> None:
    dt = datetime(2026, 5, 4, 12, 0, 0, tzinfo=UTC)
    assert to_iso(dt) == "2026-05-04T12:00:00Z"


def test_from_iso_accepts_z_and_plus_zero() -> None:
    a = from_iso("2026-05-04T12:00:00Z")
    b = from_iso("2026-05-04T12:00:00+00:00")
    assert a == b
    assert a.tzinfo == UTC


def test_from_iso_rejects_naive() -> None:
    with pytest.raises(ValueError):
        from_iso("2026-05-04T12:00:00")


def test_roundtrip() -> None:
    dt = datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC)
    assert from_iso(to_iso(dt)) == dt
