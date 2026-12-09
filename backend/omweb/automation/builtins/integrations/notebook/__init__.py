# backend/omweb/automation/builtins/integrations/notebook/__init__.py

"""Notebook nodes — list and read project notebooks."""

from __future__ import annotations

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.register import register_node
from omweb.automation.builtins.integrations.notebook.definition import (
    NOTEBOOK_LIST_DEFINITION,
    NOTEBOOK_READ_DEFINITION,
)
from omweb.automation.builtins.integrations.notebook.executor import (
    NotebookListExecutor,
    NotebookReadExecutor,
)


def register_notebook_list_nodes(catalog: NodeCatalog) -> None:
    register_node(
        catalog,
        definition=NOTEBOOK_LIST_DEFINITION,
        executor=NotebookListExecutor(),
    )


def register_notebook_read_nodes(catalog: NodeCatalog) -> None:
    register_node(
        catalog,
        definition=NOTEBOOK_READ_DEFINITION,
        executor=NotebookReadExecutor(),
    )


__all__ = [
    "register_notebook_list_nodes",
    "register_notebook_read_nodes",
]
