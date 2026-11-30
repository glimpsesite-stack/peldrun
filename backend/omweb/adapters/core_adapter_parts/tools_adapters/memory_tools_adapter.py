# backend/omweb/adapters/core_adapter_parts/tools_adapters/memory_tools_adapter.py
"""
Memory Tools Adapter for PELDRUN Web-to-Core Layer.

Bridges the Web-layer ``memory_save`` and ``memory_search`` tools to
the canonical peldrun-core ``MemorySaveTool`` and ``MemorySearchTool``.

Design notes
------------

1. **Runtime service resolution, not factory-time binding.**
   Both memory tools require a ``MemoryPort`` and ``MemorySettings``
   at construction time, which are exposed by the process-wide
   ``MemoryService`` singleton. Adapter discovery runs at module
   import time -- before FastAPI's lifespan hook calls
   ``initialize_memory_service()`` -- so the adapter resolves the
   service LAZILY on every tool invocation. A settings reload or
   service restart between calls is observed automatically; no
   adapter rebuild is required.

2. **Scope identifiers are runtime-injected.**
   ``chat_id``, ``project_id``, and ``user_id`` are captured from
   the factory context (declared via ``AdapterSpec.requires_context``)
   and passed to the tool as defaults. They are deliberately NOT
   part of the tool manifest parameters: allowing the LLM to supply
   them would let a prompt-injected agent read or write memory in a
   foreign chat or project. The tool itself still accepts an explicit
   ``scope_type`` + ``scope_id`` pair from the LLM -- that is a
   deliberate escape hatch for the UI's "save to user memory" flow,
   and it is validated by the tool.

3. **Structured failures, never exceptions.**
   The memory subsystem is an enhancement; a failed memory operation
   must not abort the agent run. Every failure path -- service not
   initialized, tool raised, tool returned an error dict -- becomes
   a ``ToolResult`` with ``is_error=True`` and a stable
   ``metadata["error_code"]`` so the agent runtime can branch without
   parsing free-form text.

4. **Two tools, one module.**
   Both tools share the same construction pattern (fetch service,
   build tool, call ``execute``, serialize result). Co-locating them
   keeps that pattern in one place. The module exports
   ``ADAPTER_SPECS`` (plural) following the ``file_ops_adapter.py``
   precedent; ``executors.py`` supports both the singular and plural
   export forms.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Awaitable, Callable, Dict, List, Optional

from peldrun.memory.tools.builtins.memory_save import MemorySaveTool
from peldrun.memory.tools.builtins.memory_search import MemorySearchTool
from peldrun.tools.contract import ToolResult

from ._contract import AdapterSpec


logger = logging.getLogger("omweb.adapters.tools_adapters.memory_tools")


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

_SERVICE_UNAVAILABLE_OUTPUT = (
    "Memory subsystem is not initialized on this server. The memory "
    "tool cannot run until the FastAPI lifespan hook has called "
    "initialize_memory_service()."
)


def _resolve_memory_service() -> Optional[Any]:
    """
    Return the process-wide ``MemoryService``, or ``None`` when the
    service has not been initialized.

    The import is deferred so this module can be discovered at import
    time even before ``omweb.memory`` has been imported by the FastAPI
    lifespan hook. ``get_memory_service()`` raises ``RuntimeError`` on
    an uninitialized service; we translate that to ``None`` so the
    caller can emit a uniform structured error.
    """
    try:
        from omweb.memory import get_memory_service
    except Exception as exc:  # pragma: no cover - import must succeed
        logger.warning(
            "Memory adapter: failed to import omweb.memory: %s", exc
        )
        return None
    try:
        return get_memory_service()
    except RuntimeError:
        return None


def _service_unavailable_result(tool_name: str) -> ToolResult:
    """Structured error for the 'service not initialized' case."""
    return ToolResult(
        output=_SERVICE_UNAVAILABLE_OUTPUT,
        exit_code=1,
        is_error=True,
        metadata={
            "error_code": "MEMORY_SERVICE_UNAVAILABLE",
            "tool": tool_name,
        },
    )


def _serialize_result(
    raw: Dict[str, Any],
    tool_name: str,
) -> ToolResult:
    """
    Convert the memory tool's structured dict into a canonical
    ``ToolResult``.

    The memory tools already return a well-formed dict with a
    ``status`` field:

      * ``status="error"``  -> ``is_error=True``; the tool's ``code``
        is preserved in ``metadata["error_code"]``.
      * any other status    -> success. ``created``, ``skipped``,
        ``superseded``, ``reactivated`` for save; ``ok`` for search
        (including the ``count=0`` case, which is a valid success).

    The dict is JSON-serialized so the LLM receives a stable,
    parseable payload that preserves nested fields like ``results``
    and ``formatted``.
    """
    is_err = raw.get("status") == "error"

    metadata: Dict[str, Any] = {
        "tool": tool_name,
        "status": raw.get("status"),
    }
    if is_err:
        metadata["error_code"] = raw.get("code") or "MEMORY_TOOL_ERROR"
        metadata["error"] = raw.get("error", "")

    try:
        output = json.dumps(raw, ensure_ascii=False, default=str)
    except Exception:
        # The known tool schema is JSON-safe; this is a defensive
        # fallback for hypothetical future fields.
        output = str(raw)

    return ToolResult(
        output=output,
        exit_code=1 if is_err else 0,
        is_error=is_err,
        metadata=metadata,
    )


# ---------------------------------------------------------------------------
# Context normalization helpers
# ---------------------------------------------------------------------------

_SENTINEL_PROJECT_IDS = frozenset(
    {"default_project", "default", "none", "null"}
)
_PROJECT_PATH_PATTERN = re.compile(
    r"projects[/\\](proj_[A-Za-z0-9_]+)[/\\]workspace"
)


def _resolve_effective_project_id(
    incoming: Optional[str],
    workspace_dir: Any,
) -> Optional[str]:
    """
    Resolve the real project id from the incoming runtime context.

    The upstream runtime can pass the ``'default_project'`` sentinel
    even when the active chat belongs to a real project (identifiable
    by its workspace path ``<root>/projects/<pid>/workspace``).
    Passing the sentinel through to the core tool causes saves to
    silently land in chat scope -- the caller's intent (a
    project-scoped entry) is lost.

    Resolution order:

      1. A real project id in ``incoming`` is returned unchanged.
      2. When ``incoming`` is a sentinel or empty, extract the project
         id from the workspace path if it matches the project layout.
      3. Otherwise, return ``None`` (no real project; the tool falls
         back to chat scope, which is the correct behavior for a
         project-less conversation).
    """
    if (
        incoming
        and isinstance(incoming, str)
        and incoming.strip()
        and incoming.strip().lower() not in _SENTINEL_PROJECT_IDS
    ):
        return incoming.strip()
    if workspace_dir is None:
        return None
    try:
        normalized = str(workspace_dir).replace("\\", "/")
    except Exception:
        return None
    match = _PROJECT_PATH_PATTERN.search(normalized)
    if match:
        return match.group(1)
    return None


def _normalize_user_scope_id(
    scope_type: Optional[str],
    scope_id: Optional[str],
) -> Optional[str]:
    """
    Normalize the LLM-supplied ``scope_id`` for user scope.

    The Manifest documents user scope as ``user:default``. The LLM
    occasionally guesses ``scope_id='user'`` instead, creating a
    phantom ``user:user`` scope that no other code reads. Coerce
    that single well-known mis-prediction back to ``'default'``.

    Any other value is passed through unchanged so callers retain
    the escape hatch for explicit scope selection.
    """
    if (
        scope_type == "user"
        and isinstance(scope_id, str)
        and scope_id.strip().lower() == "user"
    ):
        return "default"
    return scope_id


# ---------------------------------------------------------------------------
# Memory Save -- write a single entry
# ---------------------------------------------------------------------------

def create_memory_save_executor(
    workspace_dir: Any = None,
    *,
    chat_id: Optional[str] = None,
    project_id: Optional[str] = None,
    run_id: Optional[str] = None,
    **kwargs: Any,
) -> Callable[..., Awaitable[ToolResult]]:
    """
    Create an async executor for ``memory_save``.

    The executor resolves the ``MemoryService`` on every call so a
    settings reload or service restart is observed without rebuilding
    the adapter. ``chat_id`` and ``project_id`` are captured from the
    factory context and used as defaults when the LLM does not supply
    an explicit scope (``scope_type`` + ``scope_id``).

    ``project_id`` may arrive as the ``'default_project'`` sentinel
    even for chats that belong to a real project. The executor
    resolves the real project id from ``workspace_dir`` before
    invoking the tool so project memory behaves as the caller
    intended.
    """

    async def _execute_memory_save(
        content: str,
        memory_type: str = "semantic",
        importance: int = 50,
        tags: Optional[List[str]] = None,
        scope_type: Optional[str] = None,
        scope_id: Optional[str] = None,
        **call_kwargs: Any,
    ) -> ToolResult:
        service = _resolve_memory_service()
        if service is None:
            return _service_unavailable_result("memory_save")

        effective_project = _resolve_effective_project_id(
            project_id, workspace_dir
        )
        effective_scope_id = _normalize_user_scope_id(
            scope_type, scope_id
        )

        try:
            tool = MemorySaveTool(
                port=service.provider,
                settings=service.settings,
            )
            raw = await tool.execute(
                content=content,
                memory_type=memory_type,
                importance=int(importance),
                tags=list(tags) if tags else None,
                scope_type=scope_type,
                scope_id=effective_scope_id,
                chat_id=chat_id,
                project_id=effective_project,
            )
            return _serialize_result(raw, "memory_save")
        except Exception as exc:
            logger.exception(
                "memory_save executor raised "
                "(scope_type=%r, scope_id=%r, project=%r): %s",
                scope_type,
                effective_scope_id,
                effective_project,
                exc,
            )
            return ToolResult(
                output=f"Memory Save Error: {exc}",
                exit_code=1,
                is_error=True,
                metadata={
                    "error_code": "MEMORY_SAVE_EXCEPTION",
                    "tool": "memory_save",
                    "error": str(exc),
                },
            )

    return _execute_memory_save


# ---------------------------------------------------------------------------
# Memory Search -- retrieve entries matching a query
# ---------------------------------------------------------------------------

def create_memory_search_executor(
    workspace_dir: Any = None,
    *,
    chat_id: Optional[str] = None,
    project_id: Optional[str] = None,
    user_id: Optional[str] = None,
    run_id: Optional[str] = None,
    **kwargs: Any,
) -> Callable[..., Awaitable[ToolResult]]:
    """
    Create an async executor for ``memory_search``.

    Scope identifiers are captured from the factory context and used
    as defaults. If the LLM supplies an explicit ``scope_type`` +
    ``scope_id`` pair, the tool's resolver gives them priority (see
    ``MemorySearchTool._resolve_scope_refs``); otherwise the tool
    builds the multi-scope set from ``chat_id`` / ``project_id`` /
    ``user_id``.

    ``project_id`` is resolved from ``workspace_dir`` when the runtime
    passes the ``'default_project'`` sentinel, matching the
    ``memory_save`` behavior so both tools see the same project
    context.
    """

    async def _execute_memory_search(
        query: str,
        limit: Optional[int] = None,
        scope_type: Optional[str] = None,
        scope_id: Optional[str] = None,
        **call_kwargs: Any,
    ) -> ToolResult:
        service = _resolve_memory_service()
        if service is None:
            return _service_unavailable_result("memory_search")

        effective_project = _resolve_effective_project_id(
            project_id, workspace_dir
        )
        effective_scope_id = _normalize_user_scope_id(
            scope_type, scope_id
        )

        try:
            tool = MemorySearchTool(
                port=service.provider,
                settings=service.settings,
            )
            raw = await tool.execute(
                query=query,
                limit=limit,
                scope_type=scope_type,
                scope_id=effective_scope_id,
                chat_id=chat_id,
                project_id=effective_project,
                user_id=user_id,
            )
            return _serialize_result(raw, "memory_search")
        except Exception as exc:
            logger.exception(
                "memory_search executor raised (query=%r, project=%r): %s",
                (query or "")[:60],
                effective_project,
                exc,
            )
            return ToolResult(
                output=f"Memory Search Error: {exc}",
                exit_code=1,
                is_error=True,
                metadata={
                    "error_code": "MEMORY_SEARCH_EXCEPTION",
                    "tool": "memory_search",
                    "error": str(exc),
                },
            )

    return _execute_memory_search


# ---------------------------------------------------------------------------
# Adapter declarations -- multi-spec module
# ---------------------------------------------------------------------------
#
# Both tools share the same construction and serialization pattern and
# the same runtime service resolution. This module therefore exports
# ``ADAPTER_SPECS`` (plural), one entry per tool, following the
# ``file_ops_adapter.py`` precedent.
#
# ``requires_context`` declares the runtime-context keys the factories
# accept. Scope identifiers (``chat_id``, ``project_id``, ``user_id``)
# are injected by the runtime and are NEVER exposed to the LLM in the
# tool manifest. ``run_id`` is accepted defensively so a caller that
# supplies it does not crash the factory; it is currently unused.

ADAPTER_SPECS: List[AdapterSpec] = [
    AdapterSpec(
        tool_names=("memory_save",),
        factory=create_memory_save_executor,
        requires_context=frozenset(
            {"chat_id", "project_id", "run_id"}
        ),
    ),
    AdapterSpec(
        tool_names=("memory_search",),
        factory=create_memory_search_executor,
        requires_context=frozenset(
            {"chat_id", "project_id", "user_id", "run_id"}
        ),
    ),
]


__all__ = [
    "create_memory_save_executor",
    "create_memory_search_executor",
    "ADAPTER_SPECS",
]
