# backend/omweb/automation/application/runs/resume.py

"""Use case: resume a run after an approval decision.

Called from ``POST /api/automation/v1/approvals/{id}/decision``.
Reads the ``approval_id`` from the run's ``error`` payload
(populated by ``WorkflowExecutor._pause_run`` from
``RunPausedForApproval.as_error_payload``), delegates the decision
to ``ApprovalPort.decide_approval``, then either re-enqueues the
run (approval) or transitions it to FAILED (denial).

Contract points
---------------

1. **``approval_id`` comes from ``run.error``, not from the query.**

   HANDOFF §11.2: "reads ``runs.error`` for ``approval_id``".
   This keeps the endpoint's URL shape natural
   (``/approvals/{id}/decision``) while making the run the
   authoritative source of "which approval is blocking it".

2. **The approval decision and the queue item commit together.**

   ``SqlApprovalRepository.decide_approval`` flushes only;
   ``SqliteDurableQueue.enqueue`` commits. So calling
   ``decide_approval`` immediately before ``enqueue`` makes the
   two atomic: either both succeed (approval decided + queue
   item durable) or both roll back (session close).

3. **The run status transition is a separate commit.**

   ``SqlRunRepository.update_status`` commits internally. If it
   fails after the enqueue succeeded, the queue item is durable
   and the worker will lease the run; the worker's
   ``WorkflowExecutor.execute`` handles the WAITING_APPROVAL ->
   RUNNING transition itself (see the Phase 11.2 branch in
   ``execute.py``). So a partial failure here leaves the run
   recoverable, not stuck.

4. **The denial path has no queue item.**

   Only ``decide_approval`` (flush) and ``update_status``
   (commit) run. The single ``update_status`` commit is atomic
   for the approval decision AND the run transition.

Retry / idempotency
-------------------

A caller that retries ``resume_run_after_approval`` after a
partial failure sees one of two states:

    Run still WAITING_APPROVAL, approval already decided:
        retry proceeds normally if the decision matches the
        operator's intent. A mismatched decision raises
        ``ValidationError`` from ``decide_approval``
        ("not pending").

    Run already terminal:
        retry raises ``ValidationError`` from the initial
        status check. The endpoint layer performs a pre-check
        on the approval's current status BEFORE invoking this
        use case, so operators get a clean 400 instead of a
        500 on retry.
"""

from __future__ import annotations

from omweb.automation.domain.automation.status import RunStatus
from omweb.automation.domain.execution.run import Run
from omweb.automation.ports.approval import ApprovalPort
from omweb.automation.ports.queue import DurableQueue
from omweb.automation.ports.run_repository import RunRepository
from omweb.automation.shared.errors import (
    ConcurrencyError,
    ValidationError,
)


async def resume_run_after_approval(
    *,
    run_repo: RunRepository,
    approval_port: ApprovalPort,
    queue: DurableQueue,
    run_id: str,
    approved: bool,
    decided_by: str,
    reason: str | None,
    now_iso: str,
) -> Run:
    """Decide the approval, then resume or fail the run.

    Args:
        run_repo: Live ``RunRepository`` bound to the caller's
            session. Must share the same session as
            ``approval_port`` and ``queue`` -- the flush ordering
            in steps 1-3 depends on it.
        approval_port: Live ``ApprovalPort`` bound to the same
            session.
        queue: Live ``DurableQueue`` bound to the same session.
        run_id: The run's UUID.
        approved: ``True`` to approve (resume the run),
            ``False`` to deny (fail the run).
        decided_by: Free-form identity of the deciding user
            (``"user@local"``, session id, etc.). Persisted
            as-is on the approval row.
        reason: Optional free-form human reason. Stored on the
            approval row and, on denial, on the run's error.
        now_iso: ISO 8601 UTC timestamp for all writes.

    Returns:
        The updated ``Run`` -- RUNNING when approved, FAILED
        when denied.

    Raises:
        ValidationError: run missing, run not in
            WAITING_APPROVAL, run has no ``approval_id`` in its
            error payload, or the approval is no longer pending.
        ConcurrencyError: run status advanced concurrently
            between the read and the update (rare for a
            single-user local-first product; surfaced rather
            than silently retried).
    """
    if not run_id or not run_id.strip():
        raise ValidationError(
            "resume_run_after_approval requires a non-empty run_id.",
            extra={"run_id": run_id},
        )

    run = await run_repo.get(run_id.strip())
    if run is None:
        raise ValidationError(
            f"Run {run_id} not found.",
            extra={"run_id": run_id},
        )

    if run.status is not RunStatus.WAITING_APPROVAL:
        raise ValidationError(
            f"Run {run_id} is not waiting for approval "
            f"(current status: {run.status.value}).",
            extra={
                "run_id": run_id,
                "current_status": run.status.value,
            },
        )

    error_payload = run.error or {}
    approval_id = error_payload.get("approval_id")
    if not approval_id or not isinstance(approval_id, str):
        raise ValidationError(
            f"Run {run_id} has no approval_id in its error "
            f"payload; cannot resume.",
            extra={"run_id": run_id},
        )

    # ------------------------------------------------------------------
    # Step 1: decide the approval (flush only).
    # ------------------------------------------------------------------
    await approval_port.decide_approval(
        approval_id,
        approved=approved,
        decided_by=decided_by,
        reason=reason,
        now_iso=now_iso,
    )

    if approved:
        # --------------------------------------------------------------
        # Step 2: enqueue first. This commits the approval decision
        # AND the queue item in one transaction -- the two must
        # succeed or fail together. If a prior partial resume
        # already created the item, the duplicate error is swallowed
        # because the existing item will still be leased.
        # --------------------------------------------------------------
        try:
            await queue.enqueue(run_id.strip(), now_iso=now_iso)
        except ConcurrencyError:
            # Queue item already exists from a previous partial
            # resume. The existing item is still eligible (or was
            # requeued by lease recovery); do not fail here.
            pass

        # --------------------------------------------------------------
        # Step 3: transition the run to RUNNING. Separate commit.
        # If this fails, the worker's WAITING_APPROVAL -> RUNNING
        # branch in execute.py completes the transition when it
        # leases the durable queue item.
        #
        # ``error={}`` clears the ``waiting_approval`` pause marker.
        # ``with_status`` treats ``None`` as "keep current"; an
        # empty dict is the signal for "no active error".
        # --------------------------------------------------------------
        running = run.with_status(
            RunStatus.RUNNING,
            now_iso=now_iso,
            error={},
        )
        await run_repo.update_status(
            running,
            expected_status=RunStatus.WAITING_APPROVAL,
        )
        return running

    # ------------------------------------------------------------------
    # Denial path: no queue item. ``update_status`` commits both the
    # approval decision and the run's FAILED transition in one
    # transaction (same session, single commit).
    # ------------------------------------------------------------------
    failed = run.with_status(
        RunStatus.FAILED,
        now_iso=now_iso,
        error={
            "code": "approval_denied",
            "approval_id": approval_id,
            "reason": reason or "denied",
        },
    )
    await run_repo.update_status(
        failed,
        expected_status=RunStatus.WAITING_APPROVAL,
    )
    return failed


__all__ = ["resume_run_after_approval"]
