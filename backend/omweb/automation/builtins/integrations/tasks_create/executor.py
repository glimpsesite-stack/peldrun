# backend/omweb/automation/builtins/integrations/tasks_create/executor.py

"""Executor for ``tasks.create``.

Like ``tasks.list`` and ``notebook.list``, this node does NOT
perform the actual creation. It only declares that the
``tasks_create`` capability is available for the agent. The
actual creation happens inside the tool (`tasks_tool.py`) when
the LLM calls it with a title/description.
"""

from __future__ import annotations

from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.ports.node_executor import (
    ExecutionContext,
    NodeResult,
)
from omweb.automation.shared.errors import ExecutionError


class TasksCreateExecutor:
    """Return the ``tasks_create`` capability marker."""

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        if context.services is None:
            raise ExecutionError(
                f"Node {node.id!r} (tasks.create) requires "
                f"ExecutionServices, but none was provided.",
                extra={
                    "reason": "missing_services",
                    "node_id": node.id,
                },
            )

        project_id = getattr(context.services, "project_id", None)
        if not isinstance(project_id, str) or not project_id.strip():
            raise ExecutionError(
                f"Node {node.id!r} (tasks.create) requires a "
                f"project-scoped automation.",
                extra={
                    "reason": "project_scope_required",
                    "node_id": node.id,
                },
            )

        try:
            context.services.require_project_context()
        except Exception as exc:
            raise ExecutionError(
                f"Node {node.id!r} (tasks.create) requires a "
                f"ProjectContext service.",
                extra={
                    "reason": "missing_project_context",
                    "node_id": node.id,
                },
            ) from exc

        return NodeResult(
            output={"tools": ["tasks_create"]},
            selected_outputs=("tools",),
            metadata={"project_id": project_id.strip()},
        )


__all__ = ["TasksCreateExecutor"]
