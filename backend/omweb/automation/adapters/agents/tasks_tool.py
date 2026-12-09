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


__all__ = ["build_tasks_list_tool"]
