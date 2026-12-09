# backend/omweb/automation/builtins/integrations/knowledge_search/executor.py

"""Executor for ``knowledge.search``.

Calls ``ExecutionServices.knowledge_source.search(...)`` and
returns the chunks as a JSON-serializable dict. Uses the SAME
``KnowledgeSearchPort`` the future HTTP endpoint will use, so
ranking and Arabic normalization are identical across surfaces.

Design notes
------------

1. **Project scope is required.**

   ``require_project_scope()`` and ``require_knowledge_source()``
   both fail with clear ``ExecutionError`` messages when:
     * the automation is global (``project_id is None``) — the
       platform has no global knowledge index by design (§C4);
     * the composition root did not wire a
       ``knowledge_source`` (defensive — should never happen for
       project runs after this change).

   The executor does NOT catch these exceptions. They propagate
   to ``GraphExecutor`` and are routed through the standard
   node-failure path (error edges apply, retry per policy).

2. **Empty query is a no-op success.**

   When the query resolves to an empty string, the executor
   returns ``{"query": "", "chunks": [], "count": 0}`` on the
   SUCCESS port. This is different from ``web.search`` (which
   returns on the error port) because "nothing to search for"
   is a legitimate outcome for a knowledge node — it does not
   mean the node is misconfigured.

3. **Score is exposed, not interpreted.**

   The FTS5 BM25 score is passed through verbatim (lower =
   better). The node does not threshold, re-rank, or filter.
   Callers that need "top 3 above a threshold" can do that in
   a downstream ``core.condition`` or ``core.transform``.

4. **Chunks are pre-formatted as dicts.**

   The output is JSON-safe (no dataclass instances), so the
   graph runtime can serialize it without a custom encoder.
   The dict shape is stable: ``chunk_id, file_id, file_name,
   text, score``.
"""

from __future__ import annotations

from typing import Any

from omweb.automation.application.workflows.template import substitute
from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.ports.node_executor import (
    ExecutionContext,
    NodeResult,
)


_MAX_LIMIT_HARD_CAP = 100


class KnowledgeSearchExecutor:
    """Search the project's indexed knowledge base."""

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        # ── 1. Require services ──────────────────────────────────
        if context.services is None:
            raise _execution_error(
                node_id=node.id,
                reason="missing_services",
                message=(
                    "knowledge.search requires ExecutionServices, "
                    "but none was provided."
                ),
            )

        # Project scope check FIRST — gives the clearest error
        # for the most likely misuse (running this node in a
        # global automation).
        project_id = _require_project_scope(context, node.id)

        # Then the port itself.
        try:
            knowledge_source = context.services.require_knowledge_source()
        except Exception as exc:
            raise _execution_error(
                node_id=node.id,
                reason="missing_knowledge_source",
                message=(
                    "knowledge.search requires a KnowledgeSource "
                    "service, but none is available in the "
                    "execution context."
                ),
            ) from exc

        # ── 2. Read + substitute parameters ──────────────────────
        params = node.parameters or {}
        ctx = context.data_context

        raw_query = params.get("query", "")
        if not isinstance(raw_query, str):
            raw_query = str(raw_query)
        query = substitute(raw_query, ctx).strip()

        try:
            limit = int(params.get("limit", 10))
        except (TypeError, ValueError):
            limit = 10
        limit = max(1, min(_MAX_LIMIT_HARD_CAP, limit))

        if not query:
            return NodeResult(
                output={
                    "query": "",
                    "chunks": [],
                    "count": 0,
                },
                selected_outputs=("success",),
                metadata={"reason": "empty_query"},
            )

        # ── 3. Execute the search ────────────────────────────────
        try:
            hits = await knowledge_source.search(
                project_id=project_id,
                query=query,
                limit=limit,
            )
        except Exception as exc:
            # Infrastructure-level failure (DB down, FTS
            # corruption). Route through the node's error port
            # so error handlers apply.
            return NodeResult(
                output={
                    "code": "knowledge_search_failed",
                    "message": str(exc),
                    "type": type(exc).__name__,
                },
                selected_outputs=("error",),
                metadata={"reason": "search_exception"},
            )

        # ── 4. Format output ─────────────────────────────────────
        chunks_payload: list[dict[str, Any]] = [
            {
                "chunk_id": h.chunk_id,
                "file_id": h.file_id,
                "file_name": h.file_name,
                "text": h.text,
                "score": float(h.score),
            }
            for h in hits
        ]
        return NodeResult(
            output={
                "query": query,
                "chunks": chunks_payload,
                "count": len(chunks_payload),
            },
            selected_outputs=("success",),
            metadata={"project_id": project_id},
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _require_project_scope(
    context: ExecutionContext, node_id: str
) -> str:
    """Return ``context.services.project_id`` or raise a clear error.

    Kept as a helper so the executor body stays linear. The
    error message names the actual cause (global scope) so
    operators see what to fix.
    """
    project_id = getattr(context.services, "project_id", None)
    if not isinstance(project_id, str) or not project_id.strip():
        raise _execution_error(
            node_id=node_id,
            reason="project_scope_required",
            message=(
                "knowledge.search is only available for "
                "project-scoped automations. This run belongs to "
                "a global automation, which has no knowledge "
                "index. Move the automation to a project, or use "
                "web.search instead."
            ),
        )
    return project_id.strip()


def _execution_error(
    *, node_id: str, reason: str, message: str
):
    """Build a consistent ``ExecutionError`` for this node."""
    from omweb.automation.shared.errors import ExecutionError

    return ExecutionError(
        message,
        extra={
            "reason": reason,
            "node_id": node_id,
        },
    )


__all__ = ["KnowledgeSearchExecutor"]
