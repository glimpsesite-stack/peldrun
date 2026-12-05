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

import hashlib
from typing import Any

from omweb.automation.ports.project_context import ProjectTask
from omweb.automation.ports.project_tasks import (
    CaseTaskLink,
    CreateTaskRequest,
    TASK_PRIORITIES,
    TASK_STATUSES,
    TaskCommentRequest,
)
from omweb.automation.shared.errors import (
    NotFoundError,
    ValidationError,
)


#: Statuses TaskManager accepts. Mirrors the set in
#: ``task_manager.update_task_status``. Exported so callers can
#: validate input before invoking the port.
# Alias so existing ``list_tasks`` references stay unchanged;
# the canonical set lives in ``ports/project_tasks.py``.
_VALID_STATUSES: frozenset[str] = TASK_STATUSES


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
            result.append(self._to_dto(raw, project_id))
        return result

    # ------------------------------------------------------------------
    # Write surface (Phase 11.4)
    # ------------------------------------------------------------------

    async def get_task(
        self, *, project_id: str, task_id: str
    ) -> ProjectTask | None:
        """Return the task, or ``None`` if absent / wrong project.

        Project isolation: a task that exists under a different
        ``project_id`` is reported as ``None`` (REST 404
        semantics).
        """
        if not project_id or not project_id.strip():
            raise ValidationError(
                "TasksAdapter.get_task requires a non-empty "
                "project_id.",
                extra={"project_id": project_id},
            )
        if not task_id or not task_id.strip():
            raise ValidationError(
                "TasksAdapter.get_task requires a non-empty "
                "task_id.",
                extra={"task_id": task_id},
            )
        raw = self._tm.get_task(task_id.strip())
        if raw is None:
            return None
        if raw.get("project_id") != project_id:
            return None
        return self._to_dto(raw, project_id)

    async def create_task(
        self,
        *,
        project_id: str,
        request: CreateTaskRequest,
        actor: str,
        idempotency_key: str,
    ) -> ProjectTask:
        """Create a task, honoring idempotency by key.

        The ``task_id`` is derived deterministically from
        ``idempotency_key`` via SHA-256; two calls with the same
        key resolve to the same row. An existing row in a
        DIFFERENT project is rejected -- the same key cannot span
        projects.
        """
        if not project_id or not project_id.strip():
            raise ValidationError(
                "TasksAdapter.create_task requires a non-empty "
                "project_id.",
                extra={"project_id": project_id},
            )
        if not actor or not actor.strip():
            raise ValidationError(
                "TasksAdapter.create_task requires a non-empty "
                "actor.",
                extra={"actor": actor},
            )
        if not idempotency_key or not idempotency_key.strip():
            raise ValidationError(
                "TasksAdapter.create_task requires a non-empty "
                "idempotency_key.",
                extra={"idempotency_key": idempotency_key},
            )
        if not request.title or not request.title.strip():
            raise ValidationError(
                "TasksAdapter.create_task requires a non-empty "
                "title.",
            )
        if request.priority not in TASK_PRIORITIES:
            raise ValidationError(
                f"Invalid task priority {request.priority!r}.",
                extra={
                    "priority": request.priority,
                    "allowed": sorted(TASK_PRIORITIES),
                },
            )

        derived_id = "task-" + hashlib.sha256(
            idempotency_key.strip().encode("utf-8")
        ).hexdigest()[:32]

        existing = self._tm.get_task(derived_id)
        if existing is not None:
            if existing.get("project_id") != project_id:
                raise ValidationError(
                    f"Idempotency key {idempotency_key!r} was "
                    f"already used in a different project.",
                    extra={
                        "idempotency_key": idempotency_key,
                        "derived_task_id": derived_id,
                        "existing_project_id": existing.get(
                            "project_id"
                        ),
                        "requested_project_id": project_id,
                    },
                )
            return self._to_dto(existing, project_id)

        try:
            raw = self._tm.create_task(
                task_id=derived_id,
                project_id=project_id,
                title=request.title,
                description=request.description,
                priority=request.priority,
                assignee=request.assignee,
                metadata=dict(request.metadata or {}),
                actor=actor,
            )
        except Exception as exc:
            # TaskManager raises ``TaskValidationError`` for empty
            # title / invalid priority / similar; wrap it in the
            # shared ``ValidationError`` so callers get a
            # consistent exception type across ports.
            raise ValidationError(str(exc)) from exc
        return self._to_dto(raw, project_id)

    async def update_status(
        self,
        *,
        project_id: str,
        task_id: str,
        status: str,
        actor: str,
        reason: str | None = None,
    ) -> ProjectTask:
        """Transition a task's status.

        Validates the status against ``TASK_STATUSES`` and
        confirms the task exists in ``project_id`` before
        delegating. A missing task raises ``NotFoundError``; a
        task in a different project is also reported as not
        found.
        """
        if not project_id or not project_id.strip():
            raise ValidationError(
                "TasksAdapter.update_status requires a non-empty "
                "project_id.",
                extra={"project_id": project_id},
            )
        if not task_id or not task_id.strip():
            raise ValidationError(
                "TasksAdapter.update_status requires a non-empty "
                "task_id.",
                extra={"task_id": task_id},
            )
        if not actor or not actor.strip():
            raise ValidationError(
                "TasksAdapter.update_status requires a non-empty "
                "actor.",
                extra={"actor": actor},
            )
        if status not in TASK_STATUSES:
            raise ValidationError(
                f"Invalid task status {status!r}.",
                extra={
                    "status": status,
                    "allowed": sorted(TASK_STATUSES),
                },
            )

        existing = self._tm.get_task(task_id.strip())
        if existing is None:
            raise NotFoundError(
                f"Task {task_id!r} not found.",
                extra={"task_id": task_id},
            )
        if existing.get("project_id") != project_id:
            raise NotFoundError(
                f"Task {task_id!r} not found in project "
                f"{project_id!r}.",
                extra={
                    "task_id": task_id,
                    "project_id": project_id,
                },
            )

        try:
            raw = self._tm.update_task_status(
                task_id.strip(), status, actor, reason
            )
        except Exception as exc:
            raise ValidationError(str(exc)) from exc
        return self._to_dto(raw, project_id)

    # ------------------------------------------------------------------
    # Mapping helper
    # ------------------------------------------------------------------

    @staticmethod
    def _to_dto(
        raw: dict[str, Any], fallback_project_id: str
    ) -> ProjectTask:
        metadata = raw.get("metadata")
        return ProjectTask(
            id=str(raw.get("id", "")),
            project_id=str(
                raw.get("project_id", fallback_project_id)
            ),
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
                metadata if isinstance(metadata, dict) else {}
            ),
        )


