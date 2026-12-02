# backend/omweb/automation/adapters/persistence/repositories/budget_repo.py

"""SQLAlchemy implementation of ``BudgetPort``.

Design notes
------------

1. **All operations inside the caller's transaction.**

   No commit. The caller (application layer) owns the boundary.
   This matches ``SqliteDurableQueue`` and ``SqliteScheduler``.

2. **Reserve is two statements in one transaction.**

   First: ``UPDATE budget_reservations SET status='released'
   WHERE status='pending' AND expires_at < now``. This is the
   stale-cleanup pass.

   Second: aggregate the remaining pending reservations for the
   run and insert the new row only when the total fits.

   The two run in one transaction so a concurrent reserve from
   another step in the same run cannot slip a row in between.

3. **``settle`` and ``release`` use status guards.**

   ``WHERE status = 'pending'`` ensures a double-settle (or a
   settle-after-release) either raises ``ValidationError``
   (settle) or no-ops (release). This prevents silent double
   consumption.
"""

from __future__ import annotations

import logging

from sqlalchemy import func, select, update

from omweb.automation.adapters.persistence.models.accounting import (
    BudgetReservationModel,
    UsageLedgerModel,
)
from omweb.automation.ports.budget import Reservation
from omweb.automation.shared.errors import ValidationError
from omweb.automation.shared.ids import new_id


logger = logging.getLogger(
    "omweb.automation.adapters.persistence.repositories.budget"
)


_RESERVATION_PENDING = "pending"
_RESERVATION_SETTLED = "settled"
_RESERVATION_RELEASED = "released"


