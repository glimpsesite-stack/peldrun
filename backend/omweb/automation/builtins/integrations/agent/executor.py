# backend/omweb/automation/builtins/integrations/agent/executor.py

"""Executor for ``agent.run``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from omweb.automation.application.workflows.template import substitute
from omweb.automation.builtins.integrations.agent.definition import (
    AGENT_RUN_DEFINITION,
)
from omweb.automation.domain.automation.entity import ModelSelection
from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.ports.agent_run import AgentRunRequest
from omweb.automation.ports.node_executor import (
    ExecutionContext,
    NodeResult,
)
from omweb.automation.shared.errors import ExecutionError


def _coerce_model_selection(
    raw: Any, *, data_context: dict[str, Any] | None = None
) -> ModelSelection | None:
    """Same shape as ``ai.executor._coerce_model_selection`` (P1-4)."""
    if raw is None:
        return None
    if isinstance(raw, ModelSelection):
        return raw
    if not isinstance(raw, dict):
        return None

    def _resolve(value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        if data_context is not None:
            value = substitute(value, data_context)
            if not isinstance(value, str):
                value = str(value)
        stripped = value.strip()
        if "{{" in stripped:
            return None
        return stripped or None

    provider_id = _resolve(raw.get("provider_id"))
    model_id = _resolve(raw.get("model_id"))
    if not provider_id or not model_id:
        return None
    connection_id = _resolve(raw.get("connection_id"))
    return ModelSelection(
        provider_id=provider_id,
        model_id=model_id,
        connection_id=connection_id,
    )


class AgentRunExecutor:
    """Invoke the PELDRUN agent runtime via ``AgentRunPort``."""

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        # 1. Services.
        if context.services is None:
            raise ExecutionError(
                f"Node {node.id!r} (agent.run) requires "
                f"ExecutionServices, but none was provided.",
                extra={
                    "reason": "missing_services",
                    "node_id": node.id,
                },
            )
        runner = getattr(context.services, "agent_runner", None)
        if runner is None:
            raise ExecutionError(
                f"Node {node.id!r} (agent.run) requires an "
                f"AgentRunPort service, but none is available. "
                f"Ensure the composition root wired "
                f"ExecutionServices.agent_runner.",
                extra={
                    "reason": "missing_agent_runner",
                    "node_id": node.id,
                },
            )

        # 2. Read parameters.
        params = node.parameters or {}
        ctx = context.data_context

        raw_prompt = params.get("prompt")
        if not isinstance(raw_prompt, str) or not raw_prompt.strip():
            raise ExecutionError(
                f"Node {node.id!r}: 'prompt' is required.",
                extra={
                    "reason": "missing_prompt",
                    "node_id": node.id,
                },
            )
        prompt = substitute(raw_prompt, ctx)

        raw_system = params.get("system_prompt")
        system_prompt: str | None = None
        if isinstance(raw_system, str) and raw_system.strip():
            system_prompt = substitute(raw_system, ctx)

        # 3. Model resolution: node > services default.
        node_model = _coerce_model_selection(
            params.get("model"), data_context=ctx
        )
        if node_model is None:
            node_model = _coerce_model_selection(
                getattr(context.services, "default_model", None)
            )
        if node_model is None:
            raise ExecutionError(
                f"Node {node.id!r} (agent.run) has no model. Set "
                f"parameters.model OR ensure the automation has a "
                f"default model.",
                extra={
                    "reason": "no_model",
                    "node_id": node.id,
                },
            )

        # 4. Workspace: param override, else per-run default.
        raw_ws = params.get("workspace_root")
        if isinstance(raw_ws, str) and raw_ws.strip():
            workspace_root = substitute(raw_ws, ctx)
        else:
            # Default: <storage>/automation_workspaces/<run_id>
            from omweb.config import STORAGE_ROOT

            workspace_root = str(
                Path(STORAGE_ROOT)
                / "automation_workspaces"
                / context.run_id
            )
        Path(workspace_root).mkdir(parents=True, exist_ok=True)

        # 5. Tool allowlist.
        raw_tools = params.get("allowed_tools") or []
        allowed_tools: tuple[str, ...] = ()
        if isinstance(raw_tools, (list, tuple)):
            # "__all__" sentinel expands to every enabled tool
            # (callers use it when they want full access).
            normalized: list[str] = []
            for t in raw_tools:
                if not isinstance(t, str):
                    continue
                if t == "__all__":
                    try:
                        from omweb.tools.registry import (
                            tool_registry as _reg,
                        )
                        for entry in _reg.list_tools():
                            tid = entry.get("id")
                            if (
                                tid
                                and entry.get("is_enabled", True)
                                and entry.get("enabled", True)
                                is not False
                                and tid not in normalized
                            ):
                                normalized.append(tid)
                    except Exception:
                        pass
                    continue
                if t not in normalized:
                    normalized.append(t)
            allowed_tools = tuple(normalized)

        # 6. Numeric params.
        try:
            max_steps = int(params.get("max_steps", 30))
        except (TypeError, ValueError):
            max_steps = 30
        try:
            temperature = float(params.get("temperature", 0.2))
        except (TypeError, ValueError):
            temperature = 0.2
        try:
            timeout_seconds = float(
                params.get("timeout_seconds", 600)
            )
        except (TypeError, ValueError):
            timeout_seconds = 600.0

        raw_project_rules = params.get("project_rules")
        project_rules: str | None = None
        if isinstance(raw_project_rules, str) and raw_project_rules.strip():
            project_rules = substitute(raw_project_rules, ctx)

        # 7. Build request.
        request = AgentRunRequest(
            run_id=context.run_id,
            prompt=prompt,
            model_selection=node_model,
            workspace_root=workspace_root,
            project_id=getattr(context.services, "project_id", None),
            system_prompt=system_prompt,
            allowed_tools=allowed_tools,
            max_steps=max_steps,
            temperature=temperature,
            timeout_seconds=timeout_seconds,
            project_rules=project_rules,
        )

        # 8. Execute.
        result = await runner.run(request)

        # 9. Route by status.
        if result.status == "failed":
            return NodeResult(
                output={
                    "error": result.error
                    or {
                        "code": "agent_failed",
                        "message": "Agent failed without a reason.",
                    },
                    "output": result.output,
                    "deliverables": [
                        {
                            "path": d.path,
                            "size_bytes": d.size_bytes,
                            "mime_type": d.mime_type,
                        }
                        for d in result.deliverables
                    ],
                    "steps": result.total_steps,
                },
                selected_outputs=("error",),
                metadata={
                    "reason": "agent_failed",
                    "steps": result.total_steps,
                },
            )

        if result.status == "cancelled":
            return NodeResult(
                output={
                    "error": {
                        "code": "agent_cancelled",
                        "message": "Agent was cancelled.",
                    },
                    "output": result.output,
                    "deliverables": [],
                    "steps": result.total_steps,
                },
                selected_outputs=("error",),
                metadata={"reason": "agent_cancelled"},
            )

        # Success.
        return NodeResult(
            output={
                "output": result.output,
                "deliverables": [
                    {
                        "path": d.path,
                        "size_bytes": d.size_bytes,
                        "mime_type": d.mime_type,
                    }
                    for d in result.deliverables
                ],
                "steps": result.total_steps,
                "tokens": {
                    "input": result.input_tokens,
                    "output": result.output_tokens,
                },
                "cost_nano_usd": result.cost_nano_usd,
                "duration_ms": result.duration_ms,
            },
            selected_outputs=("success",),
            metadata={
                "provider": request.model_selection.provider_id,
                "model": request.model_selection.model_id,
            },
        )


__all__ = ["AgentRunExecutor"]
