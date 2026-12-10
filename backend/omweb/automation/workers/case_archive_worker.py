# backend/omweb/automation/workers/case_archive_worker.py

"""Worker: archive stale support cases.

Runs on a fixed interval (default hourly), reads the current
settings, and marks eligible cases as ``archived_at`` so they
drop out of the active view. Archived cases are NOT deleted --
the row, its messages, and its provenance stay in the DB;
operators can query them via ``include_archived=True`` or a
future "Archived" tab.

Eligibility (all must hold)
---------------------------
  * ``archived_at IS NULL`` (not already archived)
  * ``status IN ('open', 'waiting_customer')``
    -- ``waiting_human``, ``waiting_approval``, ``resolved``,
    ``closed`` are NEVER auto-archived
  * ``handling_mode = 'bot'``
    -- a human-controlled case is never archived out from under
    the operator; if the human is idle, the SLA will expire and
    flip the mode back to ``bot`` on the next inbound message
  * ``updated_at < now - case_auto_archive_after_hours``
  * NOT in a ``pending`` or ``sending`` outbox delivery
    -- archiving a case with an in-flight send would hide the
    case while the outbox still shows "sending"

Only active when ``case_auto_archive_enabled`` is True. Off by
default so operators opt in once they trust the criteria.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from omweb.automation.application.settings.automation_settings import (
    get_automation_settings_store,
)
from omweb.automation.adapters.persistence.repositories.support_repo import (
    SqlSupportRepository,
)
from omweb.automation.shared.db.session import DatabaseConfig


logger = logging.getLogger(
    "omweb.automation.workers.case_archive_worker"
)


class CaseArchiveWorker:
    """Archives stale cases on an interval.

    The worker is deliberately minimal: it derives everything it
    needs (enabled flag, age threshold) from the settings store on
    every tick. Changing the settings takes effect on the next
    tick without a worker restart.
    """

    def __init__(
        self,
        *,
        db_config: DatabaseConfig,
        worker_id: str,
        interval_seconds: float = 3600.0,
        max_per_pass: int = 500,
    ) -> None:
        """Build the worker.

        Args:
            db_config: Automation DB engine + session factory.
            worker_id: Identifier used in logs. Typically
                ``"case-archive-worker-main"``.
            interval_seconds: Sleep between passes. Default 1
                hour. The worker's work is one indexed SELECT +
                one indexed UPDATE, so even at 1-minute intervals
                the load is trivial; 1 hour is chosen because
                ``case_auto_archive_after_hours`` has day-scale
                granularity.
            max_per_pass: Cap on cases archived per pass. Keeps a
                single tick's transaction bounded. The next tick
                handles the rest.
        """
        if not worker_id:
            raise ValueError("worker_id must be non-empty.")
        if interval_seconds <= 0:
            raise ValueError("interval_seconds must be > 0.")
        if max_per_pass < 1:
            raise ValueError("max_per_pass must be >= 1.")
        self._db_config = db_config
        self._worker_id = worker_id
        self._interval_seconds = float(interval_seconds)
        self._max_per_pass = int(max_per_pass)

    async def run(
        self,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        """Entry point invoked by ``WorkerSupervisor``.

        The supervisor passes an ``asyncio.Event`` that is set on
        shutdown. We check it between ticks so a stop request
        returns promptly instead of waiting for the current
        sleep (up to ``interval_seconds``, default 1 hour).
        """
        logger.info(
            "case_archive_worker.started",
            extra={
                "worker_id": self._worker_id,
                "interval_seconds": self._interval_seconds,
            },
        )
        while True:
            if stop_event is not None and stop_event.is_set():
                logger.info(
                    "case_archive_worker.stopped",
                    extra={"worker_id": self._worker_id},
                )
                return
            try:
                await self._tick()
            except asyncio.CancelledError:
                logger.info(
                    "case_archive_worker.cancelled",
                    extra={"worker_id": self._worker_id},
                )
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "case_archive_worker.tick_failed",
                    extra={
                        "worker_id": self._worker_id,
                        "error": str(exc),
                    },
                )

            if stop_event is not None:
                try:
                    await asyncio.wait_for(
                        stop_event.wait(),
                        timeout=self._interval_seconds,
                    )
                    # stop_event was set during the wait.
                    logger.info(
                        "case_archive_worker.stopped",
                        extra={"worker_id": self._worker_id},
                    )
                    return
                except asyncio.TimeoutError:
                    # Interval elapsed -- run the next tick.
                    continue
            else:
                await asyncio.sleep(self._interval_seconds)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _tick(self) -> int:
        """One archive pass. Returns the count archived."""
        try:
            settings = get_automation_settings_store().load()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "case_archive_worker.settings_unavailable",
                extra={"error": str(exc)},
            )
            return 0

        if not settings.case_auto_archive_enabled:
            return 0

        cutoff = (
            datetime.now(tz=timezone.utc)
            - timedelta(hours=settings.case_auto_archive_after_hours)
        ).isoformat().replace("+00:00", "Z")

        async with self._db_config.session_factory() as sess:
            repo = SqlSupportRepository(sess)
            case_ids = await repo.list_stale_case_ids(
                cutoff_iso=cutoff,
                limit=self._max_per_pass,
            )
            if not case_ids:
                return 0

            now_iso = (
                datetime.now(tz=timezone.utc)
                .isoformat()
                .replace("+00:00", "Z")
            )
            archived = await repo.mark_cases_archived(
                case_ids=case_ids,
                now_iso=now_iso,
            )
            await sess.commit()

        logger.info(
            "case_archive_worker.archived",
            extra={
                "worker_id": self._worker_id,
                "count": archived,
                "cutoff": cutoff,
            },
        )
        return archived


__all__ = ["CaseArchiveWorker"]
