# backend/omweb/automation/builtins/integrations/memory_read/executor.py

"""Executor for ``memory.read``.

Reads from ``services.memory_source`` (the ``MemoryAdapter`` the
composition root wires per-run). The adapter already handles
graceful degradation: it returns ``[]`` on any failure, so this
node sees an empty list rather than an exception. Only truly
unexpected errors (missing service, missing project scope) are
routed to the ``error`` port.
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
from omweb.automation.shared.errors import ExecutionError


_MAX_LIMIT_HARD_CAP = 50


class MemoryReadExecutor:
    """Return memory entries for the project scope."""

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        if context.services is None:
            raise ExecutionError(
                f"Node {node.id!r} (memory.read) requires "
                f"ExecutionServices.",
                extra={
                    "reason": "missing_services",
                    "node_id": node.id,
                },
            )

        project_id = getattr(context.services, "project_id", None)
        if not isinstance(project_id, str) or not project_id.strip():
            raise ExecutionError(
                f"Node {node.id!r} (memory.read) requires a "
                f"project-scoped automation. Memory is stored "
                f"per-project, so a global run has no scope to "
                f"query.",
                extra={
                    "reason": "project_scope_required",
                    "node_id": node.id,
                },
            )
        project_id = project_id.strip()

        try:
            memory_source = context.services.require_memory_source()
        except Exception as exc:
            raise ExecutionError(
                f"Node {node.id!r} (memory.read) requires a "
                f"MemorySource. Ensure the composition root "
                f"wired ExecutionServices.memory_source "
                f"(memory subsystem must be initialized).",
                extra={
                    "reason": "missing_memory_source",
                    "node_id": node.id,
                },
            ) from exc

        params = node.parameters or {}

        raw_query = params.get("query", "")
        if not isinstance(raw_query, str):
            raw_query = str(raw_query)
        query = substitute(raw_query, context.data_context).strip()

        try:
            limit = int(params.get("limit", 5))
        except (TypeError, ValueError):
            limit = 5
        limit = max(1, min(_MAX_LIMIT_HARD_CAP, limit))

        raw_user = params.get("user_id")
        user_id: str | None = None
        if isinstance(raw_user, str) and raw_user.strip():
            resolved = substitute(
                raw_user, context.data_context
            )
            if isinstance(resolved, str) and resolved.strip():
                user_id = resolved.strip()

        if not query:
            return NodeResult(
                output={
                    "query": "",
                    "entries": [],
                    "count": 0,
                },
                selected_outputs=("success",),
                metadata={"reason": "empty_query"},
            )

        try:
            entries = await memory_source.retrieve(
                project_id=project_id,
                query=query,
                run_id=context.run_id,
                user_id=user_id,
                limit=limit,
            )
        except Exception as exc:
            return NodeResult(
                output={
                    "code": "memory_read_failed",
                    "message": str(exc),
                    "type": type(exc).__name__,
                },
                selected_outputs=("error",),
                metadata={"reason": "retrieve_exception"},
            )

        entries_payload: list[dict[str, Any]] = []
        for e in entries:
            entries_payload.append(
                {
                    "memory_id": e.memory_id,
                    "content": e.content,
                    "memory_type": e.memory_type,
                    "scope_type": e.scope_type,
                    "scope_id": e.scope_id,
                    "importance": e.importance,
                    "is_pinned": e.is_pinned,
                    "created_at": e.created_at,
                    "last_used_at": e.last_used_at,
                }
            )

        return NodeResult(
            output={
                "query": query,
                "entries": entries_payload,
                "count": len(entries_payload),
            },
            selected_outputs=("success",),
            metadata={"project_id": project_id},
        )


__all__ = ["MemoryReadExecutor"]
