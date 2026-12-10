# backend/omweb/automation/builtins/integrations/tasks_list/executor.py

"""Executor for ``tasks.list``.

Reads from ``services.project_context.list_tasks`` — the same
``ProjectContextPort`` the context resolver uses to build prompts.
Tasks are managed in the project's task DB (``projects_tasks.db``)
and are never written by this node.
"""

from __future__ import annotations

from typing import Any

from omweb.automation.application.workflows.template import substitute
from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.ports.node_executor import (
    ExecutionContext,
    NodeResult,
)
from omweb.automation.shared.errors import ExecutionError


class TasksListExecutor:
    """Return project tasks, optionally filtered by status."""

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        if context.services is None:
            raise ExecutionError(
                f"Node {node.id!r} (tasks.list) requires "
                f"ExecutionServices, but none was provided.",
                extra={
                    "reason": "missing_services",
                    "node_id": node.id,
                },
            )

        project_id = getattr(context.services, "project_id", None)
        if not isinstance(project_id, str) or not project_id.strip():
            raise ExecutionError(
                f"Node {node.id!r} (tasks.list) requires a "
                f"project-scoped automation. This run is global "
                f"and has no project workspace.",
                extra={
                    "reason": "project_scope_required",
                    "node_id": node.id,
                },
            )
        project_id = project_id.strip()

        try:
            project_context = context.services.require_project_context()
        except Exception as exc:
            raise ExecutionError(
                f"Node {node.id!r} (tasks.list) requires a "
                f"ProjectContext service, but none is available.",
                extra={
                    "reason": "missing_project_context",
                    "node_id": node.id,
                },
            ) from exc

        params = node.parameters or {}
        raw_status = params.get("status")
        status: str | None = None
        if isinstance(raw_status, str) and raw_status.strip():
            resolved = substitute(
                raw_status, context.data_context
            )
            if isinstance(resolved, str) and resolved.strip():
                status = resolved.strip()

        return NodeResult(
            output={"tools": ["tasks_list"]},
            selected_outputs=("tools",),
            metadata={"project_id": project_id},
        )


__all__ = ["TasksListExecutor"]
