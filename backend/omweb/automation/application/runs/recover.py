# backend/omweb/automation/application/runs/recover.py

"""Recovery use case: re-enqueue orphaned PENDING runs.

Background
----------
``application/runs/create.py`` is deliberately NOT transactional
across the two writes it performs:

    1. INSERT INTO runs
    2. INSERT INTO run_queue

If the process dies between (1) and (2), the run exists in the
DB but nothing will ever execute it. ``create.py`` documents this
as an accepted trade-off ("At-least-once Event Intake,
Deduplication, Idempotency Keys", plan v2.0 §35).

This use case is the other half of that trade-off. It runs
periodically (driven by ``RecoveryWorker``) and finds PENDING
runs old enough that they cannot still be in-flight. Every
candidate is re-enqueued. ``queue.enqueue`` is idempotent on
``run_id`` -- if the run is somehow already in the queue, the
enqueue call is a no-op.

Why raw SQL instead of ``RunRepository``?
-----------------------------------------
``RunRepository`` deliberately does not expose ``list_by_status``
(see ``ports/run_repository.py``). The port is a domain port,
not a maintenance API, and adding a method nobody in the domain
calls would bloat the contract. Recovery is a worker-level
concern; it queries the ORM model directly, which keeps the port
minimal and the recovery semantics explicit at the query site.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.models.execution import (
    RunModel,
)
from omweb.automation.adapters.queue.sqlite_queue import (
    SqliteDurableQueue,
)
from omweb.automation.shared.errors import ConcurrencyError
from omweb.automation.shared.logging import get_logger


logger = get_logger(__name__)


#: Default stale threshold -- a PENDING run older than this is
#: considered orphaned. Five minutes is generous relative to the
#: time between INSERT and queue.enqueue in create_run (which is
#: on the order of milliseconds), so a run this old is definitely
#: not still being processed by the caller.
DEFAULT_STALE_AFTER_SECONDS: int = 300

#: Hard cap per pass -- keeps one recovery pass bounded even on a
#: corrupted DB where every run is stuck.
DEFAULT_BATCH_LIMIT: int = 100


async def recover_orphaned_runs(
    *,
    session: AsyncSession,
    now_iso: str,
    stale_after_seconds: int = DEFAULT_STALE_AFTER_SECONDS,
    limit: int = DEFAULT_BATCH_LIMIT,
) -> list[str]:
    """Find orphaned PENDING runs and re-enqueue them.

    Args:
        session: Open ``AsyncSession``. The caller commits.
        now_iso: Current timestamp (used to derive the cutoff and
            passed verbatim to ``queue.enqueue``).
        stale_after_seconds: A run is a candidate only if its
            ``created_at`` is older than ``now - stale_after``.
        limit: Maximum number of runs to recover in one pass.

    Returns:
        The list of run IDs that were re-enqueued. Empty when
        nothing needed recovery -- the common case in production.
    """
    if limit < 1:
        raise ValueError("limit must be >= 1.")
    if stale_after_seconds < 0:
        raise ValueError(
            "stale_after_seconds must be >= 0."
        )

    now_dt = datetime.fromisoformat(
        now_iso.replace("Z", "+00:00")
    )
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    cutoff_dt = now_dt - timedelta(seconds=stale_after_seconds)
    cutoff_iso = cutoff_dt.astimezone(timezone.utc).isoformat()

    stmt = (
        select(RunModel.id)
        .where(
            RunModel.status == "pending",
            RunModel.created_at < cutoff_iso,
        )
        .order_by(RunModel.created_at.asc())
        .limit(limit)
    )
    result = await session.execute(stmt)
    candidate_ids = [row[0] for row in result.all()]

    if not candidate_ids:
        return []

    queue = SqliteDurableQueue(session)
    recovered: list[str] = []
    for run_id in candidate_ids:
        try:
            await queue.enqueue(
                run_id,
                now_iso=now_iso,
                priority=0,
                max_attempts=3,
            )
            recovered.append(run_id)
        except ConcurrencyError:
            # Already in the queue. This is the common case when a
            # run was created successfully but our stale threshold
            # is conservative. Not an error -- move on.
            continue
        except Exception as exc:
            logger.warning(
                "runs.recover.enqueue_failed",
                extra={
                    "run_id": run_id,
                    "error": str(exc),
                },
            )
            continue

    if recovered:
        logger.info(
            "runs.recover.recovered",
            extra={
                "count": len(recovered),
                "run_ids": recovered,
                "cutoff_iso": cutoff_iso,
            },
        )
    return recovered


__all__ = [
    "DEFAULT_BATCH_LIMIT",
    "DEFAULT_STALE_AFTER_SECONDS",
    "recover_orphaned_runs",
]
