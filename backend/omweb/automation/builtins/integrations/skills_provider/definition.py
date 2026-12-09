# backend/omweb/automation/builtins/integrations/skills_provider/definition.py

"""NodeDefinition for ``skills.provider``."""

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


SKILLS_PROVIDER_DEFINITION = NodeDefinition(
    type_id="skills.provider",
    version=1,
    name="Skills Provider",
    category="tools",
    description=(
        "Emits a list of skill IDs. Wire the ``skills`` output to "
        "``agent.run.skills`` to inject those skills into the "
        "agent's system prompt. Each skill's body is loaded and "
        "presented to the model as a ``[SKILL INSTRUCTIONS]`` block."
    ),
    input_ports=(
        input_port(
            "input",
            data_type=DataType.JSON,
            required=False,
            description=(
                "Optional upstream data. Available for template "
                "substitution in ``skill_ids``."
            ),
        ),
    ),
    output_ports=(
        output_port(
            "skills",
            data_type=DataType.ARRAY,
            description="List of skill IDs.",
        ),
    ),
    input_schema={
        "type": "object",
        "properties": {
            "skill_ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Skill IDs.",
            },
        },
        "required": ["skill_ids"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "array",
        "items": {"type": "string"},
    },
    ui_schema={
        "fields": [
            {
                "name": "skill_ids",
                "type": "array",
                "label": "Skill IDs",
                "required": True,
            },
        ],
    },
    executor_key="skills.provider.executor",
    capabilities=(),
    supports_retry=False,
    supports_timeout=False,
    requires_credentials=False,
)


__all__ = ["SKILLS_PROVIDER_DEFINITION"]
