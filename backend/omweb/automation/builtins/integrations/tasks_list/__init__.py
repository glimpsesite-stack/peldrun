# backend/omweb/automation/builtins/integrations/tasks_list/__init__.py

"""Tasks List node — read project tasks."""

from __future__ import annotations

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.register import register_node
from omweb.automation.builtins.integrations.tasks_list.definition import (
    TASKS_LIST_DEFINITION,
)
from omweb.automation.builtins.integrations.tasks_list.executor import (
    TasksListExecutor,
)


def register_tasks_list_nodes(catalog: NodeCatalog) -> None:
    register_node(
        catalog,
        definition=TASKS_LIST_DEFINITION,
        executor=TasksListExecutor(),
    )


__all__ = ["register_tasks_list_nodes"]
