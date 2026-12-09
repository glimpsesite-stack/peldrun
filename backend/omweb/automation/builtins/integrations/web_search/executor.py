# backend/omweb/automation/builtins/integrations/web_search/executor.py

"""Executor for ``web.search``.

Resolves the platform ``web_search`` tool via
``resolve_tool_runtime`` (the same code path chat uses), invokes
its executor, and normalizes the ``ToolResult`` into a
``NodeResult``.

Design notes
------------

1. **Reuses the platform adapter, not the tool class directly.**

   ``resolve_tool_runtime`` handles three things the executor
   must NOT do itself:

     * Adapter lookup via ``AdapterRegistry`` (which is where the
       ``web_search`` factory is registered at import time).
     * ``search_config`` propagation into the factory so
       per-call provider overrides work.
     * Context propagation (``run_id``, ``job_id``, ``chat_id``)
       for run-scoped circuit breakers and usage accounting.

   Bypassing ``resolve_tool_runtime`` would silently break
   per-run isolation.

2. **No agent loop.**

   A single tool call, no LLM involvement. Latency is the tool
   call plus provider round-trip (~0.5-3s), NOT the 5-30s a
   full agent run would cost for the same query. ``agent.run``
   is the right choice when the query itself needs reasoning
   (e.g. "find the best X for Y, then summarize"). ``web.search``
   is the right choice for "give me the top N results for this
   literal query".

3. **ToolResult is a Pydantic model.**

   ``result.output`` is always a string (possibly markdown),
   ``result.is_error`` is a bool, ``result.metadata`` is a dict.
   We defensively handle dict-shaped results too, in case the
   Core contract drifts to a dataclass.

4. **Workspace is required by the API, not the tool.**

   ``WebSearchTool`` takes a ``workspace_root`` only because it
   MAY download images when ``auto_download`` is enabled. For a
   pure text search, the workspace is unused. We pass a per-run
   subdirectory under ``storage/automation_workspaces`` to match
   the ``agent.run`` convention, so downloaded images (if any)
   land in a predictable, per-run location.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from omweb.automation.application.workflows.template import substitute
from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.ports.node_executor import (
    ExecutionContext,
    NodeResult,
)
from omweb.automation.shared.errors import ExecutionError


logger = logging.getLogger(
    "omweb.automation.builtins.integrations.web_search.executor"
)


_MAX_RESULTS_HARD_CAP = 20


class WebSearchExecutor:
    """Execute a single ``web_search`` tool call per graph node."""

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        # ── 1. Require services ──────────────────────────────────
        if context.services is None:
            raise ExecutionError(
                f"Node {node.id!r} (web.search) requires "
                f"ExecutionServices, but none was provided.",
                extra={
                    "reason": "missing_services",
                    "node_id": node.id,
                },
            )
        registry = getattr(context.services, "tool_registry", None)
        if registry is None:
            raise ExecutionError(
                f"Node {node.id!r} (web.search) requires a "
                f"tool_registry, but none is available. Ensure the "
                f"composition root wired "
                f"ExecutionServices.tool_registry.",
                extra={
                    "reason": "missing_tool_registry",
                    "node_id": node.id,
                },
            )

        # ── 2. Read + substitute parameters ──────────────────────
        params = node.parameters or {}
        ctx = context.data_context

        raw_query = params.get("query")
        if not isinstance(raw_query, str) or not raw_query.strip():
            raise ExecutionError(
                f"Node {node.id!r}: 'query' is required.",
                extra={
                    "reason": "missing_query",
                    "node_id": node.id,
                },
            )
        query = substitute(raw_query, ctx).strip()
        if not query:
            return NodeResult(
                output={
                    "code": "empty_query",
                    "message": (
                        "Query resolved to an empty string after "
                        "template substitution."
                    ),
                },
                selected_outputs=("error",),
            )

        try:
            max_results = int(params.get("max_results", 5))
        except (TypeError, ValueError):
            max_results = 5
        max_results = max(
            1, min(_MAX_RESULTS_HARD_CAP, max_results)
        )

        raw_search_config = params.get("search_config")
        search_config: dict[str, Any] | None = None
        if isinstance(raw_search_config, dict) and raw_search_config:
            try:
                substituted = substitute(
                    raw_search_config, ctx
                )
                if isinstance(substituted, dict):
                    search_config = substituted
            except Exception:
                search_config = None

        # ── 3. Resolve the tool via the shared adapter ───────────
        tool_meta = registry.get_tool("web_search")
        if tool_meta is None:
            return NodeResult(
                output={
                    "code": "web_search_not_registered",
                    "message": (
                        "The web_search tool is not registered in "
                        "the platform tool registry. Check "
                        "/api/store/tools."
                    ),
                },
                selected_outputs=("error",),
            )

        # Workspace: not used by the tool for text search, but
        # required by the WebSearchTool constructor. Use a per-run
        # subdirectory under storage to keep any downloaded
        # images self-contained.
        try:
            from omweb.config import STORAGE_ROOT

            workspace_root = (
                Path(STORAGE_ROOT)
                / "automation_workspaces"
                / context.run_id
                / "web_search"
            )
            workspace_root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            # Non-fatal: fall back to the OS temp dir. Web search
            # of text does not actually touch the workspace.
            import tempfile

            workspace_root = Path(tempfile.gettempdir()) / "peldrun_web_search"
            try:
                workspace_root.mkdir(parents=True, exist_ok=True)
            except OSError:
                logger.warning(
                    "[web.search] Could not create workspace, "
                    "using %s. Reason: %s",
                    workspace_root,
                    exc,
                )

        try:
            from omweb.adapters.core_adapter import (
                resolve_tool_runtime,
            )
        except Exception as exc:
            return NodeResult(
                output={
                    "code": "adapter_unavailable",
                    "message": (
                        f"resolve_tool_runtime is unavailable: {exc}"
                    ),
                },
                selected_outputs=("error",),
            )

        try:
            adapter = resolve_tool_runtime(
                tool_id="web_search",
                tool_meta=tool_meta,
                workspace_root=workspace_root,
                registry=registry,
                run_id=context.run_id,
                job_id=context.run_id,
                search_config=search_config,
            )
        except Exception as exc:
            logger.warning(
                "[web.search] resolve_tool_runtime failed for "
                "node %s: %s",
                node.id,
                exc,
            )
            return NodeResult(
                output={
                    "code": "adapter_resolution_failed",
                    "message": str(exc),
                    "type": type(exc).__name__,
                },
                selected_outputs=("error",),
            )

        # ── 4. Invoke the tool ───────────────────────────────────
        try:
            result = await _invoke_adapter(
                adapter,
                query=query,
                max_results=max_results,
            )
        except Exception as exc:
            logger.warning(
                "[web.search] tool invocation raised for node "
                "%s: %s",
                node.id,
                exc,
            )
            return NodeResult(
                output={
                    "code": "web_search_failed",
                    "message": str(exc),
                    "type": type(exc).__name__,
                },
                selected_outputs=("error",),
            )

        output_text, is_error, metadata = _extract_result(result)

        if is_error:
            return NodeResult(
                output={
                    "code": "web_search_error",
                    "message": output_text,
                    "metadata": metadata,
                },
                selected_outputs=("error",),
            )

        return NodeResult(
            output={
                "query": query,
                "results": output_text,
                "max_results": max_results,
                "metadata": metadata,
            },
            selected_outputs=("success",),
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _invoke_adapter(
    adapter: Any, **kwargs: Any
) -> Any:
    """Invoke a ``WebToolAdapter``'s executor.

    The adapter exposes the factory-produced callable as
    ``.executor``. Some Core versions also surface ``.execute``;
    we try both to avoid a hard dependency on the attribute name.
    The underlying callable is async in every adapter we have
    seen so far, but we handle sync too.
    """
    exec_fn = getattr(adapter, "executor", None)
    if exec_fn is None:
        exec_fn = getattr(adapter, "execute", None)
    if exec_fn is None:
        raise ExecutionError(
            "Platform adapter exposes no callable executor.",
            extra={"adapter_type": type(adapter).__name__},
        )
    result = exec_fn(**kwargs)
    if hasattr(result, "__await__"):
        result = await result
    return result


def _extract_result(result: Any) -> tuple[str, bool, dict]:
    """Extract ``(output_text, is_error, metadata)`` from a ToolResult.

    Handles three shapes:
      * ``ToolResult`` Pydantic model (canonical).
      * ``dict`` with ``output`` / ``is_error`` / ``metadata`` keys.
      * Anything else — coerced to ``str`` with ``is_error=True``.

    The dict branch is defense-in-depth for a future Core version
    that swaps ``ToolResult`` for a plain dict; if it never happens
    the branch is a no-op.
    """
    if result is None:
        return ("", True, {"code": "empty_result"})

    # Pydantic shape.
    output = getattr(result, "output", None)
    is_error = getattr(result, "is_error", None)
    metadata = getattr(result, "metadata", None)

    # Dict shape.
    if output is None and isinstance(result, dict):
        output = result.get("output")
        is_error = result.get("is_error")
        metadata = result.get("metadata")

    # Final fallback.
    if output is None:
        output = str(result)
        if is_error is None:
            is_error = True

    output_text = str(output or "")
    is_error_bool = bool(is_error) if is_error is not None else False

    if not isinstance(metadata, dict):
        metadata = {}

    return (output_text, is_error_bool, metadata)


__all__ = ["WebSearchExecutor"]
