# backend/omweb/automation/workers/inbox_worker.py

"""Background worker that turns ``inbox_events`` into Runs.

Loop shape mirrors ``RunWorker``:

    run_once  ->  claim one event
              ->  dispatch (creates zero or more runs)
              ->  loop
    run       ->  run_once until stop_event set

Per-pass session pattern (like ``RunWorker``):
  * open a fresh session at the top of each pass
  * claim, dispatch, complete/fail within that session
  * commit once at the end (or rollback on exception)

Design notes:

1. **Recovery runs before claim.**

   Every ``run_once`` first calls ``recover_expired_leases``
   (cheap indexed UPDATE). This requeues events abandoned by a
   crashed worker. Without it, a crash mid-dispatch leaves the
   event stuck in ``processing`` forever.

2. **No long-lived session.**

   Same reasoning as ``RunWorker``: a poisoned session (network
   error, corrupt connection) is discarded on the next iteration.

3. **Dispatch decides complete / fail.**

   ``dispatch_inbound_event`` handles the terminal state
   transition. The worker does not -- this matches
   ``dispatch_due_schedules``'s pattern and keeps the state
   machine inside the use case.

4. **Idle sleep is short.**

   Events arrive at human pace (messages, emails). A 1-second
   idle poll is plenty responsive and does not waste CPU.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress

from omweb.automation.adapters.persistence.repositories.automation_repo import (
    SqlAutomationRepository,
)
from omweb.automation.adapters.persistence.repositories.event_repo import (
    SqlEventRepository,
)
from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.adapters.queue.sqlite_queue import (
    SqliteDurableQueue,
)
from omweb.automation.application.triggers.event_intake import (
    dispatch_inbound_event,
)
from omweb.automation.shared.clock import SystemClock, to_iso
from omweb.automation.shared.db.session import DatabaseConfig


logger = logging.getLogger(
    "omweb.automation.inbox_worker"
)


class InboxWorker:
    """Claims ``inbox_events`` and dispatches them to Runs."""

    def __init__(
        self,
        db_config: DatabaseConfig,
        worker_id: str,
        *,
        lease_duration_seconds: int = 60,
        idle_sleep_seconds: float = 1.0,
        retry_after_seconds: int = 30,
        batch_size: int = 5,
    ) -> None:
        if not worker_id:
            raise ValueError("worker_id must be non-empty.")
        if batch_size < 1:
            raise ValueError("batch_size must be >= 1.")
        self._db_config = db_config
        self._worker_id = worker_id
        self._lease_duration_seconds = lease_duration_seconds
        self._idle_sleep_seconds = idle_sleep_seconds
        self._retry_after_seconds = retry_after_seconds
        self._batch_size = batch_size
        self._clock = SystemClock()

    async def run_once(
        self, *, now_iso: str | None = None
    ) -> int:
        """Process up to ``batch_size`` inbox events.

        Returns the number of events processed (0 = inbox empty).
        The return type changed from ``bool`` to ``int`` in the
        Phase 1 scalability pass: the supervisor's ``if not
        did_work:`` check treats both ``False`` and ``0``
        identically, so callers that only care about "was work
        done" see no behavior change.

        Each event is claimed, dispatched, and committed
        individually inside the same session. Committing per
        event means a failure on event N does NOT roll back
        successful dispatches of events 1..N-1.
        """
        if now_iso is None:
            now_iso = to_iso(self._clock.now())

        processed = 0
        async with self._db_config.session_factory() as sess:
            event_port = SqlEventRepository(sess)
            automation_repo = SqlAutomationRepository(sess)
            run_repo = SqlRunRepository(sess)
            queue = SqliteDurableQueue(sess)

            # Recover abandoned leases (cheap; indexed).
            await event_port.recover_expired_leases(
                now_iso=now_iso
            )
            await sess.commit()

            for _ in range(self._batch_size):
                event = await event_port.claim_next(
                    worker_id=self._worker_id,
                    now_iso=now_iso,
                    lease_duration_seconds=(
                        self._lease_duration_seconds
                    ),
                )
                if event is None:
                    break

                try:
                    await dispatch_inbound_event(
                        event=event,
                        worker_id=self._worker_id,
                        event_port=event_port,
                        automation_repo=automation_repo,
                        run_repo=run_repo,
                        queue=queue,
                        now_iso=now_iso,
                        retry_after_seconds=(
                            self._retry_after_seconds
                        ),
                        session=sess,
                    )
                except Exception:
                    # Already logged and marked failed by the
                    # use case. Commit the fail state so the
                    # next pass respects the retry backoff.
                    pass

                await sess.commit()
                processed += 1

            if processed > 1:
                logger.info(
                    "inbox_worker.batch_completed",
                    extra={
                        "worker_id": self._worker_id,
                        "processed": processed,
                    },
                )

        return processed

    async def run(self, stop_event: asyncio.Event) -> None:
        """Loop until ``stop_event`` is set."""
        logger.info(
            "inbox_worker.started",
            extra={"worker_id": self._worker_id},
        )
        while not stop_event.is_set():
            try:
                did_work = await self.run_once()
            except Exception:
                logger.exception(
                    "inbox_worker.loop_error",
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
            "inbox_worker.stopped",
            extra={"worker_id": self._worker_id},
        )


__all__ = ["InboxWorker"]
