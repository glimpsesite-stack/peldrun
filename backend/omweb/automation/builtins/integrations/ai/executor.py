# backend/omweb/automation/builtins/integrations/ai/executor.py

"""Executor for ``ai.task``."""

from __future__ import annotations

from typing import Any

from omweb.automation.application.workflows.template import (
    substitute,
    substitute_with_trust,
)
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


def _coerce_model_selection(
    raw: Any,
    *,
    data_context: dict[str, Any] | None = None,
) -> ModelSelection | None:
    """Coerce ``raw`` into a ``ModelSelection``, with optional templating.

    P1-4: when ``data_context`` is provided, every string field
    (``provider_id``, ``model_id``, ``connection_id``) is passed
    through ``substitute()``. This lets a workflow route to a
    different provider/model per run:

        "model": {
          "provider_id": "{{trigger.provider}}",
          "model_id": "{{trigger.model}}"
        }

    Templates that resolve to an empty string are treated as
    missing (``None``) so a conditional template like
    ``"{{trigger.connection_id}}"`` degrades gracefully to "use
    the default connection".

    ``data_context=None`` disables templating -- useful for
    callers that already know the model is literal.
    """
    if raw is None:
        return None
    if isinstance(raw, ModelSelection):
        return raw
    if not isinstance(raw, dict):
        return None

    def _resolve_str(value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        if data_context is not None:
            value = substitute(value, data_context)
            if not isinstance(value, str):
                value = str(value)
        stripped = value.strip()
        # If the result still contains ``{{``, the template did
        # NOT resolve -- ``substitute`` leaves unknown placeholders
        # intact (a deliberate safety choice: it never silently
        # deletes text the user typed). From the caller's
        # perspective this is equivalent to "no value supplied",
        # so we return ``None`` and let the fallback path (default
        # model / default connection) apply.
        if "{{" in stripped:
            return None
        return stripped if stripped else None

    provider_id = _resolve_str(raw.get("provider_id"))
    model_id = _resolve_str(raw.get("model_id"))
    if not provider_id or not model_id:
        return None

    connection_id = _resolve_str(raw.get("connection_id"))

    return ModelSelection(
        provider_id=provider_id,
        model_id=model_id,
        connection_id=connection_id,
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
        ctx = context.data_context

        # P1-4: resolve model with template substitution against
        # the run's data context. This lets a workflow route to
        # different providers per run, e.g.:
        #   "model": {"provider_id": "{{trigger.provider}}", ...}
        node_model = _coerce_model_selection(
            params.get("model"),
            data_context=ctx,
        )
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

        # P1-4: enforce the definition's provider allowlist, if
        # declared. ``None`` means "no restriction"; an empty
        # tuple means "nothing allowed" (defensive: a
        # mis-configured definition fails fast with a clear
        # message instead of silently running with a wrong
        # provider).
        allowed = getattr(definition, "allowed_providers", None)
        if allowed is not None and model.provider_id not in allowed:
            raise ExecutionError(
                f"Node {node.id!r} (ai.task) resolved to provider "
                f"{model.provider_id!r}, which is not in the "
                f"allowed_providers list {allowed!r}.",
                extra={
                    "reason": "provider_not_allowed",
                    "node_id": node.id,
                    "provider_id": model.provider_id,
                    "allowed_providers": list(allowed),
                },
            )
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

        # Trust-aware substitution. Same semantics as agent.run
        # (Batch 3): untrusted paths get wrapped so the model
        # can distinguish data from instructions.
        if isinstance(raw_system, str):
            system_prompt, _system_untrusted = (
                substitute_with_trust(raw_system, ctx)
            )
            if _system_untrusted:
                import logging as _logging
                _logging.getLogger(__name__).warning(
                    "ai.task system_prompt includes untrusted "
                    "paths (node=%s): %s. Consider moving this "
                    "content to user_prompt instead.",
                    node.id,
                    _system_untrusted,
                )
        else:
            system_prompt = str(raw_system)

        user_prompt, _user_untrusted = substitute_with_trust(
            raw_user, ctx
        )
        if _user_untrusted:
            import logging as _logging
            _logging.getLogger(__name__).info(
                "ai.task user_prompt includes untrusted paths "
                "(node=%s): %s",
                node.id,
                _user_untrusted,
            )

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
