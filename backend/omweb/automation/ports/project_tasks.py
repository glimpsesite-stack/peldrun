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

3. **Case-aware extensions live in a narrower protocol.**
   The base ``ProjectTaskPort`` stays frozen so adapters that
   cannot speak comments/links are not forced to implement
   them. ``CaseAwareTaskPort`` declares the extensions, and
   callers opt in via ``supports_case_awareness``. Whether an
   adapter actually supports them depends on the underlying
   ``TaskManager`` -- ``build_tasks_adapter`` only wires the
   case-aware variant when the manager exposes ``add_comment``
   and ``link_case``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

# Re-export the DTO and status constants so callers only need
# one import.
from omweb.automation.ports.project_context import ProjectTask

from datetime import datetime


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

# ---------------------------------------------------------------------------
# Phase 13 -- optional case-aware extensions.
#
# The base ``ProjectTaskPort`` above stays frozen: not every tasks backend
# can store comments or remember which support case spawned a task. Adding
# methods directly to the base protocol would silently break every adapter
# that satisfies it structurally today, so the extensions live in a
# narrower protocol that callers opt into via ``isinstance``.
#
# Phase 13 therefore must not *require* these capabilities -- it may only
# use them when the wired adapter declares support. When the adapter does
# not, the application layer degrades to "task created, no cross-link",
# which is the behaviour that already exists today.
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class TaskCommentRequest:
    """A note to append to an existing task's activity log.

    ``idempotency_key`` protects against double-submitting the same
    escalation comment when a case workflow retries; adapters that
    support it should collapse repeats rather than appending twice.
    """

    task_id: str
    body: str
    author: str
    occurred_at: datetime
    project_id: str | None = None
    idempotency_key: str | None = None


@dataclass(frozen=True, slots=True)
class CaseTaskLink:
    """A durable association between a support case and a task.

    ``reason`` is the deduplication dimension. Two escalations of the
    same case for the same reason must resolve to one task; two
    escalations for different reasons must not. Adapters that cannot
    enforce this should reject the write rather than silently
    duplicating work.
    """

    case_id: str
    task_id: str
    reason: str
    project_id: str
    created_at: datetime


@runtime_checkable
class CaseAwareTaskPort(ProjectTaskPort, Protocol):
    """A ``ProjectTaskPort`` that also speaks comments and case links."""

    async def add_comment(self, request: TaskCommentRequest) -> None:
        """Append ``request.body`` to the task's activity log."""
        ...

    async def link_case(self, link: CaseTaskLink) -> None:
        """Persist ``link``; must be idempotent on (case_id, reason)."""
        ...


def supports_case_awareness(port: ProjectTaskPort) -> bool:
    """Return True when ``port`` implements the Phase 13 extensions.

    Call sites use this to decide whether comment mirroring and case
    linking are available, instead of catching ``AttributeError``.
    """
    return isinstance(port, CaseAwareTaskPort)

__all__ = [
    "CaseAwareTaskPort",
    "CaseTaskLink",
    "CreateTaskRequest",
    "ProjectTask",
    "ProjectTaskPort",
    "TASK_PRIORITIES",
    "TASK_STATUSES",
    "TaskCommentRequest",
    "supports_case_awareness",
]
