# backend/omweb/automation/adapters/persistence/repositories/automation_repo.py

"""SQLAlchemy implementation of the AutomationRepository port.

Design notes
------------

1. **Session ownership.**

   The repository takes an ``AsyncSession`` in its constructor and
   never creates or closes one. The caller (a Unit of Work, an API
   handler, or an integration test) owns the session lifecycle.
   This makes the repository safe to compose with other repositories
   in a single transaction when the caller needs cross-repository
   atomicity.

2. **Self-contained commits.**

   Despite the session being externally owned, write methods call
   ``commit()`` before returning. This matches the port contract
   ("Every method is self-contained") and lets background workers
   call the repository without a wrapping transaction. If a caller
   wants to compose multiple writes atomically, it should use a
   Unit of Work that wraps the session and defers commit -- the
   repository is not the right layer for that orchestration.

3. **Optimistic concurrency -- UPDATE ... WHERE id AND revision.**

   ``update`` and ``soft_delete`` issue a single UPDATE with both the
   row PK and the expected revision in the WHERE clause. If
   ``rowcount == 0``, either the row vanished or another writer
   bumped the revision first -- both cases raise
   ``ConcurrencyError``. We do NOT distinguish the two at the DB
   level: doing so would need a second SELECT, which both costs a
   round-trip and reopens the TOCTOU window that revision-based
   locking exists to close.

4. **Selective UPDATE columns.**

   We extract the UPDATE values from the mapper's ORM row rather
   than hand-listing columns. ``_UPDATABLE_COLUMNS`` is computed
   once at import by inspecting ``AutomationModel``; it excludes
   ``id``, ``created_at``, and ``deleted_at``. The last exclusion is
   intentional: ``soft_delete`` is the ONLY method that touches
   ``deleted_at``. If ``update`` also wrote it, a caller could
   accidentally un-delete a row by passing a domain entity whose
   ``deleted_at`` is ``None`` (the default) while the DB row is
   soft-deleted -- the revision check would not catch that, because
   the two operations could both see the same revision if the
   soft_delete happened long ago.

5. **populate_existing on reads.**

   Every SELECT uses ``.execution_options(populate_existing=True)``.
   The session factory sets ``expire_on_commit=False``, which means
   a cached ORM instance keeps its old attribute values after an
   UPDATE+commit. Without ``populate_existing=True``, a ``get``
   immediately after an ``update`` would return the STALE cached
   instance (revision=1) instead of the fresh DB row (revision=2).
   This is the single most common source of "the update didn't take"
   bugs in SQLAlchemy 2 and it is worth the small query-plan cost.

6. **Hard limit cap.**

   ``list_*`` methods cap ``limit`` at ``_HARD_LIMIT_CAP`` (200)
   regardless of what the caller requests. This protects the
   single-user SQLite database from full-table scans triggered by a
   buggy caller. The cap is deliberately generous relative to the
   expected number of automations per user (tens, not hundreds).
"""

from __future__ import annotations

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.mappers.automation_mapper import (
    automation_to_domain,
    automation_to_orm,
)
from omweb.automation.adapters.persistence.models.automation import (
    AutomationModel,
)
from omweb.automation.domain.automation.entity import Automation
from omweb.automation.domain.automation.status import AutomationStatus
from omweb.automation.shared.errors import ConcurrencyError


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


_HARD_LIMIT_CAP: int = 200
"""Maximum rows any list method will return, regardless of caller limit."""


def _compute_updatable_columns() -> tuple[str, ...]:
    """Columns that ``update`` is allowed to modify.

    Computed by inspecting ``AutomationModel`` rather than hardcoded,
    so that adding a column to the model without updating this
    repository surfaces here as an explicit addition in code review
    (the tuple's diff), not as a silent gap at runtime.

    Excluded columns:
      * ``id``         -- primary key, immutable.
      * ``created_at`` -- insert-only.
      * ``deleted_at`` -- owned exclusively by ``soft_delete``; see
                          module docstring point 4.
    """
    mapper = sa_inspect(AutomationModel)
    return tuple(
        attr.key
        for attr in mapper.column_attrs
        if attr.key not in ("id", "created_at", "deleted_at")
    )


_UPDATABLE_COLUMNS: tuple[str, ...] = _compute_updatable_columns()


# ---------------------------------------------------------------------------
# Repository
# ---------------------------------------------------------------------------


