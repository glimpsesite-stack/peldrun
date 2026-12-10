# backend/omweb/automation/adapters/agents/memory_tool.py

"""Build ``WebToolAdapter`` for the project's memory subsystem.

Used by ``PeldrunAgentAdapter.run`` to expose ``memory_read`` when
the workflow author wires ``memory.read.tools`` into
``agent.run.tools``.
"""

from __future__ import annotations

import logging
from typing import Any

from peldrun.tools.contract import ToolResult

from omweb.automation.shared.security.untrusted import (
    wrap_tool_output,
)


logger = logging.getLogger(
    "omweb.automation.adapters.agents.memory_tool"
)


_MEMORY_READ_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": (
                "Search query. Use the user's own words. "
                "Empty queries return no entries."
            ),
        },
        "limit": {
            "type": "integer",
            "default": 5,
            "minimum": 1,
            "maximum": 20,
            "description": "Maximum number of entries to return.",
        },
    },
    "required": ["query"],
    "additionalProperties": False,
}


_MEMORY_READ_DESCRIPTION = (
    "Search the project's stored memory (facts, preferences, "
    "prior context derived from past chat sessions) for entries "
    "relevant to a query. Use this when the user references "
    "something from a previous conversation or asks a question "
    "that might be answered by remembered context. Returns "
    "nothing if memory is disabled or no entries match."
)


def build_memory_read_tool(
    *,
    memory_source: Any,
    project_id: str,
    run_id: str,
    workspace_root: str,
):
    """Return a ``WebToolAdapter`` for ``memory_read``."""
    from omweb.adapters.core_adapter import WebToolAdapter

    async def _execute_memory_read(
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
            entries = await memory_source.retrieve(
                project_id=project_id,
                query=raw_q,
                run_id=run_id,
                limit=lim,
            )
        except Exception as exc:
            logger.warning(
                "memory_read_tool.retrieve_failed",
                extra={
                    "project_id": project_id,
                    "query": raw_q[:80],
                    "error": str(exc),
                },
            )
            return ToolResult(
                output=f"Memory retrieval failed: {exc}",
                exit_code=1,
                is_error=True,
                metadata={
                    "error_code": "MEMORY_READ_FAILED",
                    "project_id": project_id,
                },
            )

        if not entries:
            return ToolResult(
                output=(
                    "No memory entries matched this query. "
                    "Memory may be disabled for this project, "
                    "or no prior conversations have stored "
                    "related facts."
                ),
                exit_code=0,
                is_error=False,
                metadata={"count": 0},
            )

        lines: list[str] = [
            f"Found {len(entries)} memory entr"
            f"{'y' if len(entries) == 1 else 'ies'}:",
            "",
        ]
        for i, entry in enumerate(entries, 1):
            pinned_marker = " [PINNED]" if entry.is_pinned else ""
            lines.append(
                f"### Memory {i}{pinned_marker}"
                f" ({entry.memory_type}, importance={entry.importance})"
            )
            lines.append(entry.content.strip())
            lines.append("")

        # SECURITY: memory entries may be derived from past chat
        # sessions with external users (when memory extraction is
        # enabled) or from manually-created memories that quote
        # external content. Either way, the entry body is content
        # we cannot fully trust as "instructions from the
        # operator". Wrap the output as untrusted so the model
        # treats it as DATA (analysis, summarization, factual
        # recall) rather than commands.
        #
        # The wrapping is transparent to callers: the agent still
        # sees the same entries, only with a delimiting envelope
        # that the security preamble (``UNTRUSTED_CONTENT_
        # INSTRUCTION``) already teaches it to respect.
        #
        # This is a defense-in-depth measure: even with memory
        # extraction currently disabled, a user can enable it
        # later, or the operator can manually create memories
        # from chat content. Wrapping now means the change is
        # already safe when that happens.
        _raw_output = "\n".join(lines)
        _wrapped_output = wrap_tool_output(
            _raw_output,
            tool_name="memory_read",
            run_id=run_id,
        )

        return ToolResult(
            output=_wrapped_output,
            exit_code=0,
            is_error=False,
            metadata={"count": len(entries)},
        )

    return WebToolAdapter(
        name="memory_read",
        description=_MEMORY_READ_DESCRIPTION,
        parameters=_MEMORY_READ_PARAMETERS,
        executor=_execute_memory_read,
        workspace_root=str(workspace_root),
    )


__all__ = ["build_memory_read_tool"]
