# backend/omweb/automation/application/tasks/create_task.py

"""Use case: create a task in a project's Tasks system.

Thin orchestration layer over ``ProjectTaskPort.create_task``.
Validation + idempotency contract, nothing else. The Policy
Broker does not gate task creation -- per plan v2.0 §32, task
creation is not in the "requires approval" category (only
status transitions to ``done`` on sensitive workflows might be,
and that is a Phase 13 concern). Callers that need policy
enforcement wrap this use case themselves.
"""

from __future__ import annotations

from omweb.automation.ports.project_tasks import (
    CreateTaskRequest,
    ProjectTask,
    ProjectTaskPort,
    TASK_PRIORITIES,
)
from omweb.automation.shared.errors import ValidationError


async def create_task(
    *,
    task_port: ProjectTaskPort,
    project_id: str,
    request: CreateTaskRequest,
    actor: str,
    idempotency_key: str,
) -> ProjectTask:
    """Create a task, honoring idempotency by key.

    Args:
        task_port: A ``ProjectTaskPort`` implementation bound to
            the environment's Tasks manager. In production this is
            ``TasksAdapter(TaskManager(...))``; in tests it is an
            in-memory fake.
        project_id: The project the task belongs to.
        request: The fields to create the task with. ``title`` is
            required; other fields default via the port.
        actor: Who is creating the task. Automation callers
            should use ``f"automation:{automation_id}"`` so the
            Tasks audit log distinguishes automation-driven
            creations from human ones.
        idempotency_key: A stable string the adapter derives the
            ``task_id`` from. Two calls with the same key must
            resolve to the same task. Callers typically compose:
            ``f"{automation_id}:{case_id}:{reason}"`` for
            case-linked tasks, or ``f"{automation_id}:{run_id}"``
            for run-scoped one-shots.

    Returns:
        The created (or pre-existing) task.

    Raises:
        ValidationError: ``project_id``, ``actor``,
            ``idempotency_key``, or ``request.title`` is empty;
            or ``request.priority`` is not in ``TASK_PRIORITIES``.
    """
    if not project_id or not project_id.strip():
        raise ValidationError(
            "project_id must be non-empty.",
            extra={"project_id": project_id},
        )
    if not actor or not actor.strip():
        raise ValidationError(
            "actor must be non-empty.",
            extra={"actor": actor},
        )
    if not idempotency_key or not idempotency_key.strip():
        raise ValidationError(
            "idempotency_key must be non-empty.",
            extra={"idempotency_key": idempotency_key},
        )
    if not request.title or not request.title.strip():
        raise ValidationError(
            "request.title must be non-empty.",
        )
    if request.priority not in TASK_PRIORITIES:
        raise ValidationError(
            f"Invalid priority {request.priority!r}.",
            extra={
                "priority": request.priority,
                "valid": sorted(TASK_PRIORITIES),
            },
        )

    return await task_port.create_task(
        project_id=project_id.strip(),
        request=request,
        actor=actor.strip(),
        idempotency_key=idempotency_key.strip(),
    )


__all__ = ["create_task"]
