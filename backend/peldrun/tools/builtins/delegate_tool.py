# backend/peldrun/tools/builtins/delegate_tool.py
"""
PELDRUN Core Task Delegation Tool.
Enables autonomous primary agents to delegate complex sub-tasks
to registered specialized sub-agents with context injection, workspace scoping,
and strict resource budget propagation under Phase M3.

Execution contract
------------------
``BaseTool`` requires subclasses to implement the abstract coroutine
``_arun``. The public entrypoints (``aexecute`` / ``execute``) inherited from
``BaseTool`` perform argument validation against ``args_schema``, enforce the
tool execution policy (timeout, attempts) and convert exceptions into
structured ``ToolResult`` records.

Execution policy
----------------
A delegation spawns a full child agent run, so the default tool policy
(60 second timeout) is far too short and would cancel healthy children with
exit code 124. The policy is derived from the delegation budget instead:

* ``max_attempts = 1`` and ``retryable = False``: a retry would spawn a second
  child run and silently double the token and cost spend.
* ``timeout_seconds`` covers the worst case handled by the coordinator, i.e.
  an approval gate wait (bounded by ``budget.timeout_seconds``) followed by
  the child run itself (bounded by ``budget.timeout_seconds``), plus a margin.
  The coordinator remains the authority enforcing the real budget; this value
  is only a backstop.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional, Union
from uuid import UUID

from pydantic import BaseModel, Field

from peldrun.agents.multi.coordinator import MultiAgentCoordinator
from peldrun.agents.multi.protocol import DelegatedTask, DelegationResult
from peldrun.runtime.contract import DelegationBudget
from peldrun.tools.base import BaseTool, ToolResult
from peldrun.tools.contract import ToolExecutionPolicy

logger = logging.getLogger("peldrun.tools.builtins.delegate_tool")

# Fallback used when a budget does not expose a usable wall-clock timeout.
_DEFAULT_BUDGET_TIMEOUT_SECONDS = 300.0

# Extra headroom added on top of the worst-case coordinator duration.
_TIMEOUT_MARGIN_SECONDS = 30.0

_DEFAULT_FAILURE_MESSAGE = "Delegated subtask execution failed."


class DelegateParameters(BaseModel):
    """Parameters schema for the delegate_task tool."""
    target_agent: str = Field(
        ...,
        description="Identifier of the specialist agent to execute the sub-task (e.g., 'coder', 'researcher', 'analyst').",
    )
    instruction: str = Field(
        ...,
        description="Detailed objective, prompt, code requirements, or research directive for the specialist.",
    )
    context_data: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Optional contextual parameters or shared data to inject into child agent execution.",
    )
    # Optional difficulty tier for smart routing. The coordinator uses
    # this ONLY when the run policy enables smart routing AND the
    # specialist has a matching `tiers` entry; otherwise it is ignored.
    model_tier: Optional[str] = Field(
        default=None,
        description="Optional difficulty tier: 'economy', 'balanced' or 'premium'.",
    )
    # Optional explicit model for this delegation. The coordinator
    # accepts it ONLY when the (provider_id, model_id) pair already
    # appears in the operator's run policy (see PolicyModelRouter's
    # `candidates()` override gate) — the lead cannot invent a provider
    # that happens to be in the vault but was never authorized for
    # delegation.
    model_override: Optional[Dict[str, str]] = Field(
        default=None,
        description="Optional model reference {provider_id, model_id}.",
    )


class DelegateTool(BaseTool):
    """Tool enabling multi-agent delegation of sub-tasks."""

    name: str = "delegate_task"
    description: str = (
        "Delegate a specialized sub-task to an expert sub-agent "
        "(e.g., 'coder', 'researcher', 'analyst') and receive verified findings."
    )
    # ``BaseTool.to_openai_schema`` and ``BaseTool._validate_arguments`` read
    # ``args_schema`` only. Without it the model is advertised an empty
    # parameter schema and arguments are never validated.
    args_schema = DelegateParameters
    # Kept for backward compatibility with code that reads the raw dict.
    parameters: Dict[str, Any] = DelegateParameters.model_json_schema()

    def __init__(
        self,
        coordinator: MultiAgentCoordinator,
        parent_run_id: Union[UUID, str],
        root_run_id: Optional[Union[UUID, str]] = None,
        delegation_depth: int = 0,
        budget: Optional[DelegationBudget] = None,
        workspace_root: Optional[str] = None,
    ) -> None:
        resolved_budget = budget or DelegationBudget()
        super().__init__(
            workspace_root=workspace_root,
            execution_policy=self._build_execution_policy(resolved_budget),
        )
        self.coordinator = coordinator
        self.parent_run_id = parent_run_id
        self.root_run_id = root_run_id or parent_run_id
        self.delegation_depth = delegation_depth
        self.budget = resolved_budget

    @staticmethod
    def _build_execution_policy(budget: Any) -> ToolExecutionPolicy:
        """Derive a single-attempt policy whose timeout covers the delegation budget."""
        raw_timeout = getattr(budget, "timeout_seconds", None)
        try:
            budget_timeout = float(raw_timeout) if raw_timeout else _DEFAULT_BUDGET_TIMEOUT_SECONDS
        except (TypeError, ValueError):
            budget_timeout = _DEFAULT_BUDGET_TIMEOUT_SECONDS
        if budget_timeout <= 0:
            budget_timeout = _DEFAULT_BUDGET_TIMEOUT_SECONDS

        # Worst case: approval gate wait + child run, each bounded by the budget.
        ceiling = (budget_timeout * 2.0) + _TIMEOUT_MARGIN_SECONDS
        return ToolExecutionPolicy(
            max_attempts=1,
            retryable=False,
            idempotent=False,
            side_effects=True,
            timeout_seconds=ceiling,
        )

    async def _arun(
        self,
        target_agent: str = "",
        instruction: str = "",
        context_data: Optional[Dict[str, Any]] = None,
        model_tier: Optional[str] = None,
        model_override: Optional[Dict[str, str]] = None,
        **kwargs: Any,
    ) -> ToolResult:
        """Execute task delegation to the target specialist agent with lineage and budget bounds."""
        specialist = (target_agent or "").strip()
        directive = (instruction or "").strip()
        if not specialist or not directive:
            message = "delegate_task requires a non-empty 'target_agent' and 'instruction'."
            return ToolResult(
                output=message,
                exit_code=2,
                is_error=True,
                metadata={
                    "error": message,
                    "error_code": "INVALID_DELEGATION_REQUEST",
                    "target_agent": specialist,
                },
            )

        shared_context = context_data if isinstance(context_data, dict) else {}

        # Sanitize the optional routing hints at the trust boundary. The
        # coordinator performs the authoritative validation (allowlist,
        # membership in the run policy) in ``PolicyModelRouter``; these
        # checks here only reject clearly malformed shapes so the model
        # gets a structured error instead of an obscure KeyError.
        clean_tier: Optional[str] = None
        if isinstance(model_tier, str):
            candidate = model_tier.strip().lower()
            if candidate in ("economy", "balanced", "premium"):
                clean_tier = candidate

        clean_override: Optional[Dict[str, str]] = None
        if isinstance(model_override, dict):
            pid = model_override.get("provider_id")
            mid = model_override.get("model_id")
            if isinstance(pid, str) and pid.strip() and isinstance(mid, str) and mid.strip():
                clean_override = {
                    "provider_id": pid.strip(),
                    "model_id": mid.strip(),
                }

        task = DelegatedTask(
            parent_run_id=self.parent_run_id,
            root_run_id=self.root_run_id,
            target_agent_id=specialist,
            instruction=directive,
            context_data=shared_context,
            workspace_root=self.workspace_root,
            delegation_depth=self.delegation_depth + 1,
            budget=self.budget,
            # Optional routing hints. DelegatedTask uses ``extra="allow"``
            # so both land on the model as extra fields; the coordinator
            # reads them with getattr(task, ..., None).
            model_tier=clean_tier,
            model_override=clean_override,
        )

        result = await self.coordinator.delegate(task)
        return self._to_tool_result(result, specialist)

    def _to_tool_result(self, res: DelegationResult, target_agent: str) -> ToolResult:
        """Map a coordinator ``DelegationResult`` onto the canonical ``ToolResult`` contract."""
        status_value = res.status.value if hasattr(res.status, "value") else str(res.status)
        metadata: Dict[str, Any] = {
            "child_run_id": str(res.child_run_id),
            "parent_run_id": str(res.parent_run_id or self.parent_run_id),
            "root_run_id": str(res.root_run_id or self.root_run_id),
            "target_agent": target_agent,
            "status": status_value,
            "duration_seconds": res.duration_seconds,
            "tokens_used": res.tokens_used,
            "cost_nano_usd": res.cost_nano_usd,
        }

        if res.success:
            metadata["deliverables"] = list(res.deliverables)
            metadata["artifacts_count"] = len(res.artifacts)
            return ToolResult(
                output=res.output,
                exit_code=0,
                is_error=False,
                metadata=metadata,
            )

        # ``ToolResult.error`` is a read-only property derived from ``output`` when
        # ``is_error`` is set, so the failure reason must be placed in ``output``.
        failure_reason = res.error or _DEFAULT_FAILURE_MESSAGE
        message = failure_reason
        # A child that finishes in a non-completed state reports its explanation in
        # ``output`` with no ``error``; keep it so the parent agent can act on it.
        if res.output and res.output.strip():
            message = f"{failure_reason}\n\nSpecialist output:\n{res.output}"

        metadata["error"] = failure_reason
        metadata["error_code"] = res.error_code
        return ToolResult(
            output=message,
            exit_code=1,
            is_error=True,
            metadata=metadata,
        )

    async def execute(  # type: ignore[override]
        self,
        target_agent: str = "",
        instruction: str = "",
        context_data: Optional[Dict[str, Any]] = None,
        model_tier: Optional[str] = None,
        model_override: Optional[Dict[str, str]] = None,
        **kwargs: Any,
    ) -> ToolResult:
        """
        Async alias retained for backward compatibility.

        Callers that previously awaited ``DelegateTool.execute(...)`` keep working.
        The call is routed through ``aexecute`` so validation, the execution policy
        and structured error capture still apply.
        """
        return await self.aexecute(
            target_agent=target_agent,
            instruction=instruction,
            context_data=context_data,
            model_tier=model_tier,
            model_override=model_override,
            **kwargs,
        )


__all__ = [
    "DelegateParameters",
    "DelegateTool",
]
