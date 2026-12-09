# backend/omweb/automation/builtins/integrations/mcp_provider/__init__.py

"""MCP Provider node — emits a list of MCP server IDs for ``agent.run.mcp``."""

from __future__ import annotations

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.register import register_node
from omweb.automation.builtins.integrations.mcp_provider.definition import (
    MCP_PROVIDER_DEFINITION,
)
from omweb.automation.builtins.integrations.mcp_provider.executor import (
    McpProviderExecutor,
)


def register_mcp_provider_nodes(catalog: NodeCatalog) -> None:
    register_node(
        catalog,
        definition=MCP_PROVIDER_DEFINITION,
        executor=McpProviderExecutor(),
    )


__all__ = ["register_mcp_provider_nodes"]
