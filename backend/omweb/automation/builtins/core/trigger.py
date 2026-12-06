# backend/omweb/automation/builtins/core/trigger.py

"""Core Trigger node — the graph's entry point.

Every workflow graph MUST declare exactly one trigger node.
Validation rejects graphs with zero or multiple triggers
(``graph_validation._check_trigger``).

The trigger has NO input ports — it receives its data from OUTSIDE
the graph:

  * Manual run:  ``{"manual": true, "user_id": "..."}``
  * Webhook:     ``{"method": "POST", "body": {...}, "headers": {...}}``
  * Schedule:    ``{"scheduled_for": "2026-12-06T10:00:00Z", "cron": "..."}``
  * Event:       ``{"event_id": "...", "payload": {...}}``

At execution time the trigger's ``output`` is a COPY of the run's
initial data (``context.data_context["trigger"]``). Downstream nodes
reference it via either alias:

    {{trigger.<field>}}        — semantic alias
    {{trigger_1.<field>}}      — node-id form

Both produce the same value. The semantic alias is preferred for
readability; the node-id form works because the runtime treats
every node uniformly.

Design notes
------------
* ``category="trigger"`` is load-bearing: ``GraphCompiler`` and
  ``validate_graph`` use it to find the entry node.
* The node does NOT distinguish between trigger sources — payload
  shape is the user's responsibility. Connector-specific triggers
  (``telegram.on_message``, ``email.on_receive``, ...) will extend
  this pattern in a later phase, not subclass it.
* No side effects — the trigger just echoes its input.
"""

from __future__ import annotations

from typing import Any

from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.nodes.ports import (
    DataType,
    output_port,
)
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.ports.node_executor import (
    ExecutionContext,
    NodeResult,
)


# ---------------------------------------------------------------------------
# Definition
# ---------------------------------------------------------------------------


TRIGGER_DEFINITION = NodeDefinition(
    type_id="core.trigger.start",
    version=1,
    name="Start",
    category="trigger",
    description=(
        "Entry point of the workflow. Receives the initial payload "
        "and forwards it to the downstream nodes."
    ),
    # Triggers have no input ports — they receive data from outside
    # the graph. ``validate_ports`` permits this only for
    # ``category="trigger"``.
    input_ports=(),
    output_ports=(
        output_port(
            "main",
            data_type=DataType.JSON,
            description="The run's initial payload.",
        ),
    ),
    input_schema={
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "description": (
            "The run's initial payload, passed through unchanged."
        ),
        "additionalProperties": True,
    },
    ui_schema={
        "fields": [],
    },
    executor_key="core.trigger.start.executor",
    capabilities=(),
    supports_retry=False,
    supports_timeout=False,
    requires_credentials=False,
)


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------


class TriggerExecutor:
    """Echo the run's initial payload as the trigger's output."""

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        raw = context.data_context.get("trigger")
        # Defensive copy so downstream mutation (via transform) does
        # not affect the canonical trigger payload.
        output: dict[str, Any] = dict(raw) if isinstance(raw, dict) else {}
        return NodeResult(
            output=output,
            selected_outputs=("main",),
            metadata={},
        )


__all__ = ["TRIGGER_DEFINITION", "TriggerExecutor"]
