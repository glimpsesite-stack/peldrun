# backend/omweb/automation/workers/run_worker.py

"""Run worker -- the process that executes leased runs.

One ``RunWorker`` instance lives inside the automation service's
asyncio loop. It repeatedly:

    1. Leases one queue item (or nothing, in which case it sleeps).
    2. Loads the run and its parent automation via the repositories.
    3. Builds a per-run ``StepDispatcher`` via ``dispatcher_factory``.
    4. Builds a ``WorkflowExecutor`` and executes the run.
    5. Reports success or failure back to the queue.

The worker does NOT own a long-lived session. Every iteration opens
a fresh session, uses it, and closes it. This is what makes the
worker resilient: a poisoned session (network error, corrupted
connection, etc.) is garbage-collected on the next iteration
instead of poisoning the worker's entire lifetime.

Design notes
------------

1. **Per-run dispatcher, not a shared one.**

   Earlier versions of this worker accepted a single ``dispatcher``
   shared across every leased run. That was a design bug: the
   dispatcher embeds the automation_id, project_id, and default
   model -- all of which are PER-AUTOMATION values, not global
   constants. Sharing one dispatcher across runs meant every run
   saw the first automation's model and policies, regardless of
   the actual ``automation_id`` on the run row.

   The worker now prefers ``dispatcher_factory`` -- a callable that
   receives ``(run, automation, session)`` and returns a freshly
   built ``StepDispatcher`` scoped to that specific automation.
   See ``DispatcherFactory`` below for the contract.

2. **``dispatcher`` remains for tests.**

   Tests that exercise only queue mechanics do not want to stand
   up the full PeldrunModelGateway + PolicyBroker stack. They can
   pass a pre-built ``dispatcher`` (often a fake) and the worker
   will use it verbatim for every run -- identical to the previous
   behavior. The two parameters are mutually exclusive: passing
   both raises ``ValueError`` at construction time.

3. **``dispatcher_factory`` errors fail the queue item.**

   Unlike the legacy ``dispatcher`` path, a factory that raises
   (e.g., because the automation row vanished between lease and
   load) MUST NOT fall back to a no-op dispatcher. Silent fallback
   would let a misconfigured run succeed with fake output -- worse
   than failing loudly. The worker catches the exception
   uniformly and fails the queue item with a descriptive error.

4. **Terminal state is the queue's, not the run's.**

   After ``execute()`` returns, the run is guaranteed to be in a
   terminal state (SUCCEEDED or FAILED at the domain level).
   ``queue.complete()`` is what marks the queue item as "done" --
   "the worker finished handling this item." These are different
   concerns and are kept separate deliberately.

5. **Error handling: never crash the loop.**

   Any exception during execution or completion is logged and
   swallowed. The worker's job is to keep the loop alive no matter
   what individual runs do. A worker that dies on the first
   corrupted run leaves the queue stuck forever.

6. **No transaction management inside the worker.**

   The repositories and ports passed to the factory follow their
   own "self-contained commit" contract (see
   ``automation_repo.py`` design note 2). The worker does NOT
   wrap the factory call in its own transaction -- doing so would
   change the visibility guarantees the ports were written
   against.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from typing import Callable

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.automation_repo import (
    SqlAutomationRepository,
)
from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.adapters.persistence.repositories.step_run_repo import (
    SqlStepRunRepository,
)
from omweb.automation.adapters.queue.sqlite_queue import (
    SqliteDurableQueue,
)
from omweb.automation.application.workflows.execute import (
    WorkflowExecutor,
    WorkflowLoader,
)
from omweb.automation.application.workflows.step_dispatcher import (
    StepDispatcher,
)
from omweb.automation.domain.automation.entity import Automation
from omweb.automation.domain.execution.run import Run
from omweb.automation.shared.clock import SystemClock, to_iso
from omweb.automation.shared.db.session import DatabaseConfig


logger = logging.getLogger("omweb.automation.run_worker")


# ---------------------------------------------------------------------------
# Dispatcher factory contract
# ---------------------------------------------------------------------------


DispatcherFactory = Callable[[Run, Automation, AsyncSession], StepDispatcher]
"""Builds a per-run ``StepDispatcher``.

Called once per leased run, AFTER the run and its parent automation
have been loaded from the database. Implementations MUST build a
dispatcher that is correctly scoped to this run's automation:

  * ``default_model`` MUST be ``automation.model``.
  * ``automation_id`` MUST be ``automation.id``.
  * ``project_id`` MUST be ``automation.project_id`` (``None`` for
    global-scope automations).
  * The ``PolicyBroker`` MUST evaluate the automation's actual
    policies, not a static placeholder.

The factory receives the same ``AsyncSession`` the worker is using
for this iteration. Implementations MUST use that session for any
repository/port construction and MUST NOT commit or close it -- the
worker owns the session's lifecycle.

