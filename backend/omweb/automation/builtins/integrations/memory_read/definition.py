# backend/omweb/automation/builtins/integrations/memory_read/definition.py

"""NodeDefinition for ``memory.read``."""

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


MEMORY_READ_DEFINITION = NodeDefinition(
    type_id="memory.read",
    version=1,
    name="Read Memory",
    category="project tools",
    description=(
        "Retrieve memory entries from the project's memory "
        "subsystem (chat-derived facts, preferences, prior "
        "context). Read-only — writing memory is a separate "
        "future phase behind the Policy Broker. When memory "
        "extraction is disabled on this installation, this node "
        "returns an empty list — the run proceeds normally."
    ),
    # Capability declaration: connect ``tools`` to an agent's
    # ``tools`` port to expose ``memory_read``.
    input_ports=(
        input_port(
            "input",
            data_type=DataType.JSON,
            required=False,
            description="Unused — capability providers have no input.",
        ),
    ),
    output_ports=(
        output_port(
            "tools",
            data_type=DataType.ARRAY,
            description=(
                "The ``memory_read`` tool, ready to connect to "
                "an agent's ``tools`` input port."
            ),
        ),
    ),
    input_schema={
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": (
                    "Search query (supports templates like "
                    "{{trigger.content}}). Empty queries return "
                    "no entries."
                ),
            },
            "limit": {
                "type": "integer",
                "default": 5,
                "minimum": 1,
                "maximum": 50,
                "description": "Maximum entries to return.",
            },
            "user_id": {
                "type": "string",
                "description": (
                    "Optional user scope. When omitted, the "
                    "memory subsystem uses its default "
                    "``user:default`` scope (single-user "
                    "deployments)."
                ),
            },
        },
        "required": ["query"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "entries": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "memory_id": {"type": "string"},
                        "content": {"type": "string"},
                        "memory_type": {"type": "string"},
                        "scope_type": {"type": "string"},
                        "scope_id": {"type": "string"},
                        "importance": {"type": "integer"},
                        "is_pinned": {"type": "boolean"},
                        "created_at": {"type": "string"},
                        "last_used_at": {
                            "type": ["string", "null"]
                        },
                    },
                },
            },
            "count": {"type": "integer"},
        },
    },
    ui_schema={
        "capability_provider": True,
        "fields": [
            {
                "name": "query",
                "type": "expression",
                "label": "Search query",
                "required": True,
                "placeholder": "{{trigger.content}}",
            },
            {
                "name": "limit",
                "type": "number",
                "label": "Max entries",
                "required": False,
                "placeholder": "5",
            },
        ],
    },
    executor_key="memory.read.executor",
    capabilities=(),
    supports_retry=True,
    supports_timeout=True,
    requires_credentials=False,
)


__all__ = ["MEMORY_READ_DEFINITION"]