class SqlBudgetRepository:
    """SQLAlchemy-backed ``BudgetPort``."""

    def __init__(self, session) -> None:
        self._session = session

    # ------------------------------------------------------------------
    # reserve
    # ------------------------------------------------------------------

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
        if not run_id or not run_id.strip():
            raise ValidationError(
                "reserve requires a non-empty run_id.",
                extra={"run_id": run_id},
            )
        if not step_id or not step_id.strip():
            raise ValidationError(
                "reserve requires a non-empty step_id.",
                extra={"step_id": step_id},
            )
        if reserved_tokens < 0:
            raise ValidationError(
                "reserved_tokens must be >= 0.",
                extra={"reserved_tokens": reserved_tokens},
            )

        # 1. Stale cleanup -- transition expired pending rows.
        await self._session.execute(
            update(BudgetReservationModel)
            .where(
                BudgetReservationModel.run_id == run_id,
                BudgetReservationModel.status
                == _RESERVATION_PENDING,
                BudgetReservationModel.expires_at < now_iso,
            )
            .values(status=_RESERVATION_RELEASED)
        )

        # 2. Availability check when max_run_tokens is set.
        if max_run_tokens is not None:
            pending_sum = await self._pending_sum(run_id)
            if pending_sum + reserved_tokens > max_run_tokens:
                logger.info(
                    "budget.reserve_rejected",
                    extra={
                        "run_id": run_id,
                        "step_id": step_id,
                        "reserved_tokens": reserved_tokens,
                        "pending_sum": pending_sum,
                        "max_run_tokens": max_run_tokens,
                    },
                )
                return None

        # 3. Insert the reservation.
        reservation_id = new_id()
        self._session.add(
            BudgetReservationModel(
                id=reservation_id,
                run_id=run_id,
                automation_id=automation_id,
                step_id=step_id,
                reserved_tokens=reserved_tokens,
                consumed_tokens=None,
                status=_RESERVATION_PENDING,
                created_at=now_iso,
                expires_at=expires_at_iso,
                settled_at=None,
            )
        )
        await self._session.flush()

        return Reservation(
            reservation_id=reservation_id,
            run_id=run_id,
            step_id=step_id,
            reserved_tokens=reserved_tokens,
            created_at=now_iso,
            expires_at=expires_at_iso,
        )

    # ------------------------------------------------------------------
    # settle
    # ------------------------------------------------------------------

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
        if not reservation_id or not reservation_id.strip():
            raise ValidationError(
                "settle requires a non-empty reservation_id.",
                extra={"reservation_id": reservation_id},
            )

        # Transition with a status guard.
        result = await self._session.execute(
            update(BudgetReservationModel)
            .where(
                BudgetReservationModel.id == reservation_id,
                BudgetReservationModel.status
                == _RESERVATION_PENDING,
            )
            .values(
                status=_RESERVATION_SETTLED,
                consumed_tokens=self._sum_opt(
                    input_tokens, output_tokens
                ),
                settled_at=now_iso,
            )
        )
        if result.rowcount == 0:
            raise ValidationError(
                f"No pending reservation with id "
                f"{reservation_id!r}.",
                extra={"reservation_id": reservation_id},
            )

        # Append the ledger row.
        self._session.add(
            UsageLedgerModel(
                id=new_id(),
                run_id=run_id,
                automation_id=automation_id,
                step_id=step_id,
                provider_id=provider_id,
                model_id=model_id,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                total_tokens=self._sum_opt(
                    input_tokens, output_tokens
                ),
                recorded_at=now_iso,
                metadata_json="{}",
            )
        )
        await self._session.flush()

    # ------------------------------------------------------------------
    # release
    # ------------------------------------------------------------------

    async def release(
        self,
        reservation_id: str,
        *,
        now_iso: str,
    ) -> None:
        if not reservation_id or not reservation_id.strip():
            raise ValidationError(
                "release requires a non-empty reservation_id.",
                extra={"reservation_id": reservation_id},
            )

        # Idempotent: no-op if the row is already non-pending.
        await self._session.execute(
            update(BudgetReservationModel)
            .where(
                BudgetReservationModel.id == reservation_id,
                BudgetReservationModel.status
                == _RESERVATION_PENDING,
            )
            .values(
                status=_RESERVATION_RELEASED,
                settled_at=now_iso,
            )
        )

    # ------------------------------------------------------------------
    # limit checks
    # ------------------------------------------------------------------

    async def within_run_limit(
        self,
        run_id: str,
        *,
        max_run_tokens: int | None,
    ) -> bool:
        if max_run_tokens is None:
            return True
        pending_sum = await self._pending_sum(run_id)
        consumed_sum = await self._consumed_sum(run_id)
        return (pending_sum + consumed_sum) <= max_run_tokens

    async def within_daily_limit(
        self,
        automation_id: str,
        *,
        max_daily_tokens: int | None,
        day_start_iso: str,
        day_end_iso: str,
    ) -> bool:
        if max_daily_tokens is None:
            return True
        stmt = select(
            func.coalesce(
                func.sum(UsageLedgerModel.total_tokens), 0
            )
        ).where(
            UsageLedgerModel.automation_id == automation_id,
            UsageLedgerModel.recorded_at >= day_start_iso,
            UsageLedgerModel.recorded_at < day_end_iso,
        )
        total = (await self._session.execute(stmt)).scalar_one()
        return int(total or 0) <= max_daily_tokens

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------

    async def _pending_sum(self, run_id: str) -> int:
        stmt = select(
            func.coalesce(
                func.sum(BudgetReservationModel.reserved_tokens), 0
            )
        ).where(
            BudgetReservationModel.run_id == run_id,
            BudgetReservationModel.status
            == _RESERVATION_PENDING,
        )
        return int(
            (await self._session.execute(stmt)).scalar_one() or 0
        )

    async def _consumed_sum(self, run_id: str) -> int:
        stmt = select(
            func.coalesce(
                func.sum(BudgetReservationModel.consumed_tokens), 0
            )
        ).where(
            BudgetReservationModel.run_id == run_id,
            BudgetReservationModel.status
            == _RESERVATION_SETTLED,
        )
        return int(
            (await self._session.execute(stmt)).scalar_one() or 0
        )

    @staticmethod
    def _sum_opt(
        a: int | None, b: int | None
    ) -> int | None:
        if a is None and b is None:
            return None
        return (a or 0) + (b or 0)


__all__ = ["SqlBudgetRepository"]
