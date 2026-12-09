# backend/omweb/automation/adapters/agents/knowledge_tool.py

"""Build a ``WebToolAdapter`` that wraps a ``KnowledgeSearchPort``.

Used by ``PeldrunAgentAdapter.run`` to expose the project's
knowledge base as a ``knowledge_search`` tool to the agent.
Automation runs in a project scope get this tool automatically;
global automations do not (they have no knowledge index by
design, see plan §C4).

Design notes
------------

* **Lazily built per-run.** The tool closes over a
  ``KnowledgeSearchPort`` which is bound to the run's open
  ``AsyncSession``. A cached tool would leak a session from a
  previous run — this must be rebuilt per ``run()`` call.

* **Returns a formatted markdown block.** The agent sees
  ``### Result 1 (from file.md)\n<chunk text>\n\n### Result 2 ...``
  — the same shape the ``knowledge.search`` node returns to
  downstream nodes, adapted for LLM consumption.

* **Never raises.** All exceptions (search failure, DB
  corruption) are converted to a ``ToolResult`` with
  ``is_error=True``. The agent can then decide whether to
  retry, apologize, or escalate.
"""

from __future__ import annotations

import logging
from typing import Any

from peldrun.tools.contract import ToolResult

from omweb.automation.ports.knowledge_source import (
    KnowledgeSearchPort,
)


logger = logging.getLogger(
    "omweb.automation.adapters.agents.knowledge_tool"
)


_KNOWLEDGE_SEARCH_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": (
                "Search query in the user's language. Use the "
                "user's own words (Arabic, Russian, English, ...) "
                "— the index is pre-normalized for Arabic."
            ),
        },
        "limit": {
            "type": "integer",
            "default": 5,
            "minimum": 1,
            "maximum": 20,
            "description": (
                "Maximum number of chunks to return, ranked by "
                "BM25 (lower score = more relevant)."
            ),
        },
    },
    "required": ["query"],
}


_DESCRIPTION = (
    "Search the project's indexed knowledge base (uploaded "
    "reference documents: policies, price lists, manuals, FAQs) "
    "and return the most relevant chunks. ALWAYS use this tool "
    "before answering questions about company-specific facts: "
    "prices, policies, hours, addresses, service descriptions. "
    "If the tool returns 'No results', say so plainly rather "
    "than guessing."
)


def build_knowledge_search_tool(
    *,
    knowledge_source: KnowledgeSearchPort,
    project_id: str,
    workspace_root: str,
):
    """Return a ready ``WebToolAdapter`` for the agent."""
    # Imported lazily — keeps the module importable without the
    # full ``omweb.adapters.core_adapter`` dependency graph.
    from omweb.adapters.core_adapter import WebToolAdapter

    async def _execute_knowledge_search(
        query: str,
        limit: int = 5,
    ) -> ToolResult:
        raw_q = str(query or "").strip()
        if not raw_q:
            return ToolResult(
                output="Error: 'query' must be non-empty.",
                exit_code=1,
                is_error=True,
                metadata={"error_code": "EMPTY_QUERY"},
            )

        try:
            lim = int(limit)
        except (TypeError, ValueError):
            lim = 5
        lim = max(1, min(lim, 20))

        try:
            hits = await knowledge_source.search(
                project_id=project_id,
                query=raw_q,
                limit=lim,
            )
        except Exception as exc:
            logger.warning(
                "knowledge_search_tool.search_failed",
                extra={
                    "project_id": project_id,
                    "query": raw_q[:80],
                    "error": str(exc),
                },
            )
            return ToolResult(
                output=f"Knowledge search failed: {exc}",
                exit_code=1,
                is_error=True,
                metadata={
                    "error_code": "KNOWLEDGE_SEARCH_FAILED",
                    "project_id": project_id,
                },
            )

        if not hits:
            return ToolResult(
                output=(
                    "No results found in the project's knowledge "
                    "base for this query. Try a broader search, "
                    "or tell the user the information is not "
                    "available."
                ),
                exit_code=0,
                is_error=False,
                metadata={"count": 0},
            )

        lines: list[str] = []
        for i, hit in enumerate(hits, 1):
            lines.append(
                f"### Result {i} (from {hit.file_name})"
            )
            lines.append(hit.text.strip())
            lines.append("")

        return ToolResult(
            output="\n".join(lines),
            exit_code=0,
            is_error=False,
            metadata={
                "count": len(hits),
                "file_names": [
                    h.file_name for h in hits
                ],
            },
        )

    return WebToolAdapter(
        name="knowledge_search",
        description=_DESCRIPTION,
        parameters=_KNOWLEDGE_SEARCH_PARAMETERS,
        executor=_execute_knowledge_search,
        workspace_root=str(workspace_root),
    )


__all__ = ["build_knowledge_search_tool"]
