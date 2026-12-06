# backend/omweb/automation/builtins/integrations/ai/executor.py

"""Executor for ``ai.task``."""

from __future__ import annotations

from typing import Any

from omweb.automation.application.workflows.template import substitute
from omweb.automation.builtins.integrations.ai.definition import (
    AI_TASK_DEFINITION,
)
from omweb.automation.domain.automation.entity import ModelSelection
from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.ports.model_gateway import (
    StructuredGenerationRequest,
)
from omweb.automation.ports.node_executor import (
    ExecutionContext,
    NodeResult,
)
from omweb.automation.shared.errors import ExecutionError


def _coerce_model_selection(raw: Any) -> ModelSelection | None:
    if raw is None:
        return None
    if isinstance(raw, ModelSelection):
        return raw
    if not isinstance(raw, dict):
        return None
    provider_id = raw.get("provider_id")
    model_id = raw.get("model_id")
    if not isinstance(provider_id, str) or not provider_id.strip():
        return None
    if not isinstance(model_id, str) or not model_id.strip():
        return None
    connection_id = raw.get("connection_id")
    return ModelSelection(
        provider_id=provider_id.strip(),
        model_id=model_id.strip(),
        connection_id=(
            connection_id.strip()
            if isinstance(connection_id, str) and connection_id.strip()
            else None
        ),
    )


class AiTaskExecutor:
    """Execute a structured LLM generation via the ModelGateway."""

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        if context.services is None:
            raise ExecutionError(
                f"Node {node.id!r} (ai.task) requires "
                f"ExecutionServices with a ModelGateway, but none "
                f"was provided.",
                extra={
                    "reason": "missing_services",
                    "node_id": node.id,
                },
            )

        gateway = context.services.model_gateway
        if gateway is None:
            raise ExecutionError(
                f"Node {node.id!r} (ai.task) requires a "
                f"ModelGateway service, but none is available.",
                extra={
                    "reason": "missing_model_gateway",
                    "node_id": node.id,
                },
            )

        params = node.parameters or {}
        node_model = _coerce_model_selection(params.get("model"))
        default_model = _coerce_model_selection(
            getattr(context.services, "default_model", None)
        )
        model = node_model or default_model
        if model is None:
            raise ExecutionError(
                f"Node {node.id!r} (ai.task) has no model. Set "
                f"parameters.model OR ensure the automation has a "
                f"default model.",
                extra={
                    "reason": "no_model",
                    "node_id": node.id,
                },
            )

        ctx = context.data_context
        raw_system = params.get("system_prompt", "")
        raw_user = params.get("user_prompt")
        if not isinstance(raw_user, str) or not raw_user.strip():
            raise ExecutionError(
                f"Node {node.id!r}: 'user_prompt' is required.",
                extra={
                    "reason": "missing_user_prompt",
                    "node_id": node.id,
                },
            )

        system_prompt = (
            substitute(raw_system, ctx)
            if isinstance(raw_system, str)
            else str(raw_system)
        )
        user_prompt = substitute(raw_user, ctx)
        if not isinstance(user_prompt, str):
            user_prompt = str(user_prompt)

        raw_schema = params.get("output_schema")
        output_schema = (
            raw_schema if isinstance(raw_schema, dict) else {"type": "object"}
        )

        try:
            max_tokens = int(params.get("max_output_tokens", 2000))
        except (TypeError, ValueError):
            max_tokens = 2000
        if max_tokens < 1 or max_tokens > 32000:
            max_tokens = 2000

        request = StructuredGenerationRequest(
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            output_schema=output_schema,
            max_output_tokens=max_tokens,
            timeout_seconds=int(node.timeout_seconds or 60),
        )

        try:
            result = await gateway.generate_structured(request)
        except Exception as exc:
            return NodeResult(
                output={
                    "error": {
                        "code": "ai_generation_failed",
                        "message": str(exc),
                        "type": type(exc).__name__,
                    },
                },
                selected_outputs=("error",),
                metadata={"reason": "gateway_error"},
            )

        metadata: dict[str, Any] = {"provider": model.provider_id}
        if (
            result.input_tokens is not None
            or result.output_tokens is not None
        ):
            metadata["token_usage"] = {
                "input_tokens": result.input_tokens,
                "output_tokens": result.output_tokens,
            }

        return NodeResult(
            output=result.output,
            selected_outputs=("success",),
            metadata=metadata,
        )


__all__ = ["AiTaskExecutor"]
