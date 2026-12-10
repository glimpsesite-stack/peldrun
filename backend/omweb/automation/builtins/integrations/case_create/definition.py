# backend/omweb/automation/builtins/integrations/case_create/definition.py

"""NodeDefinition for ``case.create`` (capability provider).

Mirrors the ``tasks.list`` design: this node does NOT create a
case itself. It declares "I provide the ``case_create`` tool"
via its ``tools`` output port, and the workflow author wires
that output to ``agent.run.tools``. The agent then decides,
per conversation, whether a case is worth creating.

Why a capability provider instead of an action node:
  * No token cost when not wired. An action node would run on
    every workflow execution; a capability provider costs
    nothing unless the operator explicitly connects it.
  * The agent decides. A trivial "hi" does not need a case; a
    real complaint does. Encoding that judgement in the LLM is
    exactly what agent tools are for.
  * Composable. The same tool can be wired to multiple agents
    in the same workflow.
"""

from __future__ import annotations

from omweb.automation.domain.nodes.definition import (
    NodeCapability,
    NodeDefinition,
)
from omweb.automation.domain.nodes.ports import (
    DataType,
    input_port,
    output_port,
)


CASE_CREATE_DEFINITION = NodeDefinition(
    type_id="case.create",
    version=1,
    name="Create Case (capability)",
    category="support tools",
    description=(
        "Provides the ``case_create`` agent tool. Wire its "
        "``tools`` output to an agent's ``tools`` input to let "
        "the agent create (or reuse) a support case for the "
        "current conversation when it judges it worthwhile. "
        "The node itself does NOT create a case -- it only "
        "exposes the tool."
    ),
    input_ports=(
        input_port(
            "input",
            data_type=DataType.JSON,
            required=False,
            description=(
                "Unused — capability providers have no input."
            ),
        ),
    ),
    output_ports=(
        output_port(
            "tools",
            data_type=DataType.ARRAY,
            description=(
                "The ``case_create`` tool, ready to connect to "
                "an agent's ``tools`` input port."
            ),
        ),
    ),
    input_schema={
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {
            "tools": {
                "type": "array",
                "items": {"type": "string"},
            },
        },
    },
    ui_schema={
        "capability_provider": True,
        "tool_id": "case_create",
        "fields": [],
    },
    executor_key="case.create.executor",
    capabilities=(),
    supports_retry=True,
    supports_timeout=True,
    requires_credentials=False,
)


__all__ = ["CASE_CREATE_DEFINITION"]
