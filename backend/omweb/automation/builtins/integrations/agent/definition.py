# backend/omweb/automation/builtins/integrations/agent/definition.py

"""NodeDefinition for ``agent.run``."""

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


AGENT_RUN_DEFINITION = NodeDefinition(
    type_id="agent.run",
    version=1,
    name="Run Agent",
    category="ai",
    description=(
        "Run the full PELDRUN agent runtime with a given prompt, "
        "model, workspace, and tool allowlist. Unlike ai.task "
        "(single LLM call), agent.run can inspect files, call "
        "tools in a loop, and produce multiple deliverables. "
        "Output is a structured dict with the agent's final text, "
        "the list of files it created, and token/cost diagnostics."
    ),
    input_ports=(
        input_port(
            "input",
            data_type=DataType.JSON,
            required=False,
            description=(
                "Optional upstream data. Available for template "
                "substitution in prompt and system_prompt."
            ),
        ),
    ),
    output_ports=(
        output_port(
            "success",
            data_type=DataType.JSON,
            description=(
                "Agent succeeded. Contains output, deliverables, "
                "and diagnostic fields."
            ),
        ),
        output_port(
            "error",
            data_type=DataType.JSON,
            description=(
                "Agent failed or was cancelled. Contains a "
                "structured error and any partial output."
            ),
        ),
    ),
    input_schema={
        "type": "object",
        "properties": {
            "prompt": {
                "type": "string",
                "description": (
                    "User task (supports templates like "
                    "{{trigger.text}})."
                ),
            },
            "system_prompt": {
                "type": "string",
                "description": (
                    "Override the default agent system prompt. "
                    "Supports templates."
                ),
            },
            "model": {
                "type": "object",
                "properties": {
                    "provider_id": {"type": "string"},
                    "model_id": {"type": "string"},
                    "connection_id": {"type": "string"},
                },
                "description": (
                    "Optional per-node model override. Supports "
                    "templates on each field."
                ),
            },
            "allowed_tools": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Tool ids the agent may use. Empty means "
                    "terminate + file_saver only. Use "
                    "['__all__'] to expose every enabled tool."
                ),
            },
            "max_steps": {
                "type": "integer",
                "default": 30,
                "minimum": 1,
                "maximum": 100,
            },
            "temperature": {
                "type": "number",
                "default": 0.2,
                "minimum": 0.0,
                "maximum": 2.0,
            },
            "timeout_seconds": {
                "type": "number",
                "default": 600.0,
                "minimum": 1.0,
            },
            "workspace_root": {
                "type": "string",
                "description": (
                    "Absolute path where the agent reads/writes. "
                    "Defaults to a per-run directory under "
                    "storage/automation_workspaces/{run_id}."
                ),
            },
            "project_rules": {
                "type": "string",
                "description": (
                    "Free-form rules injected as a separate "
                    "prompt block (e.g. from "
                    "project_context.get_instructions)."
                ),
            },
        },
        "required": ["prompt"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {
            "output": {"type": "string"},
            "deliverables": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "size_bytes": {"type": "integer"},
                        "mime_type": {"type": ["string", "null"]},
                    },
                },
            },
            "steps": {"type": "integer"},
            "tokens": {
                "type": "object",
                "properties": {
                    "input": {"type": ["integer", "null"]},
                    "output": {"type": ["integer", "null"]},
                },
            },
            "cost_nano_usd": {"type": ["integer", "null"]},
            "duration_ms": {"type": ["integer", "null"]},
        },
    },
    ui_schema={
        "fields": [
            {
                "name": "prompt",
                "type": "expression",
                "label": "Task prompt",
                "required": True,
                "placeholder": "Summarize {{trigger.text}} and save to report.md",
            },
            {
                "name": "system_prompt",
                "type": "expression",
                "label": "System prompt override",
                "required": False,
            },
            {
                "name": "model",
                "type": "model_selector",
                "label": "Model override (optional)",
                "required": False,
            },
            {
                "name": "allowed_tools",
                "type": "array",
                "label": "Allowed tools",
                "required": False,
            },
            {
                "name": "max_steps",
                "type": "number",
                "label": "Max steps",
                "required": False,
                "placeholder": "30",
            },
        ],
    },
    executor_key="agent.run.executor",
    capabilities=(
        NodeCapability.AI_CALL,
        NodeCapability.NETWORK,
        NodeCapability.FILE_IO,
        NodeCapability.LONG_RUNNING,
    ),
    supports_retry=True,
    supports_timeout=True,
    requires_credentials=True,
    credential_refs=(),
    allowed_providers=None,
)


__all__ = ["AGENT_RUN_DEFINITION"]
