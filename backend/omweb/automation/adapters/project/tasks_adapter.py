# backend/omweb/automation/adapters/project/tasks_adapter.py

"""Adapter for reading project Tasks via the existing TaskManager.

Wraps ``omweb.projects.task_manager.TaskManager`` behind the
read slice of ``ProjectContextPort``. The manager is fully
synchronous; we run it directly on the event loop because every
call it makes is a small, bounded SQLite query (single-digit
milliseconds on this dataset). If that ever becomes a bottleneck,
wrap the calls in ``asyncio.to_thread`` -- the port's async
signatures make that change transparent to callers.

Design notes
------------

1. **Dependency injection over path guessing.**

   The adapter receives a ready ``TaskManager`` instance. The
   composition root is responsible for knowing where
   ``projects_tasks.db`` lives. This keeps the adapter testable
   with a fake manager and keeps the filesystem path out of the
   automation codebase.

2. **Data shape translation is explicit.**

   ``TaskManager.get_project_tasks`` returns raw dicts with a
   ``relationships`` key. The port's ``ProjectTask`` DTO drops
   that key (Phase 6 does not need relationships) and renames
   nothing else. A future Phase that needs relationships adds a
   field, it does not change the method.

3. **Empty project_id is a programming error, not "no results".**

   Matches the convention in ``AutomationRepository.get``: an
   empty argument raises ``ValidationError``, distinct from "no
   rows returned". ``TaskManager`` itself has no such guard, so
   the adapter adds one.
"""

from __future__ import annotations

from typing import Any

from omweb.automation.ports.project_context import ProjectTask
from omweb.automation.shared.errors import ValidationError


#: Statuses TaskManager accepts. Mirrors the set in
#: ``task_manager.update_task_status``. Exported so callers can
#: validate input before invoking the port.
_VALID_STATUSES: frozenset[str] = frozenset(
    {"todo", "in_progress", "review", "done", "blocked"}
)


class TasksAdapter:
    """Read-only Tasks access via ``TaskManager``."""

    def __init__(self, task_manager: Any) -> None:
        # Typed as ``Any`` to avoid importing the concrete class at
        # module load; the only requirement is that it has
        # ``get_project_tasks(project_id, status_filter=...)``.
        self._tm = task_manager

    async def list_tasks(
        self,
        project_id: str,
        *,
        status: str | None = None,
    ) -> list[ProjectTask]:
        """Return project tasks as typed DTOs.

        Args:
            project_id: Non-empty project identifier.
            status: Optional status filter. Must be one of
                ``todo``, ``in_progress``, ``review``, ``done``,
                ``blocked``.

        Raises:
            ValidationError: empty ``project_id`` or invalid
                ``status``.
        """
        if not project_id or not project_id.strip():
            raise ValidationError(
                "TasksAdapter.list_tasks requires a non-empty "
                "project_id.",
                extra={"project_id": project_id},
            )
        if status is not None and status not in _VALID_STATUSES:
            raise ValidationError(
                f"Invalid task status {status!r}.",
                extra={
                    "status": status,
                    "allowed": sorted(_VALID_STATUSES),
                },
            )

        raw_tasks = self._tm.get_project_tasks(
            project_id, status_filter=status
        )

        result: list[ProjectTask] = []
        for raw in raw_tasks or []:
            if not isinstance(raw, dict):
                continue
            # ``TaskManager.get_project_tasks`` filters out None
            # results internally (``if self.get_task(tid)``), so
            # anything reaching here is a valid row.
            metadata = raw.get("metadata")
            result.append(
                ProjectTask(
                    id=str(raw.get("id", "")),
                    project_id=str(raw.get("project_id", project_id)),
                    title=str(raw.get("title", "")),
                    description=(
                        raw.get("description")
                        if isinstance(raw.get("description"), str)
                        else None
                    ),
                    status=str(raw.get("status", "todo")),
                    priority=str(raw.get("priority", "medium")),
                    assignee=(
                        raw.get("assignee")
                        if isinstance(raw.get("assignee"), str)
                        else None
                    ),
                    created_at=str(raw.get("created_at", "")),
                    updated_at=str(raw.get("updated_at", "")),
                    metadata=(
                        metadata
                        if isinstance(metadata, dict)
                        else {}
                    ),
                )
            )
        return result


__all__ = ["TasksAdapter"]
