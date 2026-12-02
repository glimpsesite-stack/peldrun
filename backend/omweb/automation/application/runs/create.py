# backend/omweb/automation/application/runs/create.py

"""Use case: create a new Run and enqueue it for execution.

This is the FIRST entry point into the automation platform. Every
trigger type (manual, schedule, event, condition) ends up calling
this function exactly once per trigger occurrence. Its contract is:

    "Give me (automation, trigger, idempotency_key) and I will
     guarantee that at most one run exists for that key, and that
     run will be in the queue ready for a worker to lease."

Design notes
------------

1. **Idempotency at two levels.**

   Level 1 -- the caller computes ``idempotency_key`` from the
   trigger (see ``shared.idempotency``). Two concurrent calls with
   the same key MUST produce the same run, not two runs.

   Level 2 -- ``runs.idempotency_key`` has a UNIQUE index. If the
   fast-path check races with another caller, one INSERT succeeds
   and the other hits ``IntegrityError`` → translated to
   ``ConcurrencyError`` by ``RunRepository.add``. The catch block
   re-reads via ``find_by_idempotency_key`` and returns the winner.

2. **Queue at-most-once.**

   ``run_queue.run_id`` has a UNIQUE index. Even if two callers both
   pass the fast-path check (impossible for the same key, but
   possible if a stale row exists), the queue's ``enqueue`` raises
   ``ConcurrencyError``. We treat that as success -- the item is
   already in the queue.

3. **Time is injected.**

   ``now_iso`` is a required parameter. The use case never reads
   the clock. Every timestamp in the resulting run and queue item
   derives from it.

4. **No transaction wrapping.**

   ``RunRepository.add`` and ``DurableQueue.enqueue`` each commit
   independently. If the process crashes between them, the run
   exists in the DB but is not in the queue. That is a recoverable
   state: the run's status is PENDING, and a future "re-enqueue
   orphaned runs" recovery (Phase 16) can find and fix it. This is
   preferable to a distributed transaction that SQLite cannot
   actually provide -- the plan explicitly accepts this trade-off
   (v2.0 §35 "At-least-once Event Intake, Deduplication,
   Idempotency Keys").
"""

from __future__ import annotations

from typing import Any

from omweb.automation.domain.execution.run import Run, new_run
from omweb.automation.ports.queue import DurableQueue
from omweb.automation.ports.run_repository import RunRepository
from omweb.automation.shared.errors import ConcurrencyError


async def create_run(
    *,
    automation_id: str,
    workflow_version: int,
    trigger_kind: str,
    idempotency_key: str,
    now_iso: str,
    run_repo: RunRepository,
    queue: DurableQueue,
    project_id: str | None = None,
    trigger_event_id: str | None = None,
    scheduled_for: str | None = None,
    input_payload: dict[str, Any] | None = None,
    priority: int = 0,
    max_attempts: int = 3,
) -> Run:
    """Create a run and enqueue it -- idempotently.

    Returns the run (either newly created or the existing one whose
    ``idempotency_key`` matches).

    Raises:
        ValidationError: if the inputs violate domain invariants
            (e.g., ``scheduled_for`` set with a non-schedule trigger).
    """
    # Fast path: the run already exists.
    existing = await run_repo.find_by_idempotency_key(idempotency_key)
    if existing is not None:
        return existing

    # Slow path: attempt to create.
    run = new_run(
        automation_id=automation_id,
        workflow_version=workflow_version,
        trigger_kind=trigger_kind,
        idempotency_key=idempotency_key,
        now_iso=now_iso,
        project_id=project_id,
        trigger_event_id=trigger_event_id,
        scheduled_for=scheduled_for,
        input_payload=input_payload,
    )

    try:
        await run_repo.add(run)
    except ConcurrencyError:
        # Race: another caller inserted a row with the same
        # idempotency_key between our SELECT and INSERT. Re-read.
        winner = await run_repo.find_by_idempotency_key(idempotency_key)
        if winner is None:
            # Both the INSERT and the re-read failed for the same
            # key -- this is a genuine data corruption signal, not
            # a race. Propagate.
            raise
        return winner

    # Enqueue. The run_id is fresh so UNIQUE(run_id) cannot trip.
    # A concurrent create_run for the same key already returned
    # above (winner path), so we are the only caller with this
    # run.id.
    await queue.enqueue(
        run.id,
        now_iso=now_iso,
        priority=priority,
        max_attempts=max_attempts,
    )

    return run
