# backend/omweb/automation/ports/project_tasks.py

"""Port: Project Tasks write operations.

Extends the read-only Tasks surface declared in
``ports/project_context.py`` with the write methods automation
needs (creation + status transitions). The read DTO
(``ProjectTask``) and status constants live in
``project_context.py`` -- this module IMPORTS them rather than
redeclaring, so there is exactly one ``ProjectTask`` type in the
codebase.

Why a separate file instead of extending ``project_context.py``:

  * ``project_context.py`` is Phase 6's slice (read-only) --
    every adapter that touches project context implements it.
  * The write methods are only needed by ``application/tasks``
    use cases; forcing read-only adapters to implement them
    violates interface segregation.
  * Keeping the write protocol in its own file makes the
    dependency direction explicit: ``application/tasks`` depends
    on ``ports/project_tasks``, which depends on
    ``ports/project_context`` (for the DTO + statuses).

Design notes:

1. **Actor is required on every write.** Automation callers
   should use ``f"automation:{automation_id}"`` so the Tasks
   audit log (``audit_log`` table in the Tasks subsystem)
   distinguishes automation from human actors.

2. **Idempotency key is required on creation.** The adapter
   derives a deterministic ``task_id`` from the key so retries
   produce the same row rather than a duplicate. Callers compose
   keys like ``f"{automation_id}:{case_id}:{reason}"``.

3. **No ``add_comment`` / ``link_case``.** The underlying
   ``TaskManager`` has neither. Deferred to Phase 15 when the
   Tasks subsystem's write surface is extended. Case-task
   association today is captured via the task's ``metadata``
   dict (the adapter forwards ``request.metadata`` untouched).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

# Re-export the DTO and status constants so callers only need
# one import.
from omweb.automation.ports.project_context import ProjectTask


#: Valid task statuses. Mirrors ``TaskManager.update_task_status``.
TASK_STATUSES: frozenset[str] = frozenset(
    {"todo", "in_progress", "review", "done", "blocked"}
)

#: Valid task priorities. Mirrors ``TaskManager.create_task``.
TASK_PRIORITIES: frozenset[str] = frozenset(
    {"low", "medium", "high", "urgent"}
)


@dataclass(frozen=True, slots=True)
class CreateTaskRequest:
    """Input for ``ProjectTaskPort.create_task``.

    All fields except ``title`` are optional; the adapter forwards
    defaults that match ``TaskManager.create_task``'s signature.
    """

    title: str
    description: str | None = None
    priority: str = "medium"
    assignee: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class ProjectTaskPort(Protocol):
    """Write-capable Tasks port.

    Implementations wrap the Tasks subsystem's ``TaskManager``.
    Every method is ``async`` even though the manager is
    synchronous -- adapters wrap blocking calls in
    ``asyncio.to_thread`` when they become a bottleneck
    (HANDOFF §7 rule 9).
    """

    async def get_task(
        self, *, project_id: str, task_id: str
    ) -> ProjectTask | None:
        """Return the task, or ``None`` if absent / wrong project."""
        ...

    async def create_task(
        self,
        *,
        project_id: str,
        request: CreateTaskRequest,
        actor: str,
        idempotency_key: str,
    ) -> ProjectTask:
        """Create a task, or return the existing one for the key."""
        ...

    async def update_status(
        self,
        *,
        project_id: str,
        task_id: str,
        status: str,
        actor: str,
        reason: str | None = None,
    ) -> ProjectTask:
        """Transition a task's status; ``status`` must be in
        ``TASK_STATUSES``; missing task raises ``NotFoundError``.
        """
        ...


__all__ = [
    "CreateTaskRequest",
    "ProjectTask",
    "ProjectTaskPort",
    "TASK_PRIORITIES",
    "TASK_STATUSES",
]
