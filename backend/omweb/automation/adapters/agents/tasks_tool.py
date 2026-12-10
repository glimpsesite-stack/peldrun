# backend/omweb/automation/adapters/agents/tasks_tool.py

"""Build ``WebToolAdapter`` for the project's task list.

Used by ``PeldrunAgentAdapter.run`` to expose ``tasks_list`` as a
callable tool when the workflow author explicitly wires
``tasks.list.tools`` into ``agent.run.tools``.

The tool surfaces project tasks (``ProjectContextPort.list_tasks``)
to the agent in a compact, LLM-friendly markdown form.
"""

from __future__ import annotations

import logging
from typing import Any

from peldrun.tools.contract import ToolResult


logger = logging.getLogger(
    "omweb.automation.adapters.agents.tasks_tool"
)


_TASKS_LIST_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {
            "type": "string",
            "enum": [
                "todo",
                "in_progress",
                "review",
                "done",
                "blocked",
            ],
            "description": (
                "Optional status filter. Omit to return every "
                "task regardless of status."
            ),
        },
    },
    "additionalProperties": False,
}


_TASKS_LIST_DESCRIPTION = (
    "Return the current project's tasks (title, description, "
    "status, priority, assignee). Use this to answer questions "
    "about what work is planned or in progress. Pass a `status` "
    "filter when you need only one bucket (e.g. `todo` for "
    "backlog items, `in_progress` for active work)."
)


def build_tasks_list_tool(
    *,
    project_context: Any,
    project_id: str,
    workspace_root: str,
):
    """Return a ``WebToolAdapter`` for ``tasks_list``."""
    from omweb.adapters.core_adapter import WebToolAdapter

    async def _execute_tasks_list(status: str | None = None) -> ToolResult:
        effective_status: str | None = None
        if isinstance(status, str) and status.strip():
            effective_status = status.strip()

        try:
            tasks = await project_context.list_tasks(
                project_id, status=effective_status
            )
        except Exception as exc:
            logger.warning(
                "tasks_list_tool.list_failed",
                extra={
                    "project_id": project_id,
                    "status": effective_status,
                    "error": str(exc),
                },
            )
            return ToolResult(
                output=f"Task listing failed: {exc}",
                exit_code=1,
                is_error=True,
                metadata={
                    "error_code": "TASKS_LIST_FAILED",
                    "project_id": project_id,
                },
            )

        if not tasks:
            label = (
                f"with status '{effective_status}'"
                if effective_status
                else "in this project"
            )
            return ToolResult(
                output=f"No tasks found {label}.",
                exit_code=0,
                is_error=False,
                metadata={
                    "count": 0,
                    "filter_status": effective_status,
                },
            )

        lines: list[str] = [
            f"Found {len(tasks)} task(s)"
            + (
                f" with status '{effective_status}'"
                if effective_status
                else ""
            )
            + ":",
            "",
        ]
        for t in tasks:
            lines.append(
                f"- [{t.status}] {t.title} (priority: {t.priority})"
            )
            if t.description:
                # Truncate long descriptions to keep the payload
                # compact; the agent can call again with a status
                # filter if it needs more.
                desc = t.description.strip()
                if len(desc) > 200:
                    desc = desc[:200] + "…"
                lines.append(f"  {desc}")
            if t.assignee:
                lines.append(f"  Assignee: {t.assignee}")
            lines.append("")

        return ToolResult(
            output="\n".join(lines),
            exit_code=0,
            is_error=False,
            metadata={
                "count": len(tasks),
                "filter_status": effective_status,
            },
        )

    return WebToolAdapter(
        name="tasks_list",
        description=_TASKS_LIST_DESCRIPTION,
        parameters=_TASKS_LIST_PARAMETERS,
        executor=_execute_tasks_list,
        workspace_root=str(workspace_root),
    )


# ---------------------------------------------------------------------------
# tasks_create tool
# ---------------------------------------------------------------------------


_TASKS_CREATE_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {
            "type": "string",
            "description": (
                "Short, imperative title for the task "
                "(e.g. 'Fix login bug', 'Review Q4 report')."
            ),
        },
        "description": {
            "type": "string",
            "description": (
                "Longer description of what needs to be done. "
                "Omit when the title is self-explanatory."
            ),
        },
        "priority": {
            "type": "string",
            "enum": ["low", "medium", "high", "critical"],
            "description": (
                "Task priority. Defaults to 'medium' when omitted."
            ),
        },
        "assignee": {
            "type": "string",
            "description": (
                "Optional human assignee name or id. Leave empty "
                "for an unassigned task."
            ),
        },
    },
    "required": ["title"],
    "additionalProperties": False,
}


