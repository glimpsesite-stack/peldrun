# backend/omweb/automation/workers/run_worker.py

"""Run worker -- the process that executes leased runs.

One ``RunWorker`` instance lives inside the automation service's
asyncio loop. It repeatedly:

    1. Leases one queue item (or nothing, in which case it sleeps).
    2. Loads the run via ``RunRepository``.
    3. Builds a ``WorkflowExecutor`` and executes the run.
    4. Reports success or failure back to the queue.

The worker does NOT own a long-lived session. Every iteration opens
a fresh session, uses it, and closes it. This is what makes the
worker resilient: a poisoned session (network error, corrupted
connection, etc.) is garbage-collected on the next iteration
instead of poisoning the worker's entire lifetime.

Design notes
------------

1. **run_once vs. run loop.**

   ``run_once`` processes at most one queue item and returns a
   boolean indicating whether any work was done. Tests use
   ``run_once`` for deterministic behavior. Production uses
   ``run`` -- a loop that calls ``run_once`` with a small sleep
   between empty iterations.

2. **Terminal state is the queue's, not the run's.**

   After ``execute()`` returns, the run is guaranteed to be in a
   terminal state (SUCCEEDED or FAILED at the domain level).
   ``queue.complete()`` is what marks the queue item as "done" --
   "the worker finished handling this item." These are different
   concerns and are kept separate deliberately.

3. **Error handling: never crash the loop.**

   Any exception during execution or completion is logged and
   swallowed. The worker's job is to keep the loop alive no matter
   what individual runs do. A worker that dies on the first
   corrupted run leaves the queue stuck forever.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress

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
from omweb.automation.shared.clock import SystemClock, to_iso
from omweb.automation.shared.db.session import DatabaseConfig


logger = logging.getLogger("omweb.automation.run_worker")


class RunWorker:
    """Executes leased runs one at a time."""

    def __init__(
        self,
        db_config: DatabaseConfig,
        worker_id: str,
        workflow_loader: WorkflowLoader,
        *,
        dispatcher: StepDispatcher | None = None,
        lease_duration_seconds: int = 60,
        idle_sleep_seconds: float = 0.5,
    ) -> None:
        if not worker_id:
            raise ValueError("worker_id must be non-empty.")
        self._db_config = db_config
        self._worker_id = worker_id
        self._workflow_loader = workflow_loader
        # Optional: when present, the executor dispatches steps
        # through it (Phase 4 AI / transform / condition / delay
        # handlers). When None, the executor behaves as in Phase 3
        # (every step is a no-op success). Kept as dependency
        # injection rather than constructed here so that:
        #   * Tests can supply a FakeModelGateway without touching
        #     provider_factory or models_vault.json.
        #   * Production wiring decides when to enable real AI
        #     execution (e.g., once Phase 5+ guards are in place).
        self._dispatcher = dispatcher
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
            executor = WorkflowExecutor(
                run_repo=run_repo,
                step_run_repo=step_repo,
                workflow_loader=self._workflow_loader,
                dispatcher=self._dispatcher,
            )

            # Execute. Any exception here is caught so we can
            # still report failure to the queue and keep the
            # worker loop alive.
            execution_failed = False
            try:
                await executor.execute(leased.run_id, now_iso=now_iso)
            except Exception as exc:
                execution_failed = True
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
                        error={
                            "code": "worker_execution_error",
                            "message": "Executor raised unexpectedly.",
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
