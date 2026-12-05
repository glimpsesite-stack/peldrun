# backend/omweb/automation/workers/scheduler_worker.py

"""Scheduler worker -- the process that turns due schedules into Runs.

One ``SchedulerWorker`` instance lives inside the automation
service's asyncio loop. It repeatedly:

    1. Opens a fresh session.
    2. Claims every schedule currently due (up to ``max_per_pass``).
    3. Hands the claimed schedules to ``dispatch_due_schedules``,
       which creates a Run for each one (subject to misfire policy).
    4. Commits -- the claim, the Runs, and the advanced
       ``next_fire_at`` all land atomically in one transaction.

This worker is intentionally SEPARATE from ``RunWorker``: the
scheduler's job is "make sure due work exists"; the run worker's
job is "execute the work". Conflating them would mean the scheduler
stalls whenever a run executes slowly, which defeats the point of
having a schedule.

Design notes
------------

1. **Session per pass, transaction per pass.**

   ``async with session_factory() as sess`` commits on clean exit
   and rolls back on exception. This makes the pass atomic:

     * A crash after ``claim_due_schedules`` -> the claim is
       rolled back, and the next pass re-claims the same slot
       (idempotency key makes ``create_run`` return the same Run
       or none if the Run was never created).

     * A crash after ``create_run`` -> the Run is rolled back too,
       and the schedule is still ``pending``. No partial state.

     * A crash after ``complete_fire`` -> everything is committed
       together. Clean.

   No claim expiration is needed for a single-worker deployment.
   Multi-worker deployments with a stale-claim risk would add a
   ``claim_timeout_seconds`` guard here -- noted as a Phase 6+
   concern.

2. **Never crash the loop.**

   ``run_once`` catches every exception, logs it, and returns
   ``False``. The scheduler loop must survive transient DB errors,
   malformed cron expressions, or anything else that could raise.
   A dead scheduler loop means schedules stop firing.

3. **``run_once`` returns "was work done" for testability.**

   Mirrors ``RunWorker.run_once``: ``True`` when at least one
   schedule was claimed in this pass, ``False`` otherwise. Tests
   use this to assert progress without timing sleeps.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress

from omweb.automation.adapters.persistence.repositories.automation_repo import (
    SqlAutomationRepository,
)
from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.adapters.queue.sqlite_queue import (
    SqliteDurableQueue,
)
from omweb.automation.adapters.scheduler.sqlite_scheduler import (
    SqliteScheduler,
)
from omweb.automation.application.triggers.intake import (
    IntakeResult,
    dispatch_due_schedules,
)
from omweb.automation.shared.clock import SystemClock, to_iso
from omweb.automation.shared.db.session import DatabaseConfig


logger = logging.getLogger("omweb.automation.scheduler_worker")


class SchedulerWorker:
    """Turns due schedules into Runs, one pass at a time."""

    def __init__(
        self,
        db_config: DatabaseConfig,
        worker_id: str,
        *,
        max_per_pass: int = 10,
        idle_sleep_seconds: float = 1.0,
    ) -> None:
        if not worker_id:
            raise ValueError("worker_id must be non-empty.")
        if max_per_pass <= 0:
            raise ValueError("max_per_pass must be positive.")
        self._db_config = db_config
        self._worker_id = worker_id
        self._max_per_pass = max_per_pass
        self._idle_sleep_seconds = idle_sleep_seconds
        self._clock = SystemClock()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def run_once(
        self, *, now_iso: str | None = None
    ) -> IntakeResult:
        """Claim and dispatch every currently-due schedule.

        Returns the ``IntakeResult`` summary. Callers interested
        only in "was there work" can check ``result.claimed > 0``.
        """
        if now_iso is None:
            now_iso = to_iso(self._clock.now())

        try:
            async with self._db_config.session_factory() as sess:
                scheduler = SqliteScheduler(sess)
                result = await dispatch_due_schedules(
                    scheduler=scheduler,
                    automation_repo=SqlAutomationRepository(sess),
                    run_repo=SqlRunRepository(sess),
                    queue=SqliteDurableQueue(sess),
                    now_iso=now_iso,
                    max_count=self._max_per_pass,
                )
                # Session context manager commits here.
        except Exception as exc:
            # Log and return an empty result -- the loop must not
            # die because of one bad pass.
            logger.exception(
                "scheduler_worker.pass_failed",
                extra={
                    "worker_id": self._worker_id,
                    "error": str(exc),
                },
            )
            return IntakeResult(
                claimed=0,
                fired=0,
                skipped=0,
                run_ids=(),
                errors=((self._worker_id, str(exc)),),
            )

        if result.claimed > 0:
            logger.info(
                "scheduler_worker.pass",
                extra={
                    "worker_id": self._worker_id,
                    "claimed": result.claimed,
                    "fired": result.fired,
                    "skipped": result.skipped,
                    "errors": len(result.errors),
                },
            )
        return result

    async def run(self, stop_event: asyncio.Event) -> None:
        """Loop until ``stop_event`` is set.

        Each iteration is independent: fresh session, fresh pass.
        Sleeps ``idle_sleep_seconds`` between empty passes.
        """
        logger.info(
            "scheduler_worker.started",
            extra={"worker_id": self._worker_id},
        )
        while not stop_event.is_set():
            try:
                result = await self.run_once()
            except Exception:
                logger.exception(
                    "scheduler_worker.loop_error",
                    extra={"worker_id": self._worker_id},
                )
                result = None

            did_work = (
                result is not None and result.claimed > 0
            )
            if not did_work:
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(
                        stop_event.wait(),
                        timeout=self._idle_sleep_seconds,
                    )
        logger.info(
            "scheduler_worker.stopped",
            extra={"worker_id": self._worker_id},
        )


__all__ = ["SchedulerWorker"]