Any exception raised by the factory fails the queue item (as
``worker_execution_error``); the worker does NOT fall back to a
no-op dispatcher when the factory is supplied.
"""


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------


class RunWorker:
    """Executes leased runs one at a time."""

    def __init__(
        self,
        db_config: DatabaseConfig,
        worker_id: str,
        workflow_loader: WorkflowLoader,
        *,
        dispatcher: StepDispatcher | None = None,
        dispatcher_factory: DispatcherFactory | None = None,
        lease_duration_seconds: int = 60,
        idle_sleep_seconds: float = 0.5,
    ) -> None:
        if not worker_id:
            raise ValueError("worker_id must be non-empty.")
        if dispatcher is not None and dispatcher_factory is not None:
            raise ValueError(
                "RunWorker accepts EITHER 'dispatcher' (a fixed, "
                "pre-built dispatcher -- use for tests) OR "
                "'dispatcher_factory' (a per-run builder -- use for "
                "production). Providing both is ambiguous."
            )
        self._db_config = db_config
        self._worker_id = worker_id
        self._workflow_loader = workflow_loader
        # Optional: pre-built dispatcher shared across every run.
        # Kept for tests and for the Phase 3 no-op mode (both None).
        # See design notes 2 and 3.
        self._dispatcher = dispatcher
        # Preferred in production: build a fresh dispatcher per run
        # so the model, policies, automation_id, and project_id all
        # match the run's actual automation.
        self._dispatcher_factory = dispatcher_factory
        self._lease_duration_seconds = lease_duration_seconds
        self._idle_sleep_seconds = idle_sleep_seconds
        self._clock = SystemClock()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def run_once(self, *, now_iso: str | None = None) -> bool:
        """Process at most one queue item. Returns True if work was done."""
        if now_iso is None:
            now_iso = to_iso(self._clock.now())

        async with self._db_config.session_factory() as sess:
            queue = SqliteDurableQueue(sess)
            leased = await queue.lease_one(
                self._worker_id,
                now_iso=now_iso,
                lease_duration_seconds=self._lease_duration_seconds,
            )
            if leased is None:
                return False

            run_repo = SqlRunRepository(sess)
            step_repo = SqlStepRunRepository(sess)

            # Execute. Any exception here is caught so we can still
            # report failure to the queue and keep the worker loop
            # alive. This includes dispatcher-factory errors: a
            # missing automation MUST fail the item, not silently
            # fall through to a no-op dispatcher.
            execution_failed = False
            failure_reason: dict | None = None
            try:
                dispatcher = await self._resolve_dispatcher(
                    run_repo=run_repo,
                    sess=sess,
                    run_id=leased.run_id,
                )
                executor = WorkflowExecutor(
                    run_repo=run_repo,
                    step_run_repo=step_repo,
                    workflow_loader=self._workflow_loader,
                    dispatcher=dispatcher,
                )
                await executor.execute(
                    leased.run_id, now_iso=now_iso
                )
            except Exception as exc:
                execution_failed = True
                failure_reason = {
                    "code": "worker_execution_error",
                    "message": str(exc)
                    or "Executor raised unexpectedly.",
                }
                logger.exception(
                    "run_worker.execution_error",
                    extra={
                        "run_id": leased.run_id,
                        "queue_item_id": leased.queue_item_id,
                        "error": str(exc),
                    },
                )

            # Report terminal state to the queue.
            with suppress(Exception):
                if execution_failed:
                    await queue.fail(
                        leased.queue_item_id,
                        worker_id=self._worker_id,
                        error=failure_reason
                        or {
                            "code": "worker_execution_error",
                            "message": "Unknown execution failure.",
                        },
                        now_iso=now_iso,
                    )
                else:
                    await queue.complete(
                        leased.queue_item_id,
                        worker_id=self._worker_id,
                        now_iso=now_iso,
                    )

            return True

    async def run(
        self,
        stop_event: asyncio.Event,
    ) -> None:
        """Loop until ``stop_event`` is set.

        Each iteration is independent: a new session, a fresh
        execution attempt, a new terminal report. A crash in one
        iteration (logged + swallowed inside ``run_once``) does
        not affect the next.
        """
        logger.info(
            "run_worker.started",
            extra={"worker_id": self._worker_id},
        )
        while not stop_event.is_set():
            try:
                did_work = await self.run_once()
            except Exception:
                # run_once is already defensive, but if it
                # somehow raises, we must still not kill the
                # loop.
                logger.exception(
                    "run_worker.loop_error",
                    extra={"worker_id": self._worker_id},
                )
                did_work = False

            if not did_work:
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(
                        stop_event.wait(),
                        timeout=self._idle_sleep_seconds,
                    )
        logger.info(
            "run_worker.stopped",
            extra={"worker_id": self._worker_id},
        )

    # ------------------------------------------------------------------
    # Dispatcher resolution
    # ------------------------------------------------------------------

    async def _resolve_dispatcher(
        self,
        *,
        run_repo: SqlRunRepository,
        sess: AsyncSession,
        run_id: str,
    ) -> StepDispatcher | None:
        """Return the dispatcher for ``run_id``.

        Resolution order:

          1. A pre-built ``dispatcher`` (tests / legacy).
          2. ``dispatcher_factory`` (production) -- loads the run
             and automation, then invokes the factory.
          3. ``None`` -- Phase 3 no-op mode.

        Raises:
            RuntimeError: the run or its parent automation is
                missing from the database. This is a data-integrity
                failure, not a transient one; the caller (run_once)
                converts it into a queue ``fail`` with a
                descriptive reason.
        """
        # 1. Fixed dispatcher (tests / legacy).
        if self._dispatcher is not None:
            return self._dispatcher

        # 3. Phase 3 no-op mode (no dispatcher available).
        if self._dispatcher_factory is None:
            return None

        # 2. Production: build a per-run dispatcher.
        run = await run_repo.get(run_id)
        if run is None:
            raise RuntimeError(
                f"Run {run_id!r} was leased but not found in the "
                f"runs table."
            )

        automation_repo = SqlAutomationRepository(sess)
        automation = await automation_repo.get(run.automation_id)
        if automation is None:
            raise RuntimeError(
                f"Automation {run.automation_id!r} for run "
                f"{run_id!r} was not found (or is soft-deleted)."
            )

        return self._dispatcher_factory(run, automation, sess)


__all__ = ["DispatcherFactory", "RunWorker"]
