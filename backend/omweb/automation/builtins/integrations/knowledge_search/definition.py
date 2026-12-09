# backend/omweb/automation/builtins/integrations/knowledge_search/definition.py

"""NodeDefinition for ``knowledge.search``."""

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


KNOWLEDGE_SEARCH_DEFINITION = NodeDefinition(
    type_id="knowledge.search",
    version=1,
    name="Knowledge Search",
    category="project tools",
    description=(
        "Search the project's indexed knowledge base (files under "
        "<workspace>/.peldrun/knowledge/) and return the top-ranked "
        "chunks. Uses the same FTS5 index populated by "
        "KnowledgeWorker, so a file uploaded a minute ago is "
        "searchable immediately. Only available for project-scoped "
        "automations — global automations have no knowledge index."
    ),
    # Capability declaration: this node does not execute as a step.
    # Wire its ``tools`` output to ``agent.run.tools`` so the agent
    # can call ``knowledge_search`` from its tool-calling loop.
    # Placeholder input port — the backend currently requires every
    # non-trigger node to declare at least one input. `ui_schema`
    # below sets `capability_provider=True` so the frontend hides
    # this handle visually; users only see the `tools` output.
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
                "The ``knowledge_search`` tool, ready to connect "
                "to an agent's ``tools`` input port."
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
                    "no results."
                ),
            },
            "limit": {
                "type": "integer",
                "default": 10,
                "minimum": 1,
                "maximum": 100,
                "description": (
                    "Maximum number of chunks to return, ranked "
                    "by BM25 (lower score = more relevant)."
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
            "chunks": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "chunk_id": {"type": "string"},
                        "file_id": {"type": "string"},
                        "file_name": {"type": "string"},
                        "text": {"type": "string"},
                        "score": {"type": "number"},
                    },
                },
            },
            "count": {"type": "integer"},
        },
    },
    ui_schema={
        # Tells the frontend to render this node as a pure
        # capability declaration: no input handles, only the
        # `tools` output. The placeholder `input` port above is
        # never shown and never accepts an edge in the canvas.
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
                "label": "Max chunks",
                "required": False,
                "placeholder": "10",
            },
        ],
    },
    executor_key="knowledge.search.executor",
    capabilities=(),
    supports_retry=True,
    supports_timeout=True,
    requires_credentials=False,
)


__all__ = ["KNOWLEDGE_SEARCH_DEFINITION"]
