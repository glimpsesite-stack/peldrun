# backend/omweb/automation/builtins/integrations/case_create/executor.py

"""Executor for ``case.create`` (capability provider).

Identical in behaviour to ``tasks.list`` and ``notebook.list``:
this executor performs NO business logic. It simply returns the
list of tool ids it provides, which the workflow graph routes
into ``agent.run.tools``.

The actual case-creation logic lives in the agent tool built by
``omweb.automation.adapters.agents.case_tool.build_case_create_tool``,
which the agent adapter attaches when the ``case_create`` tool
id reaches it via the ``tools`` input port.
"""

from __future__ import annotations

from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.ports.node_executor import (
    ExecutionContext,
    NodeResult,
)


class CaseCreateExecutor:
    """Declare the ``case_create`` tool as a capability.

    No services are required -- the executor does not touch the
    database, contact records, or any provider. All it does is
    return the tool id so the graph can route it to an agent.
    """

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        return NodeResult(
            output={"tools": ["case_create"]},
            selected_outputs=("tools",),
            metadata={"tool_id": "case_create"},
        )


__all__ = ["CaseCreateExecutor"]
