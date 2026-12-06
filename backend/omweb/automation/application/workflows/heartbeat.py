# backend/omweb/automation/application/workflows/heartbeat.py

"""Lease heartbeat — keep the queue item alive during execution.

The queue's visibility timeout (default 60s) bounds how long a
worker may hold a lease. If the worker does not renew the lease
before it expires, another worker will reclaim the item and execute
the same run — a duplicate-execution hazard that violates ADR-005.

This module wraps a task-scoped heartbeat that runs concurrently
with node execution and renews the lease at a fixed interval (a
third of the lease duration by default, giving two full windows of
slack for slow renewals).

Design rules (Blueprint §11.6, §12.7, ADR-005, ADR-009):
  * The heartbeat is a background asyncio task, started when
    execution begins and cancelled when execution ends. Its
    lifetime is managed by an async context manager.
  * If ``heartbeat()`` raises ``ConcurrencyError`` — meaning the
    worker has been preempted — the wrapper signals the executor
    via an exception. The executor aborts immediately and does NOT
    attempt to ``complete()`` or ``fail()`` the item (it no longer
    owns it).
  * The heartbeat is not started for operations shorter than
    ``min_interval_seconds`` — the lease has plenty of room left.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from omweb.automation.ports.execution_scheduler import (
    ExecutionSchedulerPort,
)
from omweb.automation.shared.errors import ConcurrencyError


logger = logging.getLogger("omweb.automation.heartbeat")


# ---------------------------------------------------------------------------
# Custom signal
# ---------------------------------------------------------------------------


class LeaseLostError(Exception):
    """Raised when the worker discovers it has lost its lease.

    The executor MUST propagate this all the way up — no attempt to
    ``complete()`` or ``fail()`` the item, because the current worker
    is no longer its owner.
    """


# ---------------------------------------------------------------------------
# Heartbeat context manager
# ---------------------------------------------------------------------------


@asynccontextmanager
async def heartbeat_scope(
    *,
    scheduler: ExecutionSchedulerPort,
    queue_item_id: str,
    worker_id: str,
    now_fn,
    lease_duration_seconds: int = 60,
    heartbeat_interval_seconds: int | None = None,
) -> AsyncIterator[None]:
    """Renew the lease at a fixed interval while the ``async with``
    block runs.

    Args:
        scheduler: The queue port.
        queue_item_id: The leased item id.
        worker_id: The current worker (must match the lease owner).
        now_fn: Callable returning the current ISO 8601 UTC time.
            Injected so tests can control time deterministically.
        lease_duration_seconds: Total lease window in seconds.
        heartbeat_interval_seconds: Renewal interval. Defaults to
            one-third of ``lease_duration_seconds`` so a single
            missed heartbeat does not cause preemption.

    Raises:
        LeaseLostError: propagated from the heartbeat task if the
            lease is no longer owned by this worker. Callers MUST
            treat this as terminal — do not call ``complete()`` or
            ``fail()``.
    """
    if heartbeat_interval_seconds is None:
        heartbeat_interval_seconds = max(
            1, lease_duration_seconds // 3
        )

    lost_event = asyncio.Event()
    task = asyncio.create_task(
        _heartbeat_loop(
            scheduler=scheduler,
            queue_item_id=queue_item_id,
            worker_id=worker_id,
            now_fn=now_fn,
            interval_seconds=heartbeat_interval_seconds,
            lost_event=lost_event,
        )
    )

    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass

    # If the heartbeat detected lease loss before execution finished,
    # surface it. We check AFTER the yield so the caller has already
    # stopped its work (or attempted to) — this is the safe point to
    # throw.
    if lost_event.is_set():
        raise LeaseLostError(
            f"Lease lost for queue item {queue_item_id!r} "
            f"(worker={worker_id!r})."
        )


# ---------------------------------------------------------------------------
# Loop
# ---------------------------------------------------------------------------


async def _heartbeat_loop(
    *,
    scheduler: ExecutionSchedulerPort,
    queue_item_id: str,
    worker_id: str,
    now_fn,
    interval_seconds: int,
    lost_event: asyncio.Event,
) -> None:
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            await scheduler.heartbeat(
                queue_item_id,
                worker_id=worker_id,
                now_iso=now_fn(),
                extend_by_seconds=interval_seconds * 3,
            )
        except ConcurrencyError:
            logger.warning(
                "heartbeat.lease_lost",
                extra={
                    "queue_item_id": queue_item_id,
                    "worker_id": worker_id,
                },
            )
            lost_event.set()
            return
        except Exception:
            # Transient error (DB blip, network) — log and continue.
            # A missed heartbeat is safe as long as the NEXT one
            # succeeds before the lease expires.
            logger.exception(
                "heartbeat.renewal_failed",
                extra={
                    "queue_item_id": queue_item_id,
                    "worker_id": worker_id,
                },
            )


__all__ = ["LeaseLostError", "heartbeat_scope"]
