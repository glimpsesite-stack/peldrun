# backend/omweb/automation/builtins/integrations/tasks_list/definition.py

"""NodeDefinition for ``tasks.list``."""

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


TASKS_LIST_DEFINITION = NodeDefinition(
    type_id="tasks.list",
    version=1,
    name="List Tasks",
    category="project tools",
    description=(
        "Provides the ``tasks_list`` capability. Wire its "
        "``tools`` output to an agent's ``tools`` input to let "
        "the agent query the project's tasks."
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
                "The ``tasks_list`` tool, ready to connect to "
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
        "tool_id": "tasks_list",  # <-- تمت إضافة هذا السطر
        "fields": [],             # <-- تم إفراغ الحقول
    },
    executor_key="tasks.list.executor",
    capabilities=(),
    supports_retry=True,
    supports_timeout=True,
    requires_credentials=False,
)


__all__ = ["TASKS_LIST_DEFINITION"]
