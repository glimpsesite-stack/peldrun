# backend/omweb/automation/adapters/persistence/repositories/step_run_repo.py

"""SQLAlchemy implementation of the StepRunRepository port.

Design notes
------------

1. **Same optimistic-concurrency pattern as run_repo.**

   ``update_status`` issues ``UPDATE ... WHERE id = ? AND status = ?``
   with the caller-supplied ``expected_status``. Zero-row result
   raises ``ConcurrencyError``.

2. **Attempt numbering is a MAX query.**

   ``next_attempt_number`` issues ``SELECT MAX(attempt) FROM
   run_steps WHERE run_id = ? AND step_id = ?``. This is a single
   index-covered read (the ``uq_run_steps_run_step_attempt`` index
   is on ``(run_id, step_id, attempt)`` and SQLite can serve MAX
   from it). Concurrent retries may both observe the same MAX and
   attempt the same INSERT -- the UNIQUE constraint on
   ``(run_id, step_id, attempt)`` rejects the loser. That is the
   intended outcome.

3. **Ordering is chronological.**

   ``list_for_run`` orders by ``(created_at ASC, attempt ASC)``.
   The first key dominates: two attempts of the same step are
   separated by their creation order. Only if two rows share a
   ``created_at`` (same-second boundary under a slow clock) does
   the attempt number provide the tiebreak.

4. **Selective UPDATE columns.**

   Same ``sa_inspect`` derivation pattern as run_repo. Immutable
   columns excluded: ``id``, ``created_at``, ``run_id``,
   ``step_id``, ``attempt``, ``idempotency_key``,
   ``input_payload_json``.
"""

from __future__ import annotations

from sqlalchemy import func, inspect as sa_inspect
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.mappers.step_run_mapper import (
    step_run_to_domain,
    step_run_to_orm,
)
from omweb.automation.adapters.persistence.models.execution import (
    RunStepModel,
)
from omweb.automation.domain.automation.status import StepRunStatus
from omweb.automation.domain.execution.step_run import StepRun
from omweb.automation.shared.errors import ConcurrencyError


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


_IMMUTABLE_STEP_RUN_COLUMNS: frozenset[str] = frozenset(
    {
        "id",
        "created_at",
        "run_id",
        "step_id",
        "attempt",
        "idempotency_key",
        "input_payload_json",
    }
)
"""Columns that must NOT be written by ``update_status``."""


def _compute_updatable_columns() -> tuple[str, ...]:
    mapper = sa_inspect(RunStepModel)
    return tuple(
        attr.key
        for attr in mapper.column_attrs
        if attr.key not in _IMMUTABLE_STEP_RUN_COLUMNS
    )


_STEP_RUN_UPDATABLE_ON_TRANSITION: tuple[str, ...] = (
    _compute_updatable_columns()
)


# ---------------------------------------------------------------------------
# Repository
# ---------------------------------------------------------------------------


class SqlStepRunRepository:
    """SQLAlchemy-backed implementation of ``StepRunRepository``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    async def get(self, step_run_id: str) -> StepRun | None:
        if not step_run_id:
            raise ValueError("step_run_id must be non-empty.")

        stmt = (
            select(RunStepModel)
            .where(RunStepModel.id == step_run_id)
            .execution_options(populate_existing=True)
        )
        result = await self._session.execute(stmt)
        row = result.scalar_one_or_none()
        if row is None:
            return None
        return step_run_to_domain(row)

    async def find_by_idempotency_key(self, key: str) -> StepRun | None:
        if not key:
            raise ValueError("idempotency_key must be non-empty.")

        stmt = (
            select(RunStepModel)
            .where(RunStepModel.idempotency_key == key)
            .execution_options(populate_existing=True)
        )
        result = await self._session.execute(stmt)
        row = result.scalar_one_or_none()
        if row is None:
            return None
        return step_run_to_domain(row)

    async def list_for_run(self, run_id: str) -> list[StepRun]:
        if not run_id:
            raise ValueError("run_id must be non-empty.")

        stmt = (
            select(RunStepModel)
            .where(RunStepModel.run_id == run_id)
            .order_by(
                RunStepModel.created_at.asc(),
                RunStepModel.attempt.asc(),
            )
            .execution_options(populate_existing=True)
        )
        result = await self._session.execute(stmt)
        return [
            step_run_to_domain(row) for row in result.scalars().all()
        ]

    async def list_for_run_and_step(
        self,
        run_id: str,
        step_id: str,
    ) -> list[StepRun]:
        if not run_id:
            raise ValueError("run_id must be non-empty.")
        if not step_id:
            raise ValueError("step_id must be non-empty.")

        stmt = (
            select(RunStepModel)
            .where(
                RunStepModel.run_id == run_id,
                RunStepModel.step_id == step_id,
            )
            .order_by(RunStepModel.attempt.asc())
            .execution_options(populate_existing=True)
        )
        result = await self._session.execute(stmt)
        return [
            step_run_to_domain(row) for row in result.scalars().all()
        ]

    async def next_attempt_number(
        self,
        run_id: str,
        step_id: str,
    ) -> int:
        if not run_id:
            raise ValueError("run_id must be non-empty.")
        if not step_id:
            raise ValueError("step_id must be non-empty.")

        stmt = select(func.max(RunStepModel.attempt)).where(
            RunStepModel.run_id == run_id,
            RunStepModel.step_id == step_id,
        )
        result = await self._session.execute(stmt)
        max_attempt = result.scalar()
        return (max_attempt or 0) + 1

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    async def add(self, step_run: StepRun) -> None:
        row = step_run_to_orm(step_run)
        self._session.add(row)
        try:
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise ConcurrencyError(
                f"StepRun insert conflicted (duplicate id, "
                f"idempotency_key, or (run, step, attempt)): "
                f"{step_run.id}.",
                extra={
                    "step_run_id": step_run.id,
                    "run_id": step_run.run_id,
                    "step_id": step_run.step_id,
                    "attempt": step_run.attempt,
                    "reason": "duplicate",
                },
            ) from exc

    async def update_status(
        self,
        step_run: StepRun,
        *,
        expected_status: StepRunStatus,
    ) -> None:
        row = step_run_to_orm(step_run)
        values = {
            col: getattr(row, col)
            for col in _STEP_RUN_UPDATABLE_ON_TRANSITION
        }

        stmt = (
            update(RunStepModel)
            .where(
                RunStepModel.id == step_run.id,
                RunStepModel.status == expected_status.value,
            )
            .values(**values)
        )
        result = await self._session.execute(stmt)
        if result.rowcount == 0:
            await self._session.rollback()
            raise ConcurrencyError(
                f"Cannot transition step run {step_run.id} from "
                f"{expected_status.value} to "
                f"{step_run.status.value}: row missing or status "
                f"changed.",
                extra={
                    "step_run_id": step_run.id,
                    "run_id": step_run.run_id,
                    "expected_status": expected_status.value,
                    "target_status": step_run.status.value,
                },
            )
        await self._session.commit()
