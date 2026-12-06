# backend/omweb/automation/builtins/core/end.py

"""Core End node — terminates the graph path.

The End node is the only node type with no output ports. When the
scheduler activates it, the branch that reached it terminates. Other
branches (in a parallel or conditional graph) may still be active.

Design rules (Blueprint §7.2, §11.3):
  * No outgoing edges are permitted — enforced by the fact that
    ``END_DEFINITION.output_ports`` is empty and the Graph Compiler
    rejects any edge with ``source_handle`` that does not resolve to
    a declared output port.
  * The executor always succeeds. An End node cannot fail — if it
    were to fail, there would be no way to route the error (no
    outputs). The runtime treats any exception here as a programming
    error, not a user-facing failure.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.nodes.ports import (
    DataType,
    input_port,
)
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.ports.node_executor import (
    ExecutionContext,
    NodeResult,
)


# ---------------------------------------------------------------------------
# Definition
# ---------------------------------------------------------------------------


END_DEFINITION = NodeDefinition(
    type_id="core.end",
    version=1,
    name="End",
    category="core",
    description=(
        "Terminate the execution path. An End node has no outputs; "
        "every graph path must reach an End node to be valid."
    ),
    input_ports=(
        input_port(
            "input",
            data_type=DataType.JSON,
            required=True,
            description="Terminal data for this branch.",
        ),
    ),
    output_ports=(),
    input_schema={
        "type": "object",
        "properties": {
            "status": {
                "type": "string",
                "description": (
                    "Optional completion status recorded on the "
                    "run (e.g. 'ok', 'rejected')."
                ),
            },
        },
        "additionalProperties": True,
    },
    output_schema={
        "type": "object",
        "properties": {
            "status": {"type": "string"},
        },
    },
    ui_schema={
        "fields": [
            {
                "name": "status",
                "type": "text",
                "label": "Completion status",
                "required": False,
                "placeholder": "ok",
            },
        ],
    },
    executor_key="core.end.executor",
    capabilities=(),
    supports_retry=False,
    supports_timeout=False,
    requires_credentials=False,
)


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------


class EndExecutor:
    """Terminates a branch. Always succeeds with no selected outputs."""

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        parameters = node.parameters or {}
        status = parameters.get("status")

        output: dict = {"node_id": node.id}
        if isinstance(status, str) and status.strip():
            output["status"] = status.strip()
        else:
            output["status"] = "ok"

        return NodeResult(
            output=output,
            selected_outputs=(),
            metadata={},
        )


__all__ = ["END_DEFINITION", "EndExecutor"]
