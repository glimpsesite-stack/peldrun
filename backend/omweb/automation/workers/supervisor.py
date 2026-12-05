# backend/omweb/automation/workers/supervisor.py

"""Process-level orchestrator for all background workers.

The supervisor is deliberately dumb: it does NOT know the
signature of any specific worker. Instead it accepts a mapping
of ``worker_name -> async callable`` where the callable takes an
``asyncio.Event`` (the stop signal) and never returns until the
event is set (or the task is cancelled).

That design exists for three reasons:

1. **Adding a worker is a one-line change at the call site** --
   the supervisor does not grow every time a new background
   task lands.

2. **Test isolation.** A unit test can build a
   ``WorkerSupervisor({})`` and exercise the start/stop lifecycle
   without any real worker code.

3. **``main.py`` owns the wiring.** The lifespan bootstrap in
   ``omweb/main.py`` decides which workers run in which process,
   with what options. The supervisor only guarantees the
   *lifecycle* (start, run forever, stop cleanly on shutdown).

Failure mode
------------
A crashed worker does NOT bring down its siblings. Each worker's
task has its own ``except Exception`` that logs and returns;
the supervisor observes the task completing and marks that
worker as "crashed" for the next health check. Restart logic is
deliberately NOT here -- if a worker crashes deterministically,
restarting it in a tight loop makes debugging harder, not
easier. The operator sees the log line and investigates.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from omweb.automation.shared.logging import get_logger


logger = get_logger(__name__)


WorkerFn = Callable[[asyncio.Event], Awaitable[None]]


@dataclass
class _WorkerState:
    """Bookkeeping for one supervised worker."""

    name: str
    fn: WorkerFn
    task: asyncio.Task | None = None
    finished_cleanly: bool = False
    crashed: bool = False
    last_error: str | None = field(default=None)


class WorkerSupervisor:
    """Starts, stops, and monitors background workers."""

    def __init__(self, workers: dict[str, WorkerFn]) -> None:
        self._states: dict[str, _WorkerState] = {
            name: _WorkerState(name=name, fn=fn)
            for name, fn in workers.items()
        }
        self._stop_event = asyncio.Event()
        self._started = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Spawn every worker as an asyncio task.

        Idempotent: calling ``start`` twice is a no-op (the second
        call logs and returns). This makes the bootstrap robust
        to a double-call from a test or from a hot-reload path.
        """
        if self._started:
            logger.warning(
                "worker_supervisor.already_started"
            )
            return
        self._stop_event.clear()
        for name, state in self._states.items():
            state.task = asyncio.create_task(
                self._run_worker(state),
                name=f"worker:{name}",
            )
        self._started = True
        logger.info(
            "worker_supervisor.started",
            extra={"workers": sorted(self._states.keys())},
        )

    async def stop(self, timeout_seconds: float = 10.0) -> None:
        """Signal every worker to stop and wait for tasks to end.

        Uses the cooperative ``stop_event`` first, then cancels
        any task still running after ``timeout_seconds``. This
        gives workers a chance to finish an in-flight unit of
        work, but guarantees the shutdown completes even if one
        worker is stuck.
        """
        if not self._started:
            return
        self._stop_event.set()

        pending = [
            state.task
            for state in self._states.values()
            if state.task is not None and not state.task.done()
        ]
        if pending:
            _, still_pending = await asyncio.wait(
                pending, timeout=timeout_seconds
            )
            for task in still_pending:
                task.cancel()
            if still_pending:
                await asyncio.gather(
                    *still_pending, return_exceptions=True
                )

        for state in self._states.values():
            state.task = None
        self._started = False
        logger.info("worker_supervisor.stopped")

    # ------------------------------------------------------------------
    # Health
    # ------------------------------------------------------------------

    def is_running(self) -> bool:
        return self._started

    def health(self) -> dict[str, dict[str, object]]:
        """Return per-worker status for the ``/readyz`` endpoint.

        Shape::

            {
                "inbox":  {"running": True,  "crashed": False, ...},
                "run":    {"running": True,  "crashed": False, ...},
                ...
            }
        """
        snapshot: dict[str, dict[str, object]] = {}
        for name, state in self._states.items():
            running = (
                state.task is not None and not state.task.done()
            )
            snapshot[name] = {
                "running": running,
                "finished_cleanly": state.finished_cleanly,
                "crashed": state.crashed,
                "last_error": state.last_error,
            }
        return snapshot

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    async def _run_worker(self, state: _WorkerState) -> None:
        try:
            await state.fn(self._stop_event)
            state.finished_cleanly = True
        except asyncio.CancelledError:
            # Graceful cancel -- the task was cancelled by ``stop``
            # after exceeding the cooperative timeout. Not a crash.
            state.finished_cleanly = True
            raise
        except Exception as exc:
            state.crashed = True
            state.last_error = str(exc)
            logger.exception(
                "worker_supervisor.worker_crashed",
                extra={
                    "worker": state.name,
                    "error": str(exc),
                },
            )


__all__ = ["WorkerFn", "WorkerSupervisor"]