class _CaseAwareTasksAdapter(TasksAdapter):
    """``TasksAdapter`` that also exposes the Phase 13 extensions.

    Only instantiated by ``build_tasks_adapter`` when the underlying
    ``TaskManager`` supports ``add_comment`` and ``link_case``. The
    subclass exists today so the wiring is ready the moment the
    manager gains those methods; until then, the base
    ``TasksAdapter`` is returned and ``supports_case_awareness``
    correctly reports ``False``.
    """

    async def add_comment(self, request: TaskCommentRequest) -> None:
        """Append one comment to the task's activity log."""
        try:
            self._tm.add_comment(
                task_id=request.task_id,
                body=request.body,
                author=request.author,
                occurred_at=request.occurred_at,
                project_id=request.project_id,
                idempotency_key=request.idempotency_key,
            )
        except Exception as exc:
            raise ValidationError(str(exc)) from exc

    async def link_case(self, link: CaseTaskLink) -> None:
        """Persist a case <-> task association (idempotent on key)."""
        try:
            self._tm.link_case(
                case_id=link.case_id,
                task_id=link.task_id,
                reason=link.reason,
                project_id=link.project_id,
                created_at=link.created_at,
            )
        except Exception as exc:
            raise ValidationError(str(exc)) from exc


def build_tasks_adapter() -> "TasksAdapter":
    """Construct a ``TasksAdapter`` bound to the canonical TaskManager.

    Imported lazily so that:

      * module import of this adapter never pulls in
        ``omweb.projects.task_manager`` (and its sqlite bootstrap)
        during unit tests that only exercise the read path with a
        fake;
      * the automation package keeps a one-way dependency on the
        backend: automation imports backend, never the reverse.

    The TaskManager database path is resolved by ``omweb.config``
    (``STORAGE_ROOT / "projects_tasks.db"``), which is the same path
    ``omweb.routers.projects`` uses. Automation must not invent a
    second Tasks database (plan v2.0 section 33).

    Returns the case-aware subclass when the manager exposes
    ``add_comment`` / ``link_case``; otherwise returns the base
    adapter, which keeps ``supports_case_awareness(port) == False``
    and lets the application layer degrade cleanly.
    """
    from omweb.config import STORAGE_ROOT
    from omweb.projects.task_manager import TaskManager

    manager = TaskManager(str(STORAGE_ROOT / "projects_tasks.db"))
    if hasattr(manager, "add_comment") and hasattr(manager, "link_case"):
        return _CaseAwareTasksAdapter(manager)
    return TasksAdapter(manager)


__all__ = ["TasksAdapter", "build_tasks_adapter"]
