# backend/omweb/automation/adapters/persistence/repositories/run_repo.py

"""SQLAlchemy implementation of the RunRepository port.

Design notes
------------

1. **Status-based optimistic concurrency.**

   Runs have no ``revision`` column. ``update_status`` issues
   ``UPDATE ... WHERE id = ? AND status = ?`` (expected_status). A
   zero-row result means another writer advanced the run first --
   ``ConcurrencyError`` is raised.

   This is safer than a revision counter for runs because the
   state machine itself is the natural concurrency primitive: a
   PENDING run can only transition to RUNNING once. Two workers
   racing to start the same run produce a natural winner and a
   natural loser, both correct.

2. **Selective UPDATE columns.**

   ``_RUN_UPDATABLE_ON_TRANSITION`` is computed once at import by
   inspecting ``RunModel``. It excludes immutable columns
   (``id``, ``created_at``, ``automation_id``, ``project_id``,
   ``workflow_version``, ``trigger_kind``, ``trigger_event_id``,
   ``scheduled_for``, ``idempotency_key``, ``input_payload_json``).
   Adding a new mutable column to the model automatically flows
   into UPDATE without touching this method -- the same pattern
   used by automation_repo.

3. **Duplicate idempotency_key handling.**

   Both the PK and the ``idempotency_key`` UNIQUE index surface as
   ``IntegrityError``. Both are wrapped into ``ConcurrencyError``
   because from the caller's perspective the outcome is identical:
   "this run already exists, go look it up via
   find_by_idempotency_key." A more granular exception would just
   force every caller to write the same catch-and-reconcile code.

4. **populate_existing on reads.**

   Every SELECT uses ``.execution_options(populate_existing=True)``
   -- see automation_repo for the full rationale. This is
   essential for the update-then-get pattern: without it, the
   session returns the STALE cached instance (status=pending)
   instead of the fresh DB row (status=running).
"""

from __future__ import annotations

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.mappers.run_mapper import (
    run_to_domain,
    run_to_orm,
)
from omweb.automation.adapters.persistence.models.execution import (
    RunModel,
)
from omweb.automation.domain.automation.status import RunStatus
from omweb.automation.domain.execution.run import Run
from omweb.automation.shared.errors import ConcurrencyError


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


_HARD_LIMIT_CAP: int = 200
"""Maximum rows any list method will return, regardless of caller limit."""


_IMMUTABLE_RUN_COLUMNS: frozenset[str] = frozenset(
    {
        "id",
        "created_at",
        "automation_id",
        "project_id",
        "workflow_version",
        "trigger_kind",
        "trigger_event_id",
        "scheduled_for",
        "idempotency_key",
        "input_payload_json",
    }
)
"""Columns that must NOT be written by ``update_status``.

These encode the run's identity and origin -- changing them
post-creation would falsify the audit trail. Excluded from
``_RUN_UPDATABLE_ON_TRANSITION`` by design.
"""


def _compute_updatable_columns() -> tuple[str, ...]:
    """Columns that ``update_status`` is allowed to modify.

    Computed by inspecting ``RunModel`` so that adding a mutable
    column to the model surfaces here as an explicit auto-inclusion
    in code review (the exclusion set has to be updated
    consciously, not silently).
    """
    mapper = sa_inspect(RunModel)
    return tuple(
        attr.key
        for attr in mapper.column_attrs
        if attr.key not in _IMMUTABLE_RUN_COLUMNS
    )


_RUN_UPDATABLE_ON_TRANSITION: tuple[str, ...] = _compute_updatable_columns()


# ---------------------------------------------------------------------------
# Repository
# ---------------------------------------------------------------------------


class SqlRunRepository:
    """SQLAlchemy-backed implementation of ``RunRepository``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    async def get(self, run_id: str) -> Run | None:
        if not run_id:
            raise ValueError("run_id must be non-empty.")

        stmt = (
            select(RunModel)
            .where(RunModel.id == run_id)
            .execution_options(populate_existing=True)
        )
        result = await self._session.execute(stmt)
        row = result.scalar_one_or_none()
        if row is None:
            return None
        return run_to_domain(row)

    async def find_by_idempotency_key(self, key: str) -> Run | None:
        if not key:
            raise ValueError("idempotency_key must be non-empty.")

        stmt = (
            select(RunModel)
            .where(RunModel.idempotency_key == key)
            .execution_options(populate_existing=True)
        )
        result = await self._session.execute(stmt)
        row = result.scalar_one_or_none()
        if row is None:
            return None
        return run_to_domain(row)

    async def list_by_automation(
        self,
        automation_id: str,
        *,
        status: RunStatus | None = None,
        limit: int = 50,
    ) -> list[Run]:
        if not automation_id:
            raise ValueError("automation_id must be non-empty.")

        effective_limit = min(limit, _HARD_LIMIT_CAP)
        stmt = (
            select(RunModel)
            .where(RunModel.automation_id == automation_id)
            .order_by(RunModel.created_at.desc())
            .limit(effective_limit)
            .execution_options(populate_existing=True)
        )
        if status is not None:
            stmt = stmt.where(RunModel.status == status.value)

        result = await self._session.execute(stmt)
        return [run_to_domain(row) for row in result.scalars().all()]

    async def list_by_project(
        self,
        project_id: str,
        *,
        status: RunStatus | None = None,
        limit: int = 50,
    ) -> list[Run]:
        if not project_id:
            raise ValueError("project_id must be non-empty.")

        effective_limit = min(limit, _HARD_LIMIT_CAP)
        stmt = (
            select(RunModel)
            .where(RunModel.project_id == project_id)
            .order_by(RunModel.created_at.desc())
            .limit(effective_limit)
            .execution_options(populate_existing=True)
        )
        if status is not None:
            stmt = stmt.where(RunModel.status == status.value)

        result = await self._session.execute(stmt)
        return [run_to_domain(row) for row in result.scalars().all()]

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    async def add(self, run: Run) -> None:
        row = run_to_orm(run)
        self._session.add(row)
        try:
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise ConcurrencyError(
                f"Run insert conflicted (duplicate id or "
                f"idempotency_key): {run.id}.",
                extra={
                    "run_id": run.id,
                    "idempotency_key": run.idempotency_key,
                    "reason": "duplicate",
                },
            ) from exc

    async def update_status(
        self,
        run: Run,
        *,
        expected_status: RunStatus,
    ) -> None:
        row = run_to_orm(run)
        values = {
            col: getattr(row, col)
            for col in _RUN_UPDATABLE_ON_TRANSITION
        }

        stmt = (
            update(RunModel)
            .where(
                RunModel.id == run.id,
                RunModel.status == expected_status.value,
            )
            .values(**values)
        )
        result = await self._session.execute(stmt)
        if result.rowcount == 0:
            await self._session.rollback()
            raise ConcurrencyError(
                f"Cannot transition run {run.id} from "
                f"{expected_status.value} to {run.status.value}: "
                f"row missing or status changed.",
                extra={
                    "run_id": run.id,
                    "expected_status": expected_status.value,
                    "target_status": run.status.value,
                },
            )
        await self._session.commit()
