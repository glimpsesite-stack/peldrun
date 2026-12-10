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
        input_port(
            "tools",
            data_type=DataType.JSON,
            required=False,
            multiple=True,  # Allow connecting multiple tool nodes
            description=(
                "Optional upstream tool ids. Must be a SUBSET "
                "of ``parameters.allowed_tools`` -- ids not "
                "present in that ceiling are dropped with a "
                "warning. ``__all__`` is NOT honoured here "
                "(config-only)."
            ),
        ),
        input_port(
            "skills",
            data_type=DataType.JSON,
            required=False,
            multiple=True,  # Allow connecting multiple skill nodes
            description=(
                "Skill IDs to inject into the system prompt. "
                "Expects a list of strings OR a dict with key "
                "``skills``. Overrides ``parameters.skills`` when "
                "present."
            ),
        ),
        input_port(
            "mcp",
            data_type=DataType.JSON,
            required=False,
            multiple=True,  # Allow connecting multiple MCP nodes
            description=(
                "MCP server IDs to expose. Expects a list of "
                "strings OR a dict with key ``mcp_servers``. "
                "Overrides ``parameters.mcp_servers`` when present."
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
                    "CEILING of tool ids the agent may use. "
                    "This is the ONLY trusted source of tool "
                    "authorization -- the ``tools`` input "
                    "port may NARROW but never widen it. "
                    "Empty means terminate + file_saver only. "
                    "Use ['__all__'] to opt in to full "
                    "exposure (operator decision)."
                ),
            },
            "skills": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Skill ids to inject into the system prompt "
                    "(loaded as ``[SKILL INSTRUCTIONS]`` block). "
                    "Overridden by the ``skills`` input port when "
                    "connected."
                ),
            },
            "mcp_servers": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "MCP server ids whose tools should be exposed "
                    "to the agent. Discovered tools are added to "
                    "the tool list under ``mcp__<server>__<tool>``. "
                    "Overridden by the ``mcp`` input port when "
                    "connected."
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
                "label": "Allowed tools (ceiling)",
                "required": False,
                "placeholder": "web_search",
                "description": (
                    "CEILING of runtime tool ids the agent may "
                    "call. This is the trusted authorization "
                    "source -- the ``tools`` port may narrow "
                    "but never widen it. Use ['__all__'] for "
                    "full exposure (security decision)."
                ),
            },
            {
                "name": "skills",
                "type": "array",
                "label": "Skills",
                "required": False,
                "placeholder": "skill_id",
                "overridden_by_port": "skills",
                "description": (
                    "Skill ids injected into the system prompt. "
                    "Prefer wiring a Skills Provider node to the "
                    "``skills`` port for guided selection. "
                    "Overridden by that port when connected."
                ),
            },
            {
                "name": "mcp_servers",
                "type": "array",
                "label": "MCP servers",
                "required": False,
                "placeholder": "server_id",
                "overridden_by_port": "mcp",
                "description": (
                    "MCP server ids whose tools are proxied to "
                    "the agent under ``mcp__<server>__<tool>``. "
                    "Prefer wiring an MCP Provider node to the "
                    "``mcp`` port for guided selection. Overridden "
                    "by that port when connected."
                ),
            },
            {
                "name": "max_steps",
                "type": "number",
                "label": "Max steps",
                "required": False,
                "placeholder": "30",
            },
            {
                "name": "temperature",
                "type": "number",
                "label": "Temperature",
                "required": False,
                "placeholder": "0.2",
                "group": "advanced",
            },
            {
                "name": "timeout_seconds",
                "type": "number",
                "label": "Timeout (seconds)",
                "required": False,
                "placeholder": "600",
                "group": "advanced",
            },
            {
                "name": "workspace_root",
                "type": "file_selector",
                "label": "Workspace root (optional)",
                "required": False,
                "group": "advanced",
                "description": (
                    "Absolute path where the agent reads/writes. "
                    "Defaults to a per-run directory under "
                    "storage/automation_workspaces/{run_id}."
                ),
            },
            {
                "name": "project_rules",
                "type": "textarea",
                "label": "Project rules (optional)",
                "required": False,
                "group": "advanced",
                "description": (
                    "Free-form rules injected as a separate prompt "
                    "block (e.g. from "
                    "project_context.get_instructions)."
                ),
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
    # No connection slot is declared in ``credential_refs`` and no
    # entry exists in the frontend ``CREDENTIAL_SLOTS`` map. Setting
    # this flag to True would make the node permanently
    # unsatisfiable at validation time.
    requires_credentials=False,
    credential_refs=(),
    allowed_providers=None,
)


__all__ = ["AGENT_RUN_DEFINITION"]
