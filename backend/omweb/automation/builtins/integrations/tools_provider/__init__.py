# backend/omweb/automation/builtins/integrations/tools_provider/__init__.py

"""Tools Provider node — emits a list of tool IDs for ``agent.run.tools``."""

from __future__ import annotations

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.register import register_node
from omweb.automation.builtins.integrations.tools_provider.definition import (
    TOOLS_PROVIDER_DEFINITION,
)
from omweb.automation.builtins.integrations.tools_provider.executor import (
    ToolsProviderExecutor,
)


def register_tools_provider_nodes(catalog: NodeCatalog) -> None:
    register_node(
        catalog,
        definition=TOOLS_PROVIDER_DEFINITION,
        executor=ToolsProviderExecutor(),
    )


__all__ = ["register_tools_provider_nodes"]
