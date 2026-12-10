# backend/omweb/automation/builtins/integrations/case_create/__init__.py

"""Case Create node — create or reuse a support case for the
current conversation."""

from __future__ import annotations

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.register import register_node
from omweb.automation.builtins.integrations.case_create.definition import (
    CASE_CREATE_DEFINITION,
)
from omweb.automation.builtins.integrations.case_create.executor import (
    CaseCreateExecutor,
)


def register_case_create_nodes(catalog: NodeCatalog) -> None:
    register_node(
        catalog,
        definition=CASE_CREATE_DEFINITION,
        executor=CaseCreateExecutor(),
    )


__all__ = ["register_case_create_nodes"]
