# backend/omweb/adapters/core_adapter_parts/tools_adapters/delegate_task_adapter.py
"""
Delegation Guard Adapter for PELDRUN Web-to-Core Layer.

``delegate_task`` is a Core-native tool: ``CoreRuntimeExecutor`` builds the
real ``DelegateTool`` per run because it needs a live
``MultiAgentCoordinator`` (parent run id, lineage, budget, event emitter)
that does not exist at adapter-discovery time. This adapter therefore
NEVER performs a delegation itself.

Purpose of this module:

  1. Declare ``delegate_task`` in the ``AdapterRegistry`` so that
     ``resolve_tool_runtime("delegate_task", ...)`` yields a well-formed
     tool (name, schema, executor) instead of an adapter whose executor is
     ``None`` and fails with an opaque "tool not found".
  2. Act as a fail-safe: if the tool is ever invoked through the Web path
     (non-lead agent, nested child run, delegation disabled), it returns a
     structured, non-raising error that the model can read and recover from.

Collision warning:
  The engine MUST NOT inject this adapter into ``custom_tools`` for a run in
  which the Core has already registered the native ``DelegateTool``.
  ``ToolCollection.add_tool`` rejects a second tool with the same name.
  The engine skips ``delegate_task`` for such runs, exactly as it does for
  the other Core built-ins (``terminate``, ``file_saver``).

Served tool names:
  * ``delegate_task``

Factory signature:
  ``create_delegate_task_executor(workspace_dir=None, *, run_id=None,
  settings=None, **kwargs)`` returns an async callable
  ``(target_agent, instruction, context_data=None, **kwargs) -> ToolResult``.
"""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable, Dict, Optional

from peldrun.tools.contract import ToolResult

from ._contract import AdapterSpec
from ._helpers import WorkspacePathType

logger = logging.getLogger("omweb.adapters.tools_adapters.delegate_task")


# ---------------------------------------------------------------------------
# Stable error codes
# ---------------------------------------------------------------------------

ERR_DELEGATION_UNAVAILABLE = "DELEGATION_UNAVAILABLE"
ERR_INVALID_DELEGATION_ARGS = "INVALID_DELEGATION_ARGS"


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def create_delegate_task_executor(
    workspace_dir: WorkspacePathType = None,
    *,
    run_id: Optional[str] = None,
    settings: Optional[Dict[str, Any]] = None,
    **kwargs: Any,
) -> Callable[..., Awaitable[ToolResult]]:
    """
    Create the fail-safe executor for ``delegate_task``.

    ``workspace_dir`` is accepted for factory-signature compatibility and is
    intentionally unused: this executor never touches the filesystem.
    ``run_id`` is captured only to make the error payload traceable.
    ``settings`` is accepted to honor the adapter contract; it is not used.
    """
    bound_run_id = str(run_id) if run_id else None

    async def _execute_delegate_task(
        target_agent: str = "",
        instruction: str = "",
        context_data: Optional[Dict[str, Any]] = None,
        **call_kwargs: Any,
    ) -> ToolResult:
        target = (target_agent or "").strip()
        directive = (instruction or "").strip()

        # Validate arguments first so the model gets the most actionable error.
        if not target or not directive:
            return ToolResult(
                output=(
                    "Delegation Error: both 'target_agent' and 'instruction' "
                    "are required and must be non-empty."
                ),
                exit_code=1,
                is_error=True,
                metadata={
                    "error_code": ERR_INVALID_DELEGATION_ARGS,
                    "tool": "delegate_task",
                    "run_id": bound_run_id,
                },
            )

        logger.warning(
            "delegate_task reached the Web guard adapter (run_id=%s, "
            "target=%r). Delegation is only available to the Team Lead "
            "agent at depth 0 through the Core-native tool.",
            bound_run_id,
            target,
        )
        return ToolResult(
            output=(
                "Delegation Error: delegation is not available in this "
                "context. It is restricted to the Team Lead agent and cannot "
                "be used from a delegated sub-agent or when delegation is "
                "disabled. Complete the task yourself with the tools you "
                "have."
            ),
            exit_code=1,
            is_error=True,
            metadata={
                "error_code": ERR_DELEGATION_UNAVAILABLE,
                "tool": "delegate_task",
                "target_agent": target,
                "run_id": bound_run_id,
            },
        )

    return _execute_delegate_task


# ---------------------------------------------------------------------------
# Adapter declaration
# ---------------------------------------------------------------------------

ADAPTER_SPEC = AdapterSpec(
    tool_names=("delegate_task",),
    factory=create_delegate_task_executor,
    requires_context=frozenset({"run_id", "settings"}),
)


__all__ = [
    "create_delegate_task_executor",
    "ADAPTER_SPEC",
    "ERR_DELEGATION_UNAVAILABLE",
    "ERR_INVALID_DELEGATION_ARGS",
]
