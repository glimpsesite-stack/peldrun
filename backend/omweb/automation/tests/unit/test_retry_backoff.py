# backend/omweb/automation/tests/unit/test_retry_backoff.py

"""Unit tests for retry backoff computation.

Uses a duck-typed RetryPolicy stub so these tests do not depend on the
final field names of `domain/workflow/step.py::RetryPolicy`. The
`retry.py` module accesses only four fields, and the stub declares
exactly those. If the real RetryPolicy diverges from this shape, these
tests still run (Python does not enforce annotations at runtime), and
the contract test in `test_domain_workflow.py` (Phase 2E next batch)
will catch the divergence explicitly.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

import pytest

from omweb.automation.domain.execution.retry import (
    compute_backoff_seconds,
    should_retry,
)
from omweb.automation.shared.errors import ValidationError


# ---------------------------------------------------------------------------
# Stub policy
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _StubRetryPolicy:
    """Mirrors the four fields `retry.py` reads from RetryPolicy."""

    max_attempts: int
    initial_backoff_seconds: float
    backoff_multiplier: float
    max_backoff_seconds: float


def _policy(
    *,
    max_attempts: int = 3,
    initial: float = 1.0,
    multiplier: float = 2.0,
    max_backoff: float = 60.0,
) -> _StubRetryPolicy:
    return _StubRetryPolicy(
        max_attempts=max_attempts,
        initial_backoff_seconds=initial,
        backoff_multiplier=multiplier,
        max_backoff_seconds=max_backoff,
    )


# ---------------------------------------------------------------------------
# should_retry
# ---------------------------------------------------------------------------


class TestShouldRetry:
    def test_retry_true_below_max_attempts(self) -> None:
        p = _policy(max_attempts=3)
        assert should_retry(p, 1) is True
        assert should_retry(p, 2) is True

    def test_retry_false_at_max_attempts(self) -> None:
        p = _policy(max_attempts=3)
        assert should_retry(p, 3) is False

    def test_retry_false_when_max_attempts_is_one(self) -> None:
        p = _policy(max_attempts=1)
        assert should_retry(p, 1) is False

    def test_retry_raises_on_zero_attempt(self) -> None:
        p = _policy()
        with pytest.raises(ValidationError, match="attempt"):
            should_retry(p, 0)

    def test_retry_raises_on_negative_attempt(self) -> None:
        p = _policy()
        with pytest.raises(ValidationError, match="attempt"):
            should_retry(p, -1)


# ---------------------------------------------------------------------------
# compute_backoff_seconds
# ---------------------------------------------------------------------------


class TestComputeBackoff:
    def test_attempt_1_returns_initial(self) -> None:
        p = _policy(initial=1.0, multiplier=2.0)
        assert compute_backoff_seconds(p, 1) == 1.0

    def test_attempt_2_returns_initial_times_multiplier(self) -> None:
        p = _policy(initial=1.0, multiplier=2.0)
        assert compute_backoff_seconds(p, 2) == 2.0

    def test_attempt_3_returns_initial_times_multiplier_squared(
        self,
    ) -> None:
        p = _policy(initial=1.0, multiplier=2.0)
        assert compute_backoff_seconds(p, 3) == 4.0

    def test_capped_at_max_backoff(self) -> None:
        p = _policy(
            max_attempts=10,
            initial=1.0,
            multiplier=10.0,
            max_backoff=15.0,
        )
        assert compute_backoff_seconds(p, 1) == 1.0
        assert compute_backoff_seconds(p, 2) == 10.0
        assert compute_backoff_seconds(p, 3) == 15.0
        assert compute_backoff_seconds(p, 4) == 15.0
        # Stays capped regardless of exponent growth.
        assert compute_backoff_seconds(p, 8) == 15.0

    def test_max_attempts_one_returns_zero(self) -> None:
        # No retries possible: the policy short-circuits to 0.0 rather
        # than computing an irrelevant delay.
        p = _policy(max_attempts=1)
        assert compute_backoff_seconds(p, 1) == 0.0

    def test_raises_on_zero_attempt(self) -> None:
        p = _policy()
        with pytest.raises(ValidationError, match="attempt"):
            compute_backoff_seconds(p, 0)

    def test_no_jitter_is_deterministic(self) -> None:
        p = _policy(initial=10.0, multiplier=1.0)
        a = compute_backoff_seconds(p, 1)
        b = compute_backoff_seconds(p, 1)
        assert a == b == 10.0

    def test_jitter_within_bounds(self) -> None:
        p = _policy(initial=10.0, multiplier=1.0)
        rng = random.Random(42)
        for _ in range(20):
            v = compute_backoff_seconds(p, 1, jitter=True, rng=rng)
            # Full jitter in [0.5, 1.0] of the exact delay.
            assert 5.0 <= v <= 10.0

    def test_jitter_zero_when_delay_zero(self) -> None:
        # When max_attempts=1, delay is 0.0 even with jitter=True.
        # Multiplication by uniform(0.5, 1.0) would still yield 0.0.
        p = _policy(max_attempts=1)
        assert compute_backoff_seconds(p, 1, jitter=True) == 0.0
