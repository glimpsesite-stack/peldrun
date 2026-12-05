# backend/omweb/automation/adapters/persistence/repositories/workflow_repo.py

"""Repository for workflow definitions, versions, and steps.

Implements the ``WorkflowLoader`` protocol (from
``application/workflows/execute.py``) so the ``RunWorker`` can
resolve ``(automation_id, workflow_version)`` to a
``WorkflowVersion`` entity at execution time.

Design notes
------------

1. **Manual ORM ↔ domain conversion.** Rather than depend on
   ``workflow_mapper``'s exact function names (which we would
   otherwise have to keep in sync), this repository converts
   directly. The conversion is small (three entities) and
   keeping it co-located with the queries makes the mapper
   unnecessary for this repository.

2. **One definition per automation.** The DB UNIQUE constraint
   on ``workflow_definitions.automation_id`` (see the ORM
   model docstring) is the invariant. ``get_definition_by_automation``
   relies on it to return exactly one row.

3. **Immutable versions.** ``add_version`` is INSERT-only. If a
   row with the same ``(definition_id, version)`` already
   exists, the UNIQUE constraint raises ``IntegrityError``,
   which is wrapped into ``ConcurrencyError`` -- the caller
   knows to retry with a higher version number.

4. **Step ordering is by ``order_index``.** Reconstruction of
   ``WorkflowVersion.steps`` sorts by ``order_index`` ASC.
   Mismatch between ``order_index`` values and the domain
   tuple order is impossible as long as ``add_version`` writes
   them consistently (it does).
"""

from __future__ import annotations

import json
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.models.automation import (
    AutomationModel,
)
from omweb.automation.adapters.persistence.models.workflow import (
    WorkflowDefinitionModel,
    WorkflowStepModel,
    WorkflowVersionModel,
)
from omweb.automation.domain.workflow.definition import (
    WorkflowDefinition,
    WorkflowVersion,
)
from omweb.automation.domain.workflow.step import (
    StepType,
    WorkflowStep,
)
from omweb.automation.shared.errors import (
    ConcurrencyError,
    ValidationError,
)


# ---------------------------------------------------------------------------
# Repository
# ---------------------------------------------------------------------------


