# backend/omweb/automation/builtins/integrations/ai/__init__.py

"""AI integration nodes — structured generations via ModelGateway.

Exposes ``register_ai_nodes()`` called from ``main.py``'s lifespan.
"""

from __future__ import annotations

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.register import register_node
from omweb.automation.builtins.integrations.ai.definition import (
    AI_TASK_DEFINITION,
)
from omweb.automation.builtins.integrations.ai.executor import (
    AiTaskExecutor,
)


def register_ai_nodes(catalog: NodeCatalog) -> None:
    """Register all AI integration nodes on ``catalog``."""
    register_node(
        catalog,
        definition=AI_TASK_DEFINITION,
        executor=AiTaskExecutor(),
    )


__all__ = ["register_ai_nodes"]
