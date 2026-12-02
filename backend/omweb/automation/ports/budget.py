# backend/omweb/automation/ports/budget.py

"""Port for budget reservation and usage accounting.

Every AI step in an automation should reserve its estimated token
budget BEFORE the model call, and settle (or release) it AFTER.
This port provides the primitives for that pattern:

  * ``reserve`` -- claim a slice of the run's budget.
  * ``settle``  -- record actual consumption, close the reservation.
  * ``release`` -- close the reservation without recording consumption.
  * ``within_run_limit``   -- used by the Policy Broker.
  * ``within_daily_limit`` -- used by the daily guard.

Design notes
------------

1. **Reservations are pre-emptive, not post-hoc.**

   The whole point of reserving before the call is to prevent
   two concurrent steps in the same run from overshooting the
   budget. ``reserve`` returns ``None`` when the sum of all
   pending reservations PLUS the new one would exceed the run's
   ``max_run_tokens``. The caller (BudgetedModelGateway) maps
   ``None`` to ``ExecutionError(code="budget_exceeded")``.

2. **Stale reservations self-clean.**

   Every ``reserve`` call first transitions any pending
   reservation whose ``expires_at < now`` to ``released``. A
   worker that crashed between reserve and settle leaves a
   pending row that would otherwise block all future steps of
   that run. The cleanup runs inside the same transaction as
   the reservation insert, so it never races with a live
   settle.

3. **Daily limit is a separate check.**

   ``within_daily_limit`` reads the aggregate of
   ``usage_ledger`` for a calendar day. It does NOT reserve
   anything -- callers can use it as a pre-flight guard before
   starting a run. ``reserve`` only enforces the per-run
   budget; the daily limit is enforced at run creation time
   (Phase 9 wiring) and can also be checked here as a safety
   net.

4. **No state machine errors are silently swallowed.**

   ``settle`` on a non-pending reservation raises ``ValidationError``.
   This is deliberate: a settle after release means the caller
   lost track of state, which is a bug worth surfacing loudly.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


# ---------------------------------------------------------------------------
# DTOs
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Reservation:
    """A live budget reservation.

    Attributes:
        reservation_id: Primary key of the ``budget_reservations`` row.
        run_id: The run this reservation belongs to.
        step_id: The step that requested it.
        reserved_tokens: The estimate the caller claimed.
        created_at: When the reservation was made.
        expires_at: When the cleanup pass will release it if
            still pending.
    """

    reservation_id: str
    run_id: str
    step_id: str
    reserved_tokens: int
    created_at: str
    expires_at: str


# ---------------------------------------------------------------------------
# Port
# ---------------------------------------------------------------------------


@runtime_checkable
class BudgetPort(Protocol):
    """Reservation + accounting primitives."""

    async def reserve(
        self,
        *,
        run_id: str,
        automation_id: str,
        step_id: str,
        reserved_tokens: int,
        max_run_tokens: int | None,
        now_iso: str,
        expires_at_iso: str,
    ) -> Reservation | None:
        """Claim ``reserved_tokens`` from the run's budget.

        Returns ``None`` when the reservation would push the
        run's total pending reservation above ``max_run_tokens``.
        Returns a ``Reservation`` when successful.

        ``max_run_tokens=None`` disables the check -- the
        reservation is always created (still useful for the
        audit trail and for the stale-cleanup pass).

        ``expires_at_iso`` is when the reservation becomes
        eligible for the cleanup pass. Callers should set it to
        ``now + expected_call_timeout + slack``.
        """
        ...

    async def settle(
        self,
        reservation_id: str,
        *,
        run_id: str,
        automation_id: str,
        step_id: str,
        provider_id: str | None,
        model_id: str | None,
        input_tokens: int | None,
        output_tokens: int | None,
        now_iso: str,
    ) -> None:
        """Close a reservation with actual consumption.

        Writes a ``usage_ledger`` row and transitions the
        reservation to ``settled``.

        Raises:
            ValidationError: no pending reservation with this
                ID exists (already released, already settled, or
                never created).
        """
        ...

    async def release(
        self,
        reservation_id: str,
        *,
        now_iso: str,
    ) -> None:
        """Close a reservation WITHOUT recording consumption.

        Called when the model call failed before producing
        tokens (auth error, connection failure, etc.).
        Idempotent: releasing an already-released reservation is
        a no-op (no raise, no state change).
        """
        ...

    async def within_run_limit(
        self,
        run_id: str,
        *,
        max_run_tokens: int | None,
    ) -> bool:
        """True when ``run_id``'s consumed + reserved tokens are
        still below ``max_run_tokens``.

        ``max_run_tokens=None`` always returns ``True``.
        """
        ...

    async def within_daily_limit(
        self,
        automation_id: str,
        *,
        max_daily_tokens: int | None,
        day_start_iso: str,
        day_end_iso: str,
    ) -> bool:
        """True when the daily consumption is below the limit.

        Aggregates ``usage_ledger.total_tokens`` for rows whose
        ``recorded_at`` is in ``[day_start_iso, day_end_iso)``.
        ``max_daily_tokens=None`` always returns ``True``.
        """
        ...


__all__ = ["BudgetPort", "Reservation"]
