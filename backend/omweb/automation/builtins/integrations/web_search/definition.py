# backend/omweb/automation/builtins/integrations/web_search/definition.py

"""NodeDefinition for ``web.search``."""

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


WEB_SEARCH_DEFINITION = NodeDefinition(
    type_id="web.search",
    version=1,
    name="Web Search",
    category="tools",
    description=(
        "Query a web search provider (Jina, SearXNG, Google, Yandex, "
        "Brave, ...) and return the top results as markdown. Uses "
        "the SAME provider routing and settings as the chat "
        "dispatcher, so a query in an automation behaves identically "
        "to a query in chat."
    ),
    # Capability declaration: connect ``tools`` to an agent's
    # ``tools`` port to expose ``web_search``.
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
                "The ``web_search`` tool, ready to connect to "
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
                    "{{trigger.content}})."
                ),
            },
            "max_results": {
                "type": "integer",
                "default": 5,
                "minimum": 1,
                "maximum": 20,
                "description": (
                    "Maximum number of results to return. "
                    "Bounds match the tool's canonical schema."
                ),
            },
            "search_config": {
                "type": "object",
                "additionalProperties": True,
                "description": (
                    "Optional per-node provider override. See "
                    "``SearchProviderFactory`` for the shape "
                    "(e.g. ``{\"provider\": \"yandex\"}``). When "
                    "omitted, the platform default from "
                    "``search.default_provider`` applies."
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
            "results": {
                "type": "string",
                "description": "Results as markdown text.",
            },
            "max_results": {"type": "integer"},
            "metadata": {
                "type": "object",
                "description": (
                    "Provider metadata (provider name, latency, "
                    "cost, etc.) as returned by the tool."
                ),
            },
        },
    },
    ui_schema={
        # Expose the underlying runtime tool ID so the frontend can
        # automatically add this tool to `agent.run.allowed_tools`
        # when the user connects this node to the agent's `tools` port.
         "capability_provider": True,
        "tool_id": "web_search",
        "fields": [
            {
                "name": "query",
                "type": "expression",
                "label": "Search query",
                "required": True,
                "placeholder": "Latest news about {{trigger.topic}}",
            },
            {
                "name": "max_results",
                "type": "number",
                "label": "Max results",
                "required": False,
                "placeholder": "5",
            },
            {
                "name": "search_config",
                "type": "json",
                "label": "Provider override (optional)",
                "required": False,
            },
        ],
    },
    executor_key="web.search.executor",
    capabilities=(
        NodeCapability.NETWORK,
    ),
    supports_retry=True,
    supports_timeout=True,
    requires_credentials=False,
)


__all__ = ["WEB_SEARCH_DEFINITION"]
