# backend/omweb/automation/builtins/integrations/agent/__init__.py

"""Agent integration node — full PELDRUN agent runtime.

Exposes ``register_agent_nodes()`` called from ``main.py``'s lifespan.
"""

from __future__ import annotations

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.register import register_node
from omweb.automation.builtins.integrations.agent.definition import (
    AGENT_RUN_DEFINITION,
)
from omweb.automation.builtins.integrations.agent.executor import (
    AgentRunExecutor,
)


def register_agent_nodes(catalog: NodeCatalog) -> None:
    """Register all ``agent.*`` nodes on ``catalog``."""
    register_node(
        catalog,
        definition=AGENT_RUN_DEFINITION,
        executor=AgentRunExecutor(),
    )


__all__ = ["register_agent_nodes"]
