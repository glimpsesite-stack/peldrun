# backend/omweb/automation/ports/run_repository.py

"""Protocol for the Run repository.

Runs use a STATUS-BASED optimistic concurrency model rather than a
revision counter (see the RunModel docstring in
adapters/persistence/models/execution.py for why). Every
``update_status`` call passes BOTH the new domain entity AND the
``expected_status`` (the status the caller believes the DB is
currently at). Implementations MUST issue:

    UPDATE runs SET ... WHERE id = ? AND status = ?

A zero-row result means another writer advanced the run first, or
the run was deleted. Both cases raise ``ConcurrencyError``.

Contract points
---------------

1. **Idempotency at the DB.**

   ``idempotency_key`` carries a UNIQUE index. ``add`` lets the
   underlying ``IntegrityError`` become ``ConcurrencyError`` -- it
   does NOT attempt to silently return the existing row. Callers
   who need "get or create" behavior must call
   ``find_by_idempotency_key`` first and decide explicitly.

2. **Transitions are validated by the domain.**

   ``update_status`` assumes the caller already produced the new
   entity via ``Run.with_status(target, ...)``, which itself calls
   ``assert_run_transition``. The repository never re-validates the
   status transition table -- that is domain territory. The DB
   check is only "did the expected_status match?".

3. **No soft delete.**

   Runs are hard-deleted by retention policy. ``get`` returns the
   row unconditionally if it exists; there is no ``include_deleted``
   toggle.

4. **Project scope is denormalised.**

   ``Run.project_id`` is copied from the automation's scope at
   creation time. ``list_by_project`` uses this column directly --
   it never JOINs back to ``automations``. That keeps the query
   index-covered and O(log n).
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omweb.automation.domain.automation.status import RunStatus
from omweb.automation.domain.execution.run import Run


@runtime_checkable
class RunRepository(Protocol):
    """Persistence port for the Run aggregate."""

    # -- Reads ----------------------------------------------------

    async def get(self, run_id: str) -> Run | None:
        """Return the run by ID, or None if absent.

        Raises:
            ValueError: if ``run_id`` is empty (programming error,
                not a "not found" case).
        """
        ...

    async def find_by_idempotency_key(self, key: str) -> Run | None:
        """Return the run whose ``idempotency_key`` matches, or None.

        Used by the create_run use case to make the idempotency
        guarantee explicit: two callers with the same trigger event
        both compute the same key, and the second caller gets back
        the run created by the first.

        Raises:
            ValueError: if ``key`` is empty.
        """
        ...

    async def list_by_automation(
        self,
        automation_id: str,
        *,
        status: RunStatus | None = None,
        limit: int = 50,
    ) -> list[Run]:
        """Return runs for an automation, newest first.

        Implementations MUST cap ``limit`` at a hard maximum (200)
        to prevent accidental full-table scans.
        """
        ...

    async def list_by_project(
        self,
        project_id: str,
        *,
        status: RunStatus | None = None,
        limit: int = 50,
    ) -> list[Run]:
        """Return project-scoped runs, newest first.

        The project_id column is denormalised -- no JOIN to
        automations is performed.
        """
        ...

    # -- Writes ---------------------------------------------------

    async def add(self, run: Run) -> None:
        """Insert a new run.

        Raises:
            ConcurrencyError: on duplicate ``id`` or duplicate
                ``idempotency_key``. Both surface as the same
                exception because both mean "this run already exists
                in some form" and the caller must reconcile by
                calling ``find_by_idempotency_key``.
        """
        ...

    async def update_status(
        self,
        run: Run,
        *,
        expected_status: RunStatus,
    ) -> None:
        """Persist a status transition under optimistic concurrency.

        The caller MUST pass the NEW domain entity (produced by
        ``run.with_status(target, ...)``) AND the status the DB
        was at when the run was loaded. If the DB status no longer
        matches ``expected_status``, the UPDATE affects zero rows
        and ``ConcurrencyError`` is raised.

        Only transition-affecting columns are written:
        ``status``, ``output_payload_json``, ``error_json``,
        ``started_at``, ``finished_at``, ``updated_at``. Every
        other column is immutable after creation.

        Raises:
            ConcurrencyError: if zero rows were updated.
        """
        ...
