# backend/omweb/automation/builtins/integrations/memory_read/__init__.py

"""Memory Read node — retrieve project memory entries."""

from __future__ import annotations

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.register import register_node
from omweb.automation.builtins.integrations.memory_read.definition import (
    MEMORY_READ_DEFINITION,
)
from omweb.automation.builtins.integrations.memory_read.executor import (
    MemoryReadExecutor,
)


def register_memory_read_nodes(catalog: NodeCatalog) -> None:
    register_node(
        catalog,
        definition=MEMORY_READ_DEFINITION,
        executor=MemoryReadExecutor(),
    )


__all__ = ["register_memory_read_nodes"]
