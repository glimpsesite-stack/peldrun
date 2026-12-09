# backend/omweb/automation/builtins/integrations/knowledge_search/__init__.py

"""Knowledge Search node — query the project's indexed knowledge base."""

from __future__ import annotations

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.register import register_node
from omweb.automation.builtins.integrations.knowledge_search.definition import (
    KNOWLEDGE_SEARCH_DEFINITION,
)
from omweb.automation.builtins.integrations.knowledge_search.executor import (
    KnowledgeSearchExecutor,
)


def register_knowledge_search_nodes(catalog: NodeCatalog) -> None:
    register_node(
        catalog,
        definition=KNOWLEDGE_SEARCH_DEFINITION,
        executor=KnowledgeSearchExecutor(),
    )


__all__ = ["register_knowledge_search_nodes"]
