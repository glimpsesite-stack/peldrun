# backend/omweb/automation/builtins/integrations/mcp_provider/executor.py

"""Executor for ``mcp.provider``."""

from __future__ import annotations

from omweb.automation.application.workflows.template import substitute
from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.ports.node_executor import (
    ExecutionContext,
    NodeResult,
)


class McpProviderExecutor:
    """Emit a normalized list of MCP server IDs."""

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        params = node.parameters or {}
        raw = params.get("server_ids") or []

        servers: list[str] = []
        if isinstance(raw, list):
            for entry in raw:
                if not isinstance(entry, str):
                    continue
                resolved = substitute(entry, context.data_context)
                if not isinstance(resolved, str):
                    resolved = str(resolved)
                v = resolved.strip()
                if v and v not in servers:
                    servers.append(v)

        return NodeResult(
            output={"mcp_servers": servers},
            selected_outputs=("mcp",),
        )


__all__ = ["McpProviderExecutor"]
