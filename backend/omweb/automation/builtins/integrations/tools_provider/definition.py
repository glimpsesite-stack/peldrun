# backend/omweb/automation/builtins/integrations/tools_provider/definition.py

"""NodeDefinition for ``tools.provider``."""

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


TOOLS_PROVIDER_DEFINITION = NodeDefinition(
    type_id="tools.provider",
    version=1,
    name="Tools Provider",
    category="tools",
    description=(
        "Emits a list of tool IDs. Wire the ``tools`` output to "
        "``agent.run.tools`` to expose exactly those tools to the "
        "agent. Use ``__all__`` inside the list to expand to every "
        "enabled tool on the platform."
    ),
    input_ports=(
        input_port(
            "input",
            data_type=DataType.JSON,
            required=False,
            description=(
                "Optional upstream data. Available for template "
                "substitution in the ``tool_ids`` list."
            ),
        ),
    ),
    output_ports=(
        output_port(
            "tools",
            data_type=DataType.ARRAY,
            description="List of tool IDs.",
        ),
    ),
    input_schema={
        "type": "object",
        "properties": {
            "tool_ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Tool IDs. Use ['__all__'] to expand to every "
                    "enabled tool."
                ),
            },
        },
        "required": ["tool_ids"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "array",
        "items": {"type": "string"},
    },
    ui_schema={
        "fields": [
            {
                "name": "tool_ids",
                "type": "array",
                "label": "Tool IDs",
                "required": True,
            },
        ],
    },
    executor_key="tools.provider.executor",
    capabilities=(),
    supports_retry=False,
    supports_timeout=False,
    requires_credentials=False,
)


__all__ = ["TOOLS_PROVIDER_DEFINITION"]
