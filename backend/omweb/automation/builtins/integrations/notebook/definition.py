# backend/omweb/automation/builtins/integrations/notebook/definition.py

"""NodeDefinitions for ``notebook.list`` and ``notebook.read``."""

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


NOTEBOOK_LIST_DEFINITION = NodeDefinition(
    type_id="notebook.list",
    version=1,
    name="List Notebooks",
    category="project tools",
    description=(
        "Return every Markdown notebook in the project's "
        "``<workspace>/notebook/`` folder. Each entry carries an "
        "``is_available`` flag so a citation to a deleted "
        "notebook is surfaced as ``False`` instead of disappearing."
    ),
    # Placeholder input — hidden in the UI via capability_provider.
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
                "The ``notebook_list`` tool, ready to connect to "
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
            "notebooks": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "display_name": {"type": "string"},
                        "description": {"type": ["string", "null"]},
                        "size_bytes": {"type": "integer"},
                        "is_available": {"type": "boolean"},
                    },
                },
            },
            "count": {"type": "integer"},
        },
    },
    ui_schema={
        "capability_provider": True,
        "tool_id": "notebook_list",
        "fields": [],
    },
    executor_key="notebook.list.executor",
    capabilities=(),
    supports_retry=True,
    supports_timeout=True,
    requires_credentials=False,
)


NOTEBOOK_READ_DEFINITION = NodeDefinition(
    type_id="notebook.read",
    version=1,
    name="Read Notebook",
    category="project tools",
    description=(
        "Read the text content of one notebook file (Markdown). "
        "The ``name`` parameter must be a path relative to the "
        "project's ``notebook/`` folder, exactly as it appears in "
        "``notebook.list`` output."
    ),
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
                "The ``notebook_read`` tool, ready to connect to "
                "an agent's ``tools`` input port."
            ),
        ),
    ),
    input_schema={
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": (
                    "Optional default file name. When this node is "
                    "used as a capability (wired to agent.run.tools), "
                    "the agent supplies its own ``name`` at call time "
                    "— typically after calling ``notebook_list`` to "
                    "discover available files. Leave empty to let the "
                    "agent decide."
                ),
            },
        },
        # NOT required: the agent supplies the name via its tool
        # call. This field is only a fallback for standalone use.
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "content": {"type": "string"},
            "size_bytes": {"type": "integer"},
        },
    },
    ui_schema={
        "capability_provider": True,
        # The `name` field is deliberately omitted from the UI.
        # When wired to an agent, the agent supplies the name via
        # its own tool call (discovered via `notebook.list`). The
        # node's default `name` parameter is only relevant for
        # direct execution outside an agent context — see
        # `input_schema.name` above.
        "tool_id": "notebook_read",
        "fields": [],
    },
    executor_key="notebook.read.executor",
    capabilities=(),
    supports_retry=True,
    supports_timeout=True,
    requires_credentials=False,
)


__all__ = [
    "NOTEBOOK_LIST_DEFINITION",
    "NOTEBOOK_READ_DEFINITION",
]
