# backend/omweb/automation/application/tasks/update_status.py

"""Use case: transition a task's status.

Mirrors ``create_task``'s discipline: validate, delegate,
return the updated DTO. The status transition rules themselves
live in ``TaskManager`` (its "agent cannot jump to done" guard)
-- this use case does not duplicate them.
"""

from __future__ import annotations

from omweb.automation.ports.project_tasks import (
    ProjectTask,
    ProjectTaskPort,
    TASK_STATUSES,
)
from omweb.automation.shared.errors import ValidationError


async def update_task_status(
    *,
    task_port: ProjectTaskPort,
    project_id: str,
    task_id: str,
    status: str,
    actor: str,
    reason: str | None = None,
) -> ProjectTask:
    """Transition ``task_id``'s status and return the updated task.

    Args:
        task_port: A ``ProjectTaskPort`` implementation.
        project_id: The project the task belongs to. Passed through
            so a future adapter can enforce project isolation.
        task_id: The task's UUID.
        status: One of ``TASK_STATUSES`` (``todo``,
            ``in_progress``, ``review``, ``done``, ``blocked``).
        actor: Who performed the transition. Use
            ``f"automation:{automation_id}"`` for automation. The
            manager records this in its audit log and uses it to
            enforce the "agent cannot jump to done" rule --
            ``"automation:*"`` actors are not treated as
            ``"agent"``.
        reason: Optional human-readable reason, recorded in the
            audit log. ``None`` uses the manager's default
            ("Status updated").

    Returns:
        The updated task.

    Raises:
        ValidationError: ``project_id``, ``task_id``, ``actor``,
            or ``status`` is empty; or ``status`` is not in
            ``TASK_STATUSES``.
        NotFoundError: the task does not exist or belongs to a
            different project (propagated from the adapter).
    """
    if not project_id or not project_id.strip():
        raise ValidationError(
            "project_id must be non-empty.",
            extra={"project_id": project_id},
        )
    if not task_id or not task_id.strip():
        raise ValidationError(
            "task_id must be non-empty.",
            extra={"task_id": task_id},
        )
    if not actor or not actor.strip():
        raise ValidationError(
            "actor must be non-empty.",
            extra={"actor": actor},
        )
    if not status or not status.strip():
        raise ValidationError(
            "status must be non-empty.",
        )
    if status not in TASK_STATUSES:
        raise ValidationError(
            f"Invalid status {status!r}.",
            extra={
                "status": status,
                "valid": sorted(TASK_STATUSES),
            },
        )

    return await task_port.update_status(
        project_id=project_id.strip(),
        task_id=task_id.strip(),
        status=status,
        actor=actor.strip(),
        reason=reason,
    )


__all__ = ["update_task_status"]