_TASKS_CREATE_DESCRIPTION = (
    "Create a new task in the current project's task board. "
    "Use this when the user explicitly asks you to add a task, "
    "open an issue, or track a follow-up. Provide a clear title "
    "and (optionally) a description. Do NOT create tasks without "
    "an explicit user request."
)


def build_tasks_create_tool(
    *,
    project_context: Any,
    project_id: str,
    workspace_root: str,
    run_id: str,
):
    """Return a ``WebToolAdapter`` for ``tasks_create``.

    Idempotency trade-off: the tool generates a unique
    idempotency key per invocation. If the whole run retries
    due to an infrastructure failure, a duplicate task MAY be
    created. This matches the standard create-operation
    contract and is preferable to silent no-ops on legitimate
    repeat calls.
    """
    import uuid

    from omweb.adapters.core_adapter import WebToolAdapter
    from omweb.automation.ports.project_tasks import (
        CreateTaskRequest,
        TASK_PRIORITIES,
    )

    create_fn = getattr(project_context, "create_task", None)
    if not callable(create_fn):
        raise ValueError(
            "project_context does not expose create_task() — "
            "CompositeProjectContextAdapter must be updated "
            "with the create_task method for tasks_create to "
            "work."
        )

    async def _execute_tasks_create(
        title: str,
        description: str | None = None,
        priority: str | None = None,
        assignee: str | None = None,
    ) -> ToolResult:
        if not isinstance(title, str) or not title.strip():
            return ToolResult(
                output="Error: 'title' must be a non-empty string.",
                exit_code=1,
                is_error=True,
                metadata={"error_code": "EMPTY_TITLE"},
            )

        effective_priority = (
            priority.strip().lower()
            if isinstance(priority, str) and priority.strip()
            else "medium"
        )
        if effective_priority not in TASK_PRIORITIES:
            return ToolResult(
                output=(
                    f"Error: invalid priority "
                    f"{effective_priority!r}. Allowed: "
                    f"{sorted(TASK_PRIORITIES)}."
                ),
                exit_code=1,
                is_error=True,
                metadata={
                    "error_code": "INVALID_PRIORITY",
                    "priority": effective_priority,
                },
            )

        # Unique per-invocation key. See docstring.
        idempotency_key = (
            f"{run_id}:tasks_create:{uuid.uuid4().hex}"
        )

        try:
            request = CreateTaskRequest(
                title=title.strip(),
                description=(
                    description.strip()
                    if isinstance(description, str)
                    and description.strip()
                    else None
                ),
                priority=effective_priority,
                assignee=(
                    assignee.strip()
                    if isinstance(assignee, str)
                    and assignee.strip()
                    else None
                ),
                metadata={},
            )
        except Exception as exc:
            return ToolResult(
                output=f"Failed to build CreateTaskRequest: {exc}",
                exit_code=1,
                is_error=True,
                metadata={
                    "error_code": "REQUEST_BUILD_FAILED",
                },
            )

        try:
            created = await create_fn(
                project_id,
                request=request,
                actor="agent",
                idempotency_key=idempotency_key,
            )
        except Exception as exc:
            logger.warning(
                "tasks_create_tool.create_failed",
                extra={
                    "project_id": project_id,
                    "title": title[:80],
                    "error": str(exc),
                },
            )
            return ToolResult(
                output=f"Task creation failed: {exc}",
                exit_code=1,
                is_error=True,
                metadata={
                    "error_code": "TASK_CREATE_FAILED",
                    "project_id": project_id,
                },
            )

        return ToolResult(
            output=(
                f"Created task {created.id!r}: "
                f"{created.title} (priority: {created.priority}, "
                f"status: {created.status})"
            ),
            exit_code=0,
            is_error=False,
            metadata={
                "task_id": created.id,
                "title": created.title,
                "priority": created.priority,
                "status": created.status,
            },
        )

    return WebToolAdapter(
        name="tasks_create",
        description=_TASKS_CREATE_DESCRIPTION,
        parameters=_TASKS_CREATE_PARAMETERS,
        executor=_execute_tasks_create,
        workspace_root=str(workspace_root),
    )


__all__ = ["build_tasks_list_tool", "build_tasks_create_tool"]
