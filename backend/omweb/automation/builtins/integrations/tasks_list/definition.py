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
    category="tools",
    description=(
        "Return the project's tasks, optionally filtered by "
        "status. Tasks are managed in the project workspace and "
        "exposed via ``project_context.list_tasks``. Only "
        "available for project-scoped automations."
    ),
    # Capability declaration: connect ``tools`` to an agent's
    # ``tools`` port to expose ``tasks_list``.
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
        "properties": {
            "status": {
                "type": "string",
                "enum": [
                    "todo",
                    "in_progress",
                    "review",
                    "done",
                    "blocked",
                ],
                "description": (
                    "Optional status filter. Omit or pass an "
                    "empty string to return all tasks."
                ),
            },
        },
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {
            "tasks": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "title": {"type": "string"},
                        "description": {"type": ["string", "null"]},
                        "status": {"type": "string"},
                        "priority": {"type": "string"},
                        "assignee": {"type": ["string", "null"]},
                        "created_at": {"type": "string"},
                        "updated_at": {"type": "string"},
                    },
                },
            },
            "count": {"type": "integer"},
            "filter_status": {"type": ["string", "null"]},
        },
    },
    ui_schema={
        "capability_provider": True,
        "fields": [
            {
                "name": "status",
                "type": "select",
                "label": "Status filter",
                "required": False,
                "options": [
                    {"value": "", "label": "All"},
                    {"value": "todo", "label": "To Do"},
                    {"value": "in_progress", "label": "In Progress"},
                    {"value": "review", "label": "Review"},
                    {"value": "done", "label": "Done"},
                    {"value": "blocked", "label": "Blocked"},
                ],
            },
        ],
    },
    executor_key="tasks.list.executor",
    capabilities=(),
    supports_retry=True,
    supports_timeout=True,
    requires_credentials=False,
)


__all__ = ["TASKS_LIST_DEFINITION"]
