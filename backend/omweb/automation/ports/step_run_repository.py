# backend/omweb/automation/ports/step_run_repository.py

"""Protocol for the StepRun repository.

Same status-based optimistic concurrency as RunRepository, plus
attempt-aware operations that the workflow engine needs for retries.

Contract points
---------------

1. **Attempt numbering.**

   Each retry of a step produces a NEW StepRun row with
   ``attempt = previous_max + 1``. The
   ``next_attempt_number(run_id, step_id)`` method returns this
   value; the caller builds the new entity via
   ``new_step_run(..., attempt=next_attempt_number(...))`` and calls
   ``add``.

   A concurrent retry from two callers can both receive the same
   attempt number. The UNIQUE constraint on
   ``(run_id, step_id, attempt)`` makes the second INSERT fail.
   That is the intended outcome -- the losing caller reloads and
   retries with a fresh attempt number.

2. **Chronological ordering.**

   ``list_for_run`` returns step attempts in creation order
   (``created_at ASC, attempt ASC``). That is the order they were
   executed and the order a human reviewer expects in the UI.

3. **Same idempotency contract as Run.**

   ``idempotency_key`` is UNIQUE. ``add`` lets a duplicate surface
   as ``ConcurrencyError`` -- the caller must reconcile via
   ``find_by_idempotency_key``.

4. **No soft delete.**

   Step runs are cascaded when their parent run is deleted; there
   is no standalone retention path for step rows.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omweb.automation.domain.automation.status import StepRunStatus
from omweb.automation.domain.execution.step_run import StepRun


@runtime_checkable
class StepRunRepository(Protocol):
    """Persistence port for the StepRun aggregate."""

    # -- Reads ----------------------------------------------------

    async def get(self, step_run_id: str) -> StepRun | None:
        """Return the step run by ID, or None if absent."""
        ...

    async def find_by_idempotency_key(self, key: str) -> StepRun | None:
        """Return the step run whose ``idempotency_key`` matches."""
        ...

    async def list_for_run(self, run_id: str) -> list[StepRun]:
        """Return ALL step attempts for a run, in execution order.

        Sorted by (created_at ASC, attempt ASC). Used by the
        recovery worker (load all step history) and by the UI's
        run-timeline view.
        """
        ...

    async def list_for_run_and_step(
        self,
        run_id: str,
        step_id: str,
    ) -> list[StepRun]:
        """Return every attempt of one step within a run.

        Sorted by attempt ASC. Used by the retry logic to inspect
        what already happened to a step before deciding to retry.
        """
        ...

    async def next_attempt_number(
        self,
        run_id: str,
        step_id: str,
    ) -> int:
        """Return 1 for a fresh step, N+1 if attempt N exists.

        Raises:
            ValueError: if ``run_id`` or ``step_id`` is empty.
        """
        ...

    # -- Writes ---------------------------------------------------

    async def add(self, step_run: StepRun) -> None:
        """Insert a new step run.

        Raises:
            ConcurrencyError: on duplicate ``id``, duplicate
                ``idempotency_key``, or duplicate
                ``(run_id, step_id, attempt)``.
        """
        ...

    async def update_status(
        self,
        step_run: StepRun,
        *,
        expected_status: StepRunStatus,
    ) -> None:
        """Persist a status transition under optimistic concurrency.

        Only transition-affecting columns are written:
        ``status``, ``output_payload_json``, ``error_json``,
        ``started_at``, ``finished_at``, ``duration_ms``,
        ``token_usage_json``, ``context_references_json``,
        ``updated_at``.

        Raises:
            ConcurrencyError: if zero rows were updated.
        """
        ...
