# backend/omweb/automation/builtins/integrations/ai/definition.py

"""NodeDefinition for ``ai.task``."""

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


AI_TASK_DEFINITION = NodeDefinition(
    type_id="ai.task",
    version=1,
    name="AI Task",
    category="ai",
    description=(
        "Execute a structured LLM generation. Sends a system "
        "prompt + user prompt to a language model and returns the "
        "model's response parsed against the declared output "
        "schema. If 'model' is omitted, the automation's default "
        "model is used."
    ),
    input_ports=(
        input_port(
            "input",
            data_type=DataType.JSON,
            required=False,
            description=(
                "Optional upstream data. Available for template "
                "substitution in prompts."
            ),
        ),
    ),
    output_ports=(
        output_port(
            "success",
            data_type=DataType.JSON,
            description="Parsed model response matching output_schema.",
        ),
        output_port(
            "error",
            data_type=DataType.JSON,
            description=(
                "Provider error, schema violation, or missing "
                "ModelGateway service."
            ),
        ),
    ),
    input_schema={
        "type": "object",
        "properties": {
            "system_prompt": {
                "type": "string",
                "default": "",
                "description": "System prompt (supports templates).",
            },
            "user_prompt": {
                "type": "string",
                "description": "User message (supports templates).",
            },
            "output_schema": {
                "type": "object",
                "default": {"type": "object"},
                "description": "JSON Schema the response must satisfy. properties:reply:type:string,required:reply,type:object",
            },
            "max_output_tokens": {
                "type": "integer",
                "default": 2000,
                "minimum": 1,
                "maximum": 32000,
            },
            "model": {
                "type": "object",
                "properties": {
                    "provider_id": {"type": "string"},
                    "model_id": {"type": "string"},
                    "connection_id": {"type": "string"},
                },
                "description": "Optional per-node model override.",
            },
        },
        "required": ["user_prompt"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "description": "The parsed response from the model.",
    },
    ui_schema={
        "fields": [
            {
                "name": "system_prompt",
                "type": "expression",
                "label": "System prompt",
                "required": False,
            },
            {
                "name": "user_prompt",
                "type": "expression",
                "label": "User prompt",
                "required": True,
                "placeholder": "Summarize this: {{trigger.text}}",
            },
            {
                "name": "output_schema",
                "type": "json",
                "label": "Output schema",
                "required": False,
            },
            {
                "name": "max_output_tokens",
                "type": "number",
                "label": "Max tokens",
                "required": False,
                "placeholder": "2000",
            },
            {
                "name": "model",
                "type": "model_selector",
                "label": "Model override (optional)",
                "required": False,
            },
        ],
    },
    executor_key="ai.task.executor",
    capabilities=(
        NodeCapability.AI_CALL,
        NodeCapability.NETWORK,
    ),
    supports_retry=True,
    supports_timeout=True,
    requires_credentials=False,
    # P1-4: ai.task may use ANY registered provider. When a
    # specific workflow wants to constrain the choice (e.g.,
    # "this summarization node must use lmstudio only"), the
    # ``allowed_providers`` field on a node INSTANCE can be set
    # by the graph compiler from a future "policy" section.
    # Today, ``None`` means "no restriction".
    allowed_providers=None,
)


__all__ = ["AI_TASK_DEFINITION"]