class SqlWorkflowRepository:
    """SQLAlchemy-backed persistence for workflow entities."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    async def get_definition(
        self, definition_id: str
    ) -> WorkflowDefinition | None:
        if not definition_id:
            raise ValueError("definition_id must be non-empty.")
        stmt = (
            select(WorkflowDefinitionModel)
            .where(WorkflowDefinitionModel.id == definition_id)
            .execution_options(populate_existing=True)
        )
        row = (
            (await self._session.execute(stmt)).scalar_one_or_none()
        )
        return self._to_definition(row) if row else None

    async def get_definition_by_automation(
        self, automation_id: str
    ) -> WorkflowDefinition | None:
        """Return the (single) definition owned by an automation."""
        if not automation_id:
            raise ValueError("automation_id must be non-empty.")
        stmt = (
            select(WorkflowDefinitionModel)
            .where(
                WorkflowDefinitionModel.automation_id == automation_id
            )
            .execution_options(populate_existing=True)
        )
        row = (
            (await self._session.execute(stmt)).scalar_one_or_none()
        )
        return self._to_definition(row) if row else None

    async def get_version(
        self, definition_id: str, version: int
    ) -> WorkflowVersion | None:
        """Load one version including its steps (ordered)."""
        if not definition_id:
            raise ValueError("definition_id must be non-empty.")
        if version < 1:
            raise ValueError("version must be >= 1.")

        stmt = (
            select(WorkflowVersionModel)
            .where(
                WorkflowVersionModel.definition_id == definition_id,
                WorkflowVersionModel.version == version,
            )
            .execution_options(populate_existing=True)
        )
        version_row = (
            (await self._session.execute(stmt)).scalar_one_or_none()
        )
        if version_row is None:
            return None

        step_stmt = (
            select(WorkflowStepModel)
            .where(
                WorkflowStepModel.workflow_version_id
                == version_row.id
            )
            .order_by(WorkflowStepModel.order_index.asc())
            .execution_options(populate_existing=True)
        )
        step_rows = (
            (await self._session.execute(step_stmt)).scalars().all()
        )
        return self._to_version(version_row, step_rows)

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    async def add_definition(
        self, definition: WorkflowDefinition
    ) -> None:
        # Fail fast on a bad automation_id -- a FK constraint
        # violation deep inside SQLite is harder to diagnose.
        stmt = select(AutomationModel.id).where(
            AutomationModel.id == definition.automation_id
        )
        exists = (
            (await self._session.execute(stmt)).scalar_one_or_none()
        )
        if exists is None:
            raise ValidationError(
                f"Automation {definition.automation_id!r} not found.",
                extra={
                    "automation_id": definition.automation_id
                },
            )

        row = WorkflowDefinitionModel(
            id=definition.id,
            automation_id=definition.automation_id,
            name=definition.name,
            current_version=definition.current_version,
            created_at=definition.created_at,
            updated_at=definition.updated_at,
        )
        self._session.add(row)
        try:
            await self._session.flush()
        except IntegrityError as exc:
            await self._session.rollback()
            raise ConcurrencyError(
                f"Workflow definition already exists for "
                f"automation {definition.automation_id}.",
                extra={
                    "automation_id": definition.automation_id,
                },
            ) from exc

    async def add_version(
        self, version: WorkflowVersion
    ) -> None:
        version_row = WorkflowVersionModel(
            id=version.id,
            definition_id=version.definition_id,
            version=version.version,
            created_by=version.created_by,
            created_at=version.created_at,
            metadata_json=json.dumps(
                version.metadata or {},
                ensure_ascii=False,
                sort_keys=True,
            ),
        )
        self._session.add(version_row)
        await self._session.flush()

        for idx, step in enumerate(version.steps):
            retry_json = "{}"
            if step.retry is not None:
                try:
                    from dataclasses import asdict
                    retry_json = json.dumps(
                        asdict(step.retry),
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                except Exception:
                    retry_json = "{}"

            self._session.add(
                WorkflowStepModel(
                    workflow_version_id=version.id,
                    step_id=step.id,
                    order_index=idx,
                    type=step.type.value,
                    inputs_json=json.dumps(
                        step.inputs or {},
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                    settings_json=json.dumps(
                        step.settings or {},
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                    output_schema_json=(
                        json.dumps(
                            step.output_schema,
                            ensure_ascii=False,
                            sort_keys=True,
                        )
                        if step.output_schema is not None
                        else None
                    ),
                    next_on_success=step.next_on_success,
                    next_on_failure=step.next_on_failure,
                    branches_json=json.dumps(
                        step.branches or {},
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                    retry_json=retry_json,
                    timeout_seconds=step.timeout_seconds,
                    permission=step.permission,
                )
            )
        try:
            await self._session.flush()
        except IntegrityError as exc:
            await self._session.rollback()
            raise ConcurrencyError(
                f"Workflow version "
                f"{version.definition_id}@{version.version} "
                f"already exists.",
                extra={
                    "definition_id": version.definition_id,
                    "version": version.version,
                },
            ) from exc

    async def update_definition_current_version(
        self,
        definition_id: str,
        *,
        current_version: int,
        now_iso: str,
    ) -> None:
        """Bump ``current_version`` and ``updated_at`` on the definition."""
        from sqlalchemy import update

        stmt = (
            update(WorkflowDefinitionModel)
            .where(WorkflowDefinitionModel.id == definition_id)
            .values(
                current_version=current_version,
                updated_at=now_iso,
            )
        )
        result = await self._session.execute(stmt)
        if result.rowcount == 0:
            raise ValidationError(
                f"Workflow definition {definition_id!r} not found.",
                extra={"definition_id": definition_id},
            )
        await self._session.flush()

    # ------------------------------------------------------------------
    # Conversions
    # ------------------------------------------------------------------

    @staticmethod
    def _to_definition(
        row: WorkflowDefinitionModel,
    ) -> WorkflowDefinition:
        return WorkflowDefinition(
            id=row.id,
            automation_id=row.automation_id,
            name=row.name,
            current_version=row.current_version,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    @staticmethod
    def _to_version(
        version_row: WorkflowVersionModel,
        step_rows: list[WorkflowStepModel],
    ) -> WorkflowVersion:
        try:
            metadata = (
                json.loads(version_row.metadata_json)
                if version_row.metadata_json
                else {}
            )
            if not isinstance(metadata, dict):
                metadata = {}
        except Exception:
            metadata = {}

        steps = tuple(
            SqlWorkflowRepository._to_step(sr) for sr in step_rows
        )
        return WorkflowVersion(
            id=version_row.id,
            definition_id=version_row.definition_id,
            version=version_row.version,
            steps=steps,
            created_by=version_row.created_by,
            created_at=version_row.created_at,
            metadata=metadata,
        )

    @staticmethod
    def _to_step(row: WorkflowStepModel) -> WorkflowStep:
        def _load_json(raw: str | None, default):
            if not raw:
                return default
            try:
                parsed = json.loads(raw)
            except Exception:
                return default
            return parsed if isinstance(parsed, type(default)) else default

        retry_obj = None
        retry_data = _load_json(row.retry_json, {})
        if isinstance(retry_data, dict) and retry_data:
            try:
                from omweb.automation.domain.execution.retry import (
                    RetryPolicy,
                )
                retry_obj = RetryPolicy(**retry_data)
            except (ImportError, TypeError):
                retry_obj = None

        output_schema = None
        if row.output_schema_json:
            try:
                parsed = json.loads(row.output_schema_json)
                if isinstance(parsed, dict):
                    output_schema = parsed
            except Exception:
                pass

        return WorkflowStep(
            id=row.step_id,
            type=StepType(row.type),
            inputs=_load_json(row.inputs_json, {}),
            settings=_load_json(row.settings_json, {}),
            output_schema=output_schema,
            next_on_success=row.next_on_success,
            next_on_failure=row.next_on_failure,
            branches=_load_json(row.branches_json, {}),
            retry=retry_obj,
            timeout_seconds=row.timeout_seconds,
            permission=row.permission,
        )


# ---------------------------------------------------------------------------
# WorkflowLoader adapter
# ---------------------------------------------------------------------------


class RepoWorkflowLoader:
    """``WorkflowLoader`` protocol implementation backed by the repo.

    The loader opens a fresh session per call so it can be passed
    once to a long-lived ``RunWorker`` without pinning a session
    for the worker's lifetime. This matches the per-pass session
    pattern the worker itself follows.
    """

    def __init__(
        self,
        session_factory: Callable,
    ) -> None:
        self._session_factory = session_factory

    async def load(
        self,
        automation_id: str,
        workflow_version: int,
    ) -> WorkflowVersion | None:
        async with self._session_factory() as sess:
            repo = SqlWorkflowRepository(sess)
            definition = await repo.get_definition_by_automation(
                automation_id
            )
            if definition is None:
                return None
            return await repo.get_version(
                definition.id, workflow_version
            )


__all__ = ["RepoWorkflowLoader", "SqlWorkflowRepository"]
