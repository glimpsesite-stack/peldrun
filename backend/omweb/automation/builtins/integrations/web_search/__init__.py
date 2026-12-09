# backend/omweb/automation/builtins/integrations/web_search/__init__.py

"""Web Search integration node — invokes the platform ``web_search`` tool.

Exposes ``register_web_search_nodes()`` called from ``main.py``'s
lifespan.
"""

from __future__ import annotations

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.register import register_node
from omweb.automation.builtins.integrations.web_search.definition import (
    WEB_SEARCH_DEFINITION,
)
from omweb.automation.builtins.integrations.web_search.executor import (
    WebSearchExecutor,
)


def register_web_search_nodes(catalog: NodeCatalog) -> None:
    """Register the ``web.search`` node on ``catalog``."""
    register_node(
        catalog,
        definition=WEB_SEARCH_DEFINITION,
        executor=WebSearchExecutor(),
    )


__all__ = ["register_web_search_nodes"]
