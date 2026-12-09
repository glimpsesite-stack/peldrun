# backend/omweb/automation/builtins/integrations/tools_provider/executor.py

"""Executor for ``tools.provider``."""

from __future__ import annotations

from typing import Any

from omweb.automation.application.workflows.template import substitute
from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.ports.node_executor import (
    ExecutionContext,
    NodeResult,
)


class ToolsProviderExecutor:
    """Emit a normalized list of tool IDs."""

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        params = node.parameters or {}
        raw = params.get("tool_ids") or []

        tools: list[str] = []
        if isinstance(raw, list):
            for entry in raw:
                if not isinstance(entry, str):
                    continue
                resolved = substitute(entry, context.data_context)
                if not isinstance(resolved, str):
                    resolved = str(resolved)
                v = resolved.strip()
                if v and v not in tools:
                    tools.append(v)

        return NodeResult(
            output={"tools": tools},
            selected_outputs=("tools",),
        )


__all__ = ["ToolsProviderExecutor"]