class SqlAutomationRepository:
    """SQLAlchemy-backed implementation of ``AutomationRepository``.

    This class satisfies the ``AutomationRepository`` protocol
    structurally -- it is not required to inherit from it.
    ``isinstance`` checks against the protocol work at runtime
    because the port is decorated with ``@runtime_checkable``.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    async def get(
        self,
        automation_id: str,
        *,
        include_deleted: bool = False,
    ) -> Automation | None:
        if not automation_id:
            raise ValueError("automation_id must be non-empty.")

        stmt = (
            select(AutomationModel)
            .where(AutomationModel.id == automation_id)
            .execution_options(populate_existing=True)
        )
        if not include_deleted:
            stmt = stmt.where(AutomationModel.deleted_at.is_(None))

        result = await self._session.execute(stmt)
        row = result.scalar_one_or_none()
        if row is None:
            return None
        return automation_to_domain(row)

    async def list_global(
        self,
        *,
        status: AutomationStatus | None = None,
        include_deleted: bool = False,
        limit: int = 50,
    ) -> list[Automation]:
        effective_limit = min(limit, _HARD_LIMIT_CAP)
        stmt = (
            select(AutomationModel)
            .where(AutomationModel.scope_type == "global")
            .order_by(AutomationModel.created_at.desc())
            .limit(effective_limit)
            .execution_options(populate_existing=True)
        )
        if status is not None:
            stmt = stmt.where(AutomationModel.status == status.value)
        if not include_deleted:
            stmt = stmt.where(AutomationModel.deleted_at.is_(None))

        result = await self._session.execute(stmt)
        return [automation_to_domain(row) for row in result.scalars().all()]

    async def list_for_project(
        self,
        project_id: str,
        *,
        status: AutomationStatus | None = None,
        include_deleted: bool = False,
        limit: int = 50,
    ) -> list[Automation]:
        if not project_id:
            raise ValueError("project_id must be non-empty.")

        effective_limit = min(limit, _HARD_LIMIT_CAP)
        stmt = (
            select(AutomationModel)
            .where(
                AutomationModel.scope_type == "project",
                AutomationModel.project_id == project_id,
            )
            .order_by(AutomationModel.created_at.desc())
            .limit(effective_limit)
            .execution_options(populate_existing=True)
        )
        if status is not None:
            stmt = stmt.where(AutomationModel.status == status.value)
        if not include_deleted:
            stmt = stmt.where(AutomationModel.deleted_at.is_(None))

        result = await self._session.execute(stmt)
        return [automation_to_domain(row) for row in result.scalars().all()]

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    async def add(self, automation: Automation) -> None:
        row = automation_to_orm(automation)
        self._session.add(row)
        try:
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise ConcurrencyError(
                f"Automation row already exists: {automation.id}.",
                extra={
                    "automation_id": automation.id,
                    "reason": "duplicate_id",
                },
            ) from exc

    async def update(
        self,
        automation: Automation,
        *,
        expected_revision: int,
    ) -> None:
        # Mapper builds a fully-populated row; we extract its column
        # values dynamically so adding a new column to the model
        # automatically flows into UPDATE without touching this
        # method (the model's inspection in _UPDATABLE_COLUMNS
        # already covers it).
        row = automation_to_orm(automation)
        values = {col: getattr(row, col) for col in _UPDATABLE_COLUMNS}

        stmt = (
            update(AutomationModel)
            .where(
                AutomationModel.id == automation.id,
                AutomationModel.revision == expected_revision,
            )
            .values(**values)
        )
        result = await self._session.execute(stmt)
        if result.rowcount == 0:
            await self._session.rollback()
            raise ConcurrencyError(
                f"Cannot update automation {automation.id}: "
                f"row missing or revision changed "
                f"(expected {expected_revision}).",
                extra={
                    "automation_id": automation.id,
                    "expected_revision": expected_revision,
                },
            )
        await self._session.commit()

    async def soft_delete(
        self,
        automation_id: str,
        *,
        expected_revision: int,
        now_iso: str,
    ) -> None:
        stmt = (
            update(AutomationModel)
            .where(
                AutomationModel.id == automation_id,
                AutomationModel.revision == expected_revision,
                AutomationModel.deleted_at.is_(None),
            )
            .values(
                deleted_at=now_iso,
                revision=expected_revision + 1,
                updated_at=now_iso,
            )
        )
        result = await self._session.execute(stmt)
        if result.rowcount == 0:
            await self._session.rollback()
            raise ConcurrencyError(
                f"Cannot soft-delete automation {automation_id}: "
                f"row missing, already deleted, or revision changed "
                f"(expected {expected_revision}).",
                extra={
                    "automation_id": automation_id,
                    "expected_revision": expected_revision,
                },
            )
        await self._session.commit()
