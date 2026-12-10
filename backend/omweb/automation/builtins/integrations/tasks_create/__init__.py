# backend/omweb/automation/builtins/integrations/tasks_create/__init__.py

"""Tasks Create node — provides the ``tasks_create`` capability."""

from __future__ import annotations

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.register import register_node
from omweb.automation.builtins.integrations.tasks_create.definition import (
    TASKS_CREATE_DEFINITION,
)
from omweb.automation.builtins.integrations.tasks_create.executor import (
    TasksCreateExecutor,
)


def register_tasks_create_nodes(catalog: NodeCatalog) -> None:
    register_node(
        catalog,
        definition=TASKS_CREATE_DEFINITION,
        executor=TasksCreateExecutor(),
    )


__all__ = ["register_tasks_create_nodes"]
