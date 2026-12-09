# backend/omweb/automation/domain/execution/retry.py

"""Pure retry/backoff computation for step execution.

The policy shape lives on `WorkflowStep.retry` (`RetryPolicy`). This
module computes the *delay* before the next attempt, based on the
current attempt number and the policy. It does NOT sleep — the worker
is responsible for honoring the returned delay via `asyncio.sleep` or
a durable scheduled wake-up.

Formula (plan §11.8):
    delay = min(max_backoff, initial * multiplier ** (attempt - 1))

Deterministic — no jitter by default, because deterministic tests are
more valuable than production-side hedging for a domain that already
retries at the queue layer with jitter. A jitter option is provided
for callers that need it (opt-in).

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

import random

from omweb.automation.domain.workflow.step import RetryPolicy
from omweb.automation.shared.errors import ValidationError


#: Default retry policy for V2 graph nodes. Chosen for the
#: common case: a transient network error should retry a
#: handful of times with exponential backoff, capped at 30s
#: so a single failing node does not block its run for more
#: than ~7 seconds of sleep per attempt cycle (1 + 2 + 4).
#:
#: Overridden per-node via ``NodeDefinition.default_retry``.
#: Total worst-case time before terminal failure for a node
#: that opts into this default: 3 attempts × (exec + backoff).
DEFAULT_NODE_RETRY_POLICY = RetryPolicy(
    max_attempts=3,
    initial_backoff_seconds=1.0,
    backoff_multiplier=2.0,
    max_backoff_seconds=30.0,
)


def compute_backoff_seconds(
    policy: RetryPolicy,
    attempt: int,
    *,
    jitter: bool = False,
    rng: random.Random | None = None,
) -> float:
    """Compute the delay before the next attempt.

    Args:
        policy: Retry policy from the step definition.
        attempt: The 1-indexed attempt number that *just* failed.
            `attempt=1` means the initial attempt failed and we are
            computing the delay before attempt 2.
        jitter: When True, multiply by a uniform random factor in
            [0.5, 1.0] (full jitter upper-bounded at the exact value).
        rng: Optional `random.Random` for deterministic testing.

    Returns:
        Delay in seconds (>= 0).

    Raises:
        ValidationError: if `attempt < 1`.
    """
    if attempt < 1:
        raise ValidationError("attempt must be >= 1.")

    # No retries possible if max_attempts is 1.
    if policy.max_attempts <= 1:
        return 0.0

    # Delay before attempt N is based on (N - 1) retries already done.
    exponent = max(0, attempt - 1)
    delay = policy.initial_backoff_seconds * (policy.backoff_multiplier ** exponent)
    delay = min(delay, policy.max_backoff_seconds)

    if jitter and delay > 0:
        source = rng if rng is not None else random
        delay *= source.uniform(0.5, 1.0)

    return float(delay)


def should_retry(policy: RetryPolicy, attempt: int) -> bool:
    """Return True if another attempt should be made.

    `attempt` is the number of attempts already completed (including
    the one that just failed). A policy with `max_attempts=3` allows
    attempts 1, 2, 3 — so `should_retry` is True after attempts 1 and 2,
    and False after attempt 3.
    """
    if attempt < 1:
        raise ValidationError("attempt must be >= 1.")
    return attempt < policy.max_attempts


def is_transient_error(exc: BaseException) -> bool:
    """Return True when ``exc`` is likely to clear on retry.

    Classification:

      * **Domain errors** (``ValidationError``,
        ``ConfigurationError``, ``NotFoundError``) — PERMANENT.
        The same input cannot succeed, so retrying wastes the
        backoff budget and delays the user-visible failure.

      * **Resource errors** (``FileNotFoundError``,
        ``PermissionError``) — PERMANENT. The underlying file
        or permission will not appear between attempts.

      * **Network errors** (``TimeoutError``,
        ``ConnectionError``) — TRANSIENT. The classic jitter
        case: try again and it usually succeeds.

      * **Everything else** — TRANSIENT by default. The retry
        budget bounds the cost, and unexpected exceptions
        (thread pools, cache warmups, transient SQLite locks)
        frequently clear on a fresh attempt.

    The conservative default (unknown → retry) is deliberate: a
    spurious retry of a permanent error costs at most
    ``max_backoff_seconds × (max_attempts - 1)`` of latency,
    while a spurious NON-retry of a transient error fails the
    run — a worse outcome. Callers who need the opposite bias
    can override the policy per-node.
    """
    # Local import keeps the module importable in contexts where
    # ``shared.errors`` pulls in extra dependencies (e.g. pydantic
    # in some deployments). The cost is one import at exception
    # time -- negligible against the backoff schedule.
    from omweb.automation.shared.errors import (
        ConfigurationError,
        NotFoundError,
        ValidationError,
    )

    # Permanent: domain-level rejections.
    if isinstance(
        exc, (ValidationError, ConfigurationError, NotFoundError)
    ):
        return False

    # Permanent: filesystem/permission (won't change on retry).
    if isinstance(exc, (FileNotFoundError, PermissionError)):
        return False

    # Transient: network / timeout.
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True

    # Default: transient. See the docstring for the rationale.
    return True
