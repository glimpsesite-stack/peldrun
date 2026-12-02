# backend/omweb/automation/adapters/models/budgeted_model_gateway.py

"""Wrapper around ``ModelGateway`` that enforces Automation budgets.

Every AI step goes through this wrapper when the automation has
``budgets.max_run_tokens`` or ``budgets.max_daily_tokens``
configured. The wrapper reserves an estimate BEFORE the model
call, then settles with actuals AFTER, releasing on failure.

Design notes
------------

1. **Reservation pattern, not post-hoc accounting.**

   Reserving before the call is the only way to prevent two
   concurrent steps in the SAME run from overshooting the
   budget. A post-hoc check would let both calls proceed and
   overshoot, then fail on the second. Reservation prevents the
   second from ever starting.

2. **Token estimate is conservative.**

   The estimate is ``input_chars/3 + max_output_tokens``. This
   is deliberately higher than the real consumption for two
   reasons:

   * It never under-counts, so the reservation is always
     sufficient. Settle overwrites the estimate with the real
     number from the provider.
   * ``max_output_tokens`` is the hard ceiling the request
     declared; a request that produces fewer tokens simply
     settles for less, which is fine.

3. **Daily limit is checked before reserving.**

   ``within_daily_limit`` reads the aggregate of
   ``usage_ledger`` for the current day. A run whose previous
   steps already used the day's budget gets rejected before
   even attempting the reservation. This is the outer guard;
   the reservation's per-run check is the inner guard.

4. **Settle failures do not fail the step.**

   Tokens were already consumed. If settle raises (rare -- a
   DB hiccup, a concurrent cleanup) we log and return the
   result anyway. The step succeeds, and the ledger row may be
   missing -- the next run's ``_pending_sum`` query still
   accounts for the pending reservation, so overspending is
   still prevented on subsequent steps.

5. **Release is best-effort on inner failure.**

   When the inner gateway raises, the wrapper releases the
   reservation so subsequent steps can reuse the budget slot.
   If the release itself fails, the reservation will be
   cleaned up by the next ``reserve`` call's stale-cleanup
   pass. Either way, the failure propagates to the caller.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Callable

from omweb.automation.ports.budget import BudgetPort
from omweb.automation.ports.model_gateway import (
    ModelGateway,
    StructuredGenerationRequest,
    StructuredGenerationResult,
)
from omweb.automation.shared.clock import SystemClock
from omweb.automation.shared.errors import ExecutionError


logger = logging.getLogger(
    "omweb.automation.adapters.models.budgeted_gateway"
)


# ---------------------------------------------------------------------------
# Token estimate
# ---------------------------------------------------------------------------


def estimate_tokens_for_request(
    request: StructuredGenerationRequest,
) -> int:
    """Estimate the max tokens this request may consume.

    Formula: ``(prompt_chars + schema_chars) / 3 + max_output_tokens``.
    Conservative over-count -- see module docstring design note 2.
    """
    prompt_chars = len(request.system_prompt or "") + len(
        request.user_prompt or ""
    )
    try:
        schema_chars = len(
            json.dumps(
                request.output_schema or {},
                ensure_ascii=False,
                sort_keys=True,
            )
        )
    except Exception:
        schema_chars = 200  # defensive; unknown schema size
    prompt_estimate = max(1, (prompt_chars + schema_chars) // 3 + 1)
    return prompt_estimate + int(request.max_output_tokens)


# ---------------------------------------------------------------------------
# ISO arithmetic helper
# ---------------------------------------------------------------------------


def _add_seconds(iso: str, seconds: int) -> str:
    """Return ``iso + seconds`` as a canonical UTC ISO string."""
    base = iso[:-1] + "+00:00" if iso.endswith("Z") else iso
    try:
        dt = datetime.fromisoformat(base)
    except ValueError as exc:
        raise ExecutionError(
            f"Invalid ISO 8601 timestamp for expiry: {iso!r}",
            extra={"iso": iso},
        ) from exc
    return (
        (dt + timedelta(seconds=int(seconds)))
        .astimezone(timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


# ---------------------------------------------------------------------------
# Wrapper
# ---------------------------------------------------------------------------


class BudgetedModelGateway:
    """``ModelGateway`` decorator that enforces budget reservations."""

    def __init__(
        self,
        inner: ModelGateway,
        budget_port: BudgetPort,
        *,
        run_id: str,
        automation_id: str,
        step_id: str,
        budgets: dict,
        now_iso_fn: Callable[[], str] | None = None,
        reservation_ttl_seconds: int = 300,
        daily_start_iso: str | None = None,
        daily_end_iso: str | None = None,
    ) -> None:
        if not run_id or not run_id.strip():
            raise ValueError("run_id must be non-empty.")
        if not automation_id or not automation_id.strip():
            raise ValueError("automation_id must be non-empty.")
        if not step_id or not step_id.strip():
            raise ValueError("step_id must be non-empty.")
        if reservation_ttl_seconds <= 0:
            raise ValueError(
                "reservation_ttl_seconds must be positive."
            )
        self._inner = inner
        self._budget = budget_port
        self._run_id = run_id
        self._automation_id = automation_id
        self._step_id = step_id
        self._budgets = dict(budgets or {})
        self._ttl = reservation_ttl_seconds
        self._now = now_iso_fn or SystemClock().now_iso
        self._daily_start = daily_start_iso
        self._daily_end = daily_end_iso

    # ------------------------------------------------------------------
    # ModelGateway implementation
    # ------------------------------------------------------------------

    async def generate_structured(
        self,
        request: StructuredGenerationRequest,
    ) -> StructuredGenerationResult:
        max_run = self._read_int("max_run_tokens")
        max_daily = self._read_int("max_daily_tokens")

        # 1. Daily guard (outer).
        if (
            max_daily is not None
            and self._daily_start is not None
            and self._daily_end is not None
        ):
            ok = await self._budget.within_daily_limit(
                self._automation_id,
                max_daily_tokens=max_daily,
                day_start_iso=self._daily_start,
                day_end_iso=self._daily_end,
            )
            if not ok:
                raise ExecutionError(
                    f"Daily token budget exceeded for automation "
                    f"{self._automation_id!r}.",
                    extra={
                        "code": "daily_budget_exceeded",
                        "automation_id": self._automation_id,
                        "max_daily_tokens": max_daily,
                    },
                )

        # 2. Estimate + reserve.
        estimated = estimate_tokens_for_request(request)
        now = self._now()
        expires = _add_seconds(now, self._ttl)

        reservation = await self._budget.reserve(
            run_id=self._run_id,
            automation_id=self._automation_id,
            step_id=self._step_id,
            reserved_tokens=estimated,
            max_run_tokens=max_run,
            now_iso=now,
            expires_at_iso=expires,
        )
        if reservation is None:
            raise ExecutionError(
                f"Run token budget exceeded: requesting "
                f"{estimated} tokens for step {self._step_id!r}.",
                extra={
                    "code": "budget_exceeded",
                    "run_id": self._run_id,
                    "step_id": self._step_id,
                    "estimated_tokens": estimated,
                    "max_run_tokens": max_run,
                },
            )

        # 3. Call the inner gateway.
        try:
            result = await self._inner.generate_structured(request)
        except Exception:
            # Best-effort release. A failure here is logged but
            # never masks the inner error.
            try:
                await self._budget.release(
                    reservation.reservation_id,
                    now_iso=self._now(),
                )
            except Exception as rel_exc:
                logger.warning(
                    "budgeted_gateway.release_failed",
                    extra={
                        "reservation_id": reservation.reservation_id,
                        "error": str(rel_exc),
                    },
                )
            raise

        # 4. Settle with actuals. Failures do NOT fail the step.
        try:
            await self._budget.settle(
                reservation.reservation_id,
                run_id=self._run_id,
                automation_id=self._automation_id,
                step_id=self._step_id,
                provider_id=request.model.provider_id,
                model_id=request.model.model_id,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                now_iso=self._now(),
            )
        except Exception as settle_exc:
            logger.warning(
                "budgeted_gateway.settle_failed",
                extra={
                    "reservation_id": reservation.reservation_id,
                    "error": str(settle_exc),
                },
            )

        return result

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _read_int(self, key: str) -> int | None:
        raw = self._budgets.get(key)
        if isinstance(raw, bool):
            return None
        if isinstance(raw, int) and raw > 0:
            return raw
        if isinstance(raw, float) and raw > 0:
            return int(raw)
        return None


__all__ = ["BudgetedModelGateway", "estimate_tokens_for_request"]
