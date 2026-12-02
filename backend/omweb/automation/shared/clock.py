# backend/omweb/automation/shared/clock.py

"""Time abstraction for the automation module.

All timestamps in PELDRUN Automation are stored as UTC and serialized
as ISO 8601 (RFC 3339). This module provides a single injection point
so that tests can freeze / advance time deterministically without
patching `datetime` globally.

Rules enforced here:
  * Always timezone-aware (never naive datetimes).
  * Always UTC internally; conversion to local happens at the edge
    (scheduler preview, API responses) only.
  * `utcnow()` is monotonic in tests via FakeClock.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Protocol


# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------


class Clock(Protocol):
    """Abstract clock used by application and domain services.

    Implementations MUST return timezone-aware UTC datetimes.
    """

    def now(self) -> datetime:
        """Return the current UTC time as an aware datetime."""
        ...

    def monotonic(self) -> float:
        """Return a monotonic seconds counter (for leases, retries, backoff)."""
        ...


# ---------------------------------------------------------------------------
# Production implementation
# ---------------------------------------------------------------------------


class SystemClock:
    """Real system clock. Use this in production code paths."""

    __slots__ = ()

    def now(self) -> datetime:
        return datetime.now(tz=UTC)

    def monotonic(self) -> float:
        import time as _time

        return _time.monotonic()


# ---------------------------------------------------------------------------
# Test implementation (NOT used in production)
# ---------------------------------------------------------------------------


class FakeClock:
    """Controllable clock for tests.

    Usage:
        clock = FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC))
        clock.advance(timedelta(hours=1))
        assert clock.now().hour == 1
    """

    __slots__ = ("_now", "_mono")

    def __init__(self, start: datetime | None = None, monotonic_start: float = 0.0) -> None:
        base = start if start is not None else datetime(2026, 1, 1, tzinfo=UTC)
        if base.tzinfo is None:
            raise ValueError("FakeClock requires a timezone-aware start datetime")
        self._now: datetime = base.astimezone(UTC)
        self._mono: float = monotonic_start

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._mono

    def advance(self, delta: timedelta) -> None:
        self._now = self._now + delta
        self._mono += delta.total_seconds()

    def set(self, when: datetime) -> None:
        if when.tzinfo is None:
            raise ValueError("FakeClock.set requires a timezone-aware datetime")
        self._now = when.astimezone(UTC)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def to_iso(dt: datetime) -> str:
    """Serialize an aware datetime to a canonical UTC ISO 8601 string.

    Naive datetimes are rejected — this prevents silent timezone drift.
    The trailing 'Z' is used for UTC to keep parity with JavaScript
    `Date.toISOString()` on the frontend.
    """
    if dt.tzinfo is None:
        raise ValueError("to_iso requires a timezone-aware datetime")
    return dt.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def from_iso(value: str) -> datetime:
    """Parse an ISO 8601 string into an aware UTC datetime.

    Accepts both 'Z' and '+00:00' suffixes. Naive input is rejected so
    that callers must always be explicit about the source timezone.
    """
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        raise ValueError(f"from_iso requires a timezone-aware string: {value!r}")
    return dt.astimezone(UTC)
