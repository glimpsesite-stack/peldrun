# backend/omweb/automation/application/runs/cancel.py

"""Use case: cancel a run.

Cancellation is a domain operation, not a kill signal. Two rules:

1. **Terminal runs cannot be cancelled.** A run that already
   succeeded, failed, or was cancelled has no legal transition to
   ``CANCELLED`` -- the state machine rejects it, and this use
   case surfaces that as ``ValidationError`` so the API can return
   400 with the current status in the payload.

2. **Cancellation is cooperative.** This use case sets the run's
   status to ``CANCELLED`` and records the reason in ``error`` so
   the audit trail shows who cancelled and why. It does NOT
   interrupt a step that is currently executing -- the workflow
   executor observes the CANCELLED status between steps (that is
   where cancellation is actually picked up). An in-flight model
   call finishes; an in-flight outbox enqueue finishes. This
   matches the plan's rule that cancellation must never leave a
   half-delivered side effect.

Concurrency
-----------
``repo.update_status`` enforces status-based optimistic
concurrency: if a worker transitions the run to SUCCEEDED between
the load and the update, the update affects zero rows and raises
``ConcurrencyError``. The API surfaces that as 409. The operator
refreshes and sees the real state -- no stale UI pretending a
completed run was cancelled.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.domain.automation.status import RunStatus
from omweb.automation.domain.execution.run import Run
from omweb.automation.domain.execution.state import (
    ALLOWED_RUN_TRANSITIONS,
    is_run_terminal,
)
from omweb.automation.shared.errors import (
    NotFoundError,
    ValidationError,
)
from omweb.automation.shared.logging import get_logger


logger = get_logger(__name__)


async def cancel_run(
    *,
    session: AsyncSession,
    run_id: str,
    reason: str,
    actor: str,
    now_iso: str,
) -> Run:
    """Transition a run to ``CANCELLED``.

    Args:
        session: Open ``AsyncSession``. Repository commits.
        run_id: Run to cancel.
        reason: Human-readable explanation. Stored in the run's
            ``error_json`` so the audit trail explains the cancel
            even months later.
        actor: Who requested the cancel. Stored alongside the
            reason for the same audit reason.
        now_iso: ISO 8601 UTC timestamp.

    Returns:
        The cancelled run with ``status=CANCELLED``.

    Raises:
        NotFoundError: run_id does not exist.
        ValidationError: run is already terminal, or the state
            machine does not permit ``current -> CANCELLED``.
        ConcurrencyError: another writer advanced the run between
            load and update.
    """
    if not run_id or not run_id.strip():
        raise ValidationError("run_id must be non-empty.")
    if not reason or not reason.strip():
        raise ValidationError("reason must be non-empty.")

    repo = SqlRunRepository(session)
    current = await repo.get(run_id)
    if current is None:
        raise NotFoundError(
            f"Run {run_id!r} not found.",
            extra={"run_id": run_id},
        )

    if is_run_terminal(current.status):
        raise ValidationError(
            f"Run {run_id!r} is already terminal "
            f"({current.status.value}); it cannot be cancelled.",
            extra={
                "run_id": run_id,
                "status": current.status.value,
            },
        )

    if RunStatus.CANCELLED not in ALLOWED_RUN_TRANSITIONS.get(
        current.status, frozenset()
    ):
        # Belt and braces: ``is_run_terminal`` catches the known
        # terminal states, but a future addition of a new
        # non-terminal state that cannot transition to CANCELLED
        # would slip through without this explicit check.
        raise ValidationError(
            f"Cannot cancel run {run_id!r} from status "
            f"{current.status.value!r}.",
            extra={
                "run_id": run_id,
                "status": current.status.value,
            },
        )

    error_payload: dict[str, Any] = {
        "code": "cancelled",
        "reason": reason.strip(),
        "actor": actor.strip() if actor else "operator",
    }

    cancelled = current.with_status(
        RunStatus.CANCELLED,
        now_iso=now_iso,
        error=error_payload,
    )
    await repo.update_status(
        cancelled, expected_status=current.status
    )

    logger.info(
        "run.cancelled",
        extra={
            "run_id": run_id,
            "from_status": current.status.value,
            "actor": actor or "operator",
            "reason": reason.strip(),
        },
    )
    return cancelled


__all__ = ["cancel_run"]
