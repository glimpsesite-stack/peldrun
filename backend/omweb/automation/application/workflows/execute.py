# backend/omweb/automation/application/workflows/execute.py

"""Workflow executor -- the core of durable run execution.

Given a run id, execute every step of the workflow version pinned by
that run, in order, persisting a ``StepRun`` row per attempt. The
executor is IDEMPOTENT: re-invoking it on a run that already
succeeded is a no-op, and re-invoking it on a run that was
interrupted mid-step picks up from the last safe point (steps that
already succeeded are skipped, steps that were running are retried
as a new attempt).

Design notes
------------

1. **Durable execution, step by step.**

   For each step:
     1. If a ``StepRun`` with status SUCCEEDED already exists for
        this (run_id, step_id), skip.
     2. Otherwise, compute ``next_attempt_number`` (1 if fresh,
        N+1 after N failures) and create a NEW StepRun row.
     3. Transition it to RUNNING.
     4. Execute (Phase 3: no-op for all step types).
     5. Transition it to SUCCEEDED with an output payload.

   A crash anywhere in this loop leaves the DB in a consistent
   state: StepRun rows record exactly what happened, and re-running
   the executor resumes from the next un-SUCCEEDED step.

2. **WorkflowLoader is injected, not constructed here.**

   The executor does not know how to fetch a workflow version from
   the DB. It receives a ``WorkflowLoader`` protocol implementation
   via its constructor. In Phase 3 tests, the loader is a small
   test helper that reads directly from the ORM; in Phase 4, it
   will become ``WorkflowRepository``.

3. **The executor does NOT manage the queue lease.**

   That is the worker's job. The executor's contract is:
   "executed this run to a terminal state (SUCCEEDED or FAILED)."
   Whether the queue then marks the item "done" or "dead" is the
   worker's concern.

4. **Error handling: fail the run, not the exception.**

   Any exception during step execution is caught, logged, and
   translated into ``run.with_status(FAILED, error=...)``. The
   exception is NOT re-raised to the worker -- the worker would just
   re-raise it to the queue, which would requeue the item, which
   would re-execute the failing step, indefinitely. Failing the run
   is the correct terminal outcome. If the caller wants automatic
   retry at the run level, that is a Phase 4+ concern (retry_policy
   on the Automation).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from omweb.automation.application.workflows.step_dispatcher import (
    StepDispatcher,
    StepResult,
)
from omweb.automation.domain.automation.status import (
    RunStatus,
    StepRunStatus,
)
from omweb.automation.domain.execution.run import Run
from omweb.automation.domain.execution.step_run import (
    StepRun,
    new_step_run,
)
from omweb.automation.domain.workflow.definition import (
    WorkflowVersion,
)
from omweb.automation.domain.workflow.step import WorkflowStep
from omweb.automation.ports.run_repository import RunRepository
from omweb.automation.ports.step_run_repository import (
    StepRunRepository,
)
from omweb.automation.shared.errors import ExecutionError
from omweb.automation.shared.signals import RunPausedForApproval


logger = logging.getLogger("omweb.automation.execute")


# ---------------------------------------------------------------------------
# WorkflowLoader protocol
# ---------------------------------------------------------------------------


@runtime_checkable
class WorkflowLoader(Protocol):
    """Loads the workflow version a run is pinned to.

    Implementations may be in-memory fakes (tests), ORM-backed
    repositories (Phase 4), or cached loaders (performance work
    later). The executor only cares about the contract.
    """

    async def load(
        self,
        automation_id: str,
        workflow_version: int,
    ) -> WorkflowVersion | None:
        """Return the pinned workflow, or None if not found."""
        ...


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class WorkflowExecutor:
    """Durable, idempotent run executor."""

    run_repo: RunRepository
    step_run_repo: StepRunRepository
    workflow_loader: WorkflowLoader
    # Optional: when present, step execution goes through the
    # StepDispatcher (Phase 4). When None, the executor behaves
    # exactly as in Phase 3 -- every step is a no-op success. This
    # keeps existing tests and callers fully backward compatible.
    dispatcher: StepDispatcher | None = None

    async def execute(self, run_id: str, *, now_iso: str) -> Run:
        """Execute the run to a terminal state. Returns the final run."""
        run = await self.run_repo.get(run_id)
        if run is None:
            raise ExecutionError(
                f"Run {run_id} not found -- queue is stale.",
                extra={"run_id": run_id, "reason": "run_missing"},
            )

        # Idempotency: already terminal -> nothing to do.
        if run.is_terminal:
            logger.info(
                "execute.run_already_terminal",
                extra={
                    "run_id": run.id,
                    "status": run.status.value,
                },
            )
            return run

        # PENDING -> RUNNING.
        if run.status is RunStatus.PENDING:
            running = run.with_status(RunStatus.RUNNING, now_iso=now_iso)
            await self.run_repo.update_status(
                running, expected_status=RunStatus.PENDING
            )
            run = running
        elif run.status is RunStatus.WAITING_APPROVAL:
            # Phase 11.2 resume path. The run was paused for
            # approval; the operator has since approved it and
            # the run was re-enqueued. The approval decision is
            # durable (Phase 11.2's resume use case decides it
            # BEFORE enqueuing), so the Policy Broker's
            # ``find_approved`` will short-circuit with ``allow``
            # on re-execution -- the ACTION step will not re-pause.
            #
            # ``error={}`` clears the ``waiting_approval`` pause
            # marker from the run's error field. ``with_status``
            # treats ``None`` as "keep current", so passing
            # ``None`` (the default) would leave the stale marker
            # in place; an empty dict is the correct signal for
            # "no active error".
            running = run.with_status(
                RunStatus.RUNNING,
                now_iso=now_iso,
                error={},
            )
            await self.run_repo.update_status(
                running,
                expected_status=RunStatus.WAITING_APPROVAL,
            )
            run = running

        # Load workflow.
        workflow = await self.workflow_loader.load(
            run.automation_id, run.workflow_version
        )
        if workflow is None:
            return await self._fail_run(
                run,
                now_iso=now_iso,
                code="workflow_not_found",
                message=(
                    f"Workflow {run.automation_id}@{run.workflow_version} "
                    f"not found."
                ),
            )

        # Execute steps with a substitution context.
        #
        # ``context`` starts with the trigger (the run's own input
        # payload, set by ``inbox_worker`` when the run was
        # created). Each step's output is written back so later
        # steps can reference ``{{<step_id>.<field>}}``. The AI
        # task's prompts and the action's payload are substituted
        # against this context before use.
        #
        # ``RunPausedForApproval`` is a control-flow signal, NOT
        # an error. Caught first; transitions the run to
        # ``WAITING_APPROVAL`` for the approval UI to resume.
        run_context: dict[str, Any] = {
            "trigger": dict(run.input_payload or {}),
        }
        try:
            for step in workflow.steps:
                step_output = await self._execute_step(
                    run, step, now_iso=now_iso, context=run_context
                )
                if step_output is not None:
                    run_context[step.id] = step_output
        except RunPausedForApproval as pause:
            logger.info(
                "execute.run_paused_for_approval",
                extra={
                    "run_id": run.id,
                    "step_id": pause.step_id,
                    "approval_id": pause.approval_id,
                    "decision_id": pause.decision_id,
                },
            )
            return await self._pause_run(
                run, now_iso=now_iso, signal=pause
            )
        except Exception as exc:
            logger.exception(
                "execute.step_failed",
                extra={"run_id": run.id, "error": str(exc)},
            )
            return await self._fail_run(
                run,
                now_iso=now_iso,
                code="step_execution_failed",
                message=str(exc),
            )

        # RUNNING -> SUCCEEDED.
        succeeded = run.with_status(
            RunStatus.SUCCEEDED, now_iso=now_iso
        )
        await self.run_repo.update_status(
            succeeded, expected_status=RunStatus.RUNNING
        )
        logger.info(
            "execute.run_succeeded",
            extra={"run_id": run.id},
        )
        return succeeded

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _execute_step(
        self,
        run: Run,
        step: WorkflowStep,
        *,
        now_iso: str,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Execute one step. Returns the step's output dict, or None
        if the step was skipped (already succeeded in a prior attempt).

        The returned output feeds the run-level ``context`` dict so
        later steps can reference it via ``{{<step_id>.<field>}}``.
        """
        # Idempotency at step level: skip if this step already
        # succeeded in this run.
        existing = await self.step_run_repo.list_for_run_and_step(
            run.id, step.id
        )
        for existing_sr in existing:
            if existing_sr.status is StepRunStatus.SUCCEEDED:
                # Return the previously persisted output so the
                # context still has this step's data.
                prev = getattr(existing_sr, "output_payload", None)
                return dict(prev) if isinstance(prev, dict) else None

        # Compute attempt number.
        attempt = await self.step_run_repo.next_attempt_number(
            run.id, step.id
        )

        # Create StepRun in PENDING.
        step_run = new_step_run(
            run_id=run.id,
            step_id=step.id,
            attempt=attempt,
            idempotency_key=f"{run.id}:{step.id}:{attempt}",
            now_iso=now_iso,
            input_payload={
                "step_type": step.type.value,
                "attempt": attempt,
            },
        )
        await self.step_run_repo.add(step_run)

        # PENDING -> RUNNING.
        running = step_run.with_status(
            StepRunStatus.RUNNING, now_iso=now_iso
        )
        await self.step_run_repo.update_status(
            running, expected_status=StepRunStatus.PENDING
        )

        # Dispatch the step via the StepDispatcher (Phase 4). When no
        # dispatcher is configured, this returns None and the step
        # succeeds with a minimal payload -- identical to Phase 3
        # behavior, so existing callers and tests are unaffected.
        dispatch_result = await self._dispatch_step(
            step, running, now_iso=now_iso, context=context
        )

        if dispatch_result is not None:
            output_payload = dispatch_result.output
            token_usage = dispatch_result.token_usage
        else:
            output_payload = {
                "step_id": step.id,
                "step_type": step.type.value,
            }
            token_usage = None

        # RUNNING -> SUCCEEDED.
        # NOTE: ``token_usage`` is persisted as a first-class kwarg
        # on ``StepRun.with_status`` -- see the pending-assumption
        # note in ``docs/incidents/phase4.md``. If the StepRun
        # entity does not yet support this kwarg, this is the only
        # line that must change.
        succeeded = running.with_status(
            StepRunStatus.SUCCEEDED,
            now_iso=now_iso,
            output_payload=output_payload,
            token_usage=token_usage,
        )
        await self.step_run_repo.update_status(
            succeeded, expected_status=StepRunStatus.RUNNING
        )
        return output_payload

    async def _dispatch_step(
        self,
        step: WorkflowStep,
        step_run: StepRun,
        *,
        now_iso: str,
        context: dict[str, Any] | None = None,
    ) -> StepResult | None:
        """Dispatch the step to the configured dispatcher.

        ``context`` is the run-level substitution context (see
        ``step_dispatcher.py`` module docstring). It is forwarded
        verbatim to the dispatcher, which forwards it to each
        executor that performs template substitution.
        """
        if self.dispatcher is None:
            return None
        return await self.dispatcher.execute(
            step, step_run, now_iso=now_iso, context=context
        )

    async def _pause_run(
        self,
        run: Run,
        *,
        now_iso: str,
        signal: RunPausedForApproval,
    ) -> Run:
        """Transition RUNNING -> WAITING_APPROVAL after a pause signal.

        Only transitions when the run is still RUNNING. A run that
        is already terminal (another worker advanced it) is
        returned unchanged -- idempotency across concurrent
        workers is preserved without a lock.

        The ``error`` field carries the approval metadata so the
        UI can surface the pending approval without a second
        query. Field names match ``RunPausedForApproval``'s
        attributes exactly (see ``signals.as_error_payload``).
        """
        if run.status is not RunStatus.RUNNING:
            return run
        waiting = run.with_status(
            RunStatus.WAITING_APPROVAL,
            now_iso=now_iso,
            error=signal.as_error_payload(),
        )
        await self.run_repo.update_status(
            waiting, expected_status=RunStatus.RUNNING
        )
        return waiting

    async def _fail_run(
        self,
        run: Run,
        *,
        now_iso: str,
        code: str,
        message: str,
    ) -> Run:
        # Only transition if the run is still RUNNING.
        if run.status is not RunStatus.RUNNING:
            return run
        failed = run.with_status(
            RunStatus.FAILED,
            now_iso=now_iso,
            error={"code": code, "message": message},
        )
        await self.run_repo.update_status(
            failed, expected_status=RunStatus.RUNNING
        )
        # NOTE: ``message`` is a reserved attribute on every
        # ``LogRecord`` instance; passing it through ``extra`` raises
        # ``KeyError: "Attempt to overwrite 'message'"`` at emit time
        # and would swallow the real failure (the DB update above
        # already succeeded, so the run would appear FAILED while the
        # worker still saw an unhandled exception). ``error_message``
        # is the non-reserved equivalent.
        logger.warning(
            "execute.run_failed",
            extra={
                "run_id": run.id,
                "code": code,
                "error_message": message,
            },
        )
        return failed
