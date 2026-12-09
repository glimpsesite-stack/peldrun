# backend/omweb/automation/builtins/integrations/mcp_provider/definition.py

"""NodeDefinition for ``mcp.provider``."""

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


MCP_PROVIDER_DEFINITION = NodeDefinition(
    type_id="mcp.provider",
    version=1,
    name="MCP Provider",
    category="tools",
    description=(
        "Emits a list of MCP server IDs. Wire the ``mcp`` output "
        "to ``agent.run.mcp`` to expose the tools of those servers "
        "to the agent. Each server's discovered tools are resolved "
        "at execution time (the server must be active)."
    ),
    input_ports=(
        input_port(
            "input",
            data_type=DataType.JSON,
            required=False,
            description=(
                "Optional upstream data. Available for template "
                "substitution in ``server_ids``."
            ),
        ),
    ),
    output_ports=(
        output_port(
            "mcp",
            data_type=DataType.ARRAY,
            description="List of MCP server IDs.",
        ),
    ),
    input_schema={
        "type": "object",
        "properties": {
            "server_ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "MCP server IDs (must be active in Setup → MCP)."
                ),
            },
        },
        "required": ["server_ids"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "array",
        "items": {"type": "string"},
    },
    ui_schema={
        "fields": [
            {
                "name": "server_ids",
                "type": "array",
                "label": "MCP server IDs",
                "required": True,
            },
        ],
    },
    executor_key="mcp.provider.executor",
    capabilities=(),
    supports_retry=False,
    supports_timeout=False,
    requires_credentials=False,
)


__all__ = ["MCP_PROVIDER_DEFINITION"]
