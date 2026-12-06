# backend/omweb/automation/builtins/core/transform.py

"""Core Transform node — reshape data with template substitution.

The transform node receives an input payload and produces an output
mapping where each value may contain ``{{path}}`` template
placeholders resolved against the run's data context.

Example
-------
Parameters::

    {
      "mapping": {
        "user_name": "{{trigger.first_name}}",
        "user_email": "{{trigger.email}}",
        "summary": "New request from {{trigger.first_name}} ({{trigger.email}})",
        "metadata": {
          "source": "webhook",
          "received_at": "{{trigger.received_at}}"
        }
      }
    }

If the run's initial payload contains ``first_name="Alice"`` and
``email="a@example.com"``, the output becomes::

    {
      "user_name": "Alice",
      "user_email": "a@example.com",
      "summary": "New request from Alice (a@example.com)",
      "metadata": {
        "source": "webhook",
        "received_at": "<the timestamp from trigger>"
      }
    }

Substitution rules
------------------
Follows ``application.workflows.template.substitute``:

* String: placeholders replaced; unknown paths preserved.
* Dict:  each value substituted independently (keys untouched).
* List:  each element substituted independently.
* Other: returned unchanged.

Missing references leave the placeholder intact so the error is
visible in the step output rather than silently dropped.

Design notes
------------
* The ``mapping`` parameter is the ONLY configuration. This keeps
  the node declarative — no imperative code, no loops, no
  conditionals. Users who need richer logic chain multiple
  ``core.condition`` nodes.
* Transform NEVER fails on unresolved references. An empty or
  invalid mapping produces ``{}`` with a diagnostic in metadata;
  the run continues. Error routing to a downstream "error" branch
  is the user's responsibility (usually via ``core.condition``).
* Output shape is ALWAYS a dict. If ``mapping`` is not a dict at
  runtime (misconfiguration that bypassed schema validation), the
  output is ``{}`` and metadata records the reason.
"""

from __future__ import annotations

from typing import Any

from omweb.automation.application.workflows.template import substitute
from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.nodes.ports import (
    DataType,
    input_port,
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


TRANSFORM_DEFINITION = NodeDefinition(
    type_id="core.transform",
    version=1,
    name="Transform",
    category="core",
    description=(
        "Reshape the incoming data using a mapping. Each mapping "
        "value may contain {{path}} placeholders resolved against "
        "the run context."
    ),
    input_ports=(
        input_port(
            "input",
            data_type=DataType.JSON,
            required=True,
            description="Data from the upstream node.",
        ),
    ),
    output_ports=(
        output_port(
            "main",
            data_type=DataType.JSON,
            description="The resolved mapping.",
        ),
    ),
    input_schema={
        "type": "object",
        "properties": {
            "mapping": {
                "type": "object",
                "description": (
                    "Key-value mapping. Values may contain "
                    "'{{path}}' placeholders."
                ),
                "additionalProperties": True,
            },
        },
        "required": ["mapping"],
    },
    output_schema={
        "type": "object",
        "description": "The mapping with all placeholders resolved.",
        "additionalProperties": True,
    },
    ui_schema={
        "fields": [
            {
                "name": "mapping",
                "type": "json",
                "label": "Mapping",
                "required": True,
                "description": (
                    "JSON object. Values may reference "
                    "{{trigger.field}} or {{node_id.field}}."
                ),
            },
        ],
    },
    executor_key="core.transform.executor",
    capabilities=(),
    supports_retry=True,
    supports_timeout=True,
    requires_credentials=False,
)


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------


class TransformExecutor:
    """Resolve ``{{path}}`` placeholders in a mapping."""

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        raw_mapping = node.parameters.get("mapping")

        if raw_mapping is None:
            # Missing mapping is a benign empty transform. Not an
            # error — validation at publish time catches this before
            # a real run ever reaches the executor. At runtime we
            # degrade to an empty output.
            return NodeResult(
                output={},
                selected_outputs=("main",),
                metadata={"reason": "no_mapping"},
            )

        if not isinstance(raw_mapping, dict):
            return NodeResult(
                output={},
                selected_outputs=("main",),
                metadata={
                    "reason": "invalid_mapping",
                    "expected": "dict",
                    "got": type(raw_mapping).__name__,
                },
            )

        resolved = substitute(raw_mapping, context.data_context)
        # substitute() preserves dict shape, but we guard anyway in
        # case future template logic changes.
        output: dict[str, Any] = (
            resolved if isinstance(resolved, dict) else {}
        )

        return NodeResult(
            output=output,
            selected_outputs=("main",),
            metadata={},
        )


__all__ = ["TRANSFORM_DEFINITION", "TransformExecutor"]
