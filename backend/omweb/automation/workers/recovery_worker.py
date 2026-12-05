# backend/omweb/automation/workers/recovery_worker.py

"""Periodic recovery worker.

Runs ``recover_orphaned_runs`` on a fixed interval, log-and-
swallow per iteration. The interval is deliberately coarse
(default 5 minutes): recovery is a safety net for the
``create_run``-without-``enqueue`` failure mode, not a hot path.
Every pass costs one indexed SELECT and (usually) zero writes.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress

from omweb.automation.application.runs.recover import (
    recover_orphaned_runs,
)
from omweb.automation.shared.clock import SystemClock, to_iso
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.logging import get_logger


logger = get_logger(__name__)


#: How long between recovery passes.
DEFAULT_INTERVAL_SECONDS: float = 300.0


class RecoveryWorker:
    """Runs ``recover_orphaned_runs`` on a fixed interval."""

    def __init__(
        self,
        db_config: DatabaseConfig,
        worker_id: str,
        *,
        interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
        stale_after_seconds: int = 300,
    ) -> None:
        if not worker_id or not worker_id.strip():
            raise ValueError("worker_id must be non-empty.")
        if interval_seconds <= 0:
            raise ValueError(
                "interval_seconds must be > 0."
            )
        if stale_after_seconds < 0:
            raise ValueError(
                "stale_after_seconds must be >= 0."
            )
        self._db_config = db_config
        self._worker_id = worker_id
        self._interval_seconds = interval_seconds
        self._stale_after_seconds = stale_after_seconds
        self._clock = SystemClock()

    async def run_once(
        self, *, now_iso: str | None = None
    ) -> list[str]:
        """Perform one recovery pass; return recovered run IDs."""
        if now_iso is None:
            now_iso = to_iso(self._clock.now())
        async with self._db_config.session_factory() as sess:
            try:
                recovered = await recover_orphaned_runs(
                    session=sess,
                    now_iso=now_iso,
                    stale_after_seconds=self._stale_after_seconds,
                )
                await sess.commit()
                return recovered
            except Exception:
                await sess.rollback()
                raise

    async def run(self, stop_event: asyncio.Event) -> None:
        """Loop until ``stop_event`` is set."""
        logger.info(
            "recovery_worker.started",
            extra={
                "worker_id": self._worker_id,
                "interval_seconds": self._interval_seconds,
            },
        )
        while not stop_event.is_set():
            try:
                await self.run_once()
            except Exception:
                logger.exception(
                    "recovery_worker.pass_error",
                    extra={"worker_id": self._worker_id},
                )
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=self._interval_seconds,
                )
        logger.info(
            "recovery_worker.stopped",
            extra={"worker_id": self._worker_id},
        )


__all__ = [
    "DEFAULT_INTERVAL_SECONDS",
    "RecoveryWorker",
]
