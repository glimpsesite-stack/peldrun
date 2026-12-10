# backend/omweb/automation/builtins/integrations/agent/executor.py

"""Executor for ``agent.run``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from omweb.automation.application.workflows.template import (
    substitute,
    substitute_with_trust,
)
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
from omweb.automation.application.context.case_context_builder import (
    build_case_context,
)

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


def _extract_string_list(
    raw: Any, *, wrap_key: str
) -> tuple[str, ...]:
    """Extract a tuple of strings from a port or parameter value.

    Handles three shapes produced in this codebase:
      * Bare list ``["a", "b"]`` (a provider node's direct output).
      * Dict ``{wrap_key: ["a", "b"]}`` (a provider node's
        ``{"tools": [...]}`` output).
      * Anything else — returns ``()``.

    Non-string entries are filtered; empty strings are dropped;
    duplicates are collapsed while preserving order.
    """
    items: list[Any] = []
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict):
        candidate = raw.get(wrap_key)
        if isinstance(candidate, list):
            items = candidate
    out: list[str] = []
    seen: set[str] = set()
    for it in items:
        if not isinstance(it, str):
            continue
        v = it.strip()
        if not v or v in seen:
            continue
        seen.add(v)
        out.append(v)
    return tuple(out)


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

        # Substitute with trust awareness: any placeholder that
        # resolves to an untrusted path (trigger.content,
        # trigger.sender_display_name, trigger.raw_payload.*) is
        # wrapped in <untrusted_content source="..."> so the
        # model can distinguish instructions from data. Trusted
        # paths (contact_id, case_id, channel_kind, ...) pass
        # through unchanged.
        prompt, _prompt_untrusted = substitute_with_trust(
            raw_prompt, ctx
        )
        if _prompt_untrusted:
            import logging as _logging
            _logging.getLogger(__name__).info(
                "agent.run prompt includes untrusted paths "
                "(node=%s): %s",
                node.id,
                _prompt_untrusted,
            )

        raw_system = params.get("system_prompt")
        system_prompt: str | None = None
        if isinstance(raw_system, str) and raw_system.strip():
            # Untrusted content in a SYSTEM prompt is a design
            # smell -- the system prompt should be instructions
            # only, not data. We still wrap it (defense in
            # depth) but log a WARNING so the operator can
            # refactor the workflow.
            system_prompt, _system_untrusted = (
                substitute_with_trust(raw_system, ctx)
            )
            if _system_untrusted:
                import logging as _logging
                _logging.getLogger(__name__).warning(
                    "agent.run system_prompt includes untrusted "
                    "paths (node=%s): %s. Consider moving this "
                    "content to the task prompt instead -- "
                    "untrusted data in a system prompt is a "
                    "higher-risk pattern.",
                    node.id,
                    _system_untrusted,
                )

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

        # 5. Tool / Skill / MCP resolution.
        #
        # SECURITY INVARIANT (fail-closed):
        #   * ``params.allowed_tools`` in the node config is the
        #     CEILING of what the agent may use. The config is
        #     written by the workflow author (a trusted party).
        #   * The ``tools`` input port may NARROW this ceiling
        #     but MUST NEVER widen it. Any id from the port that
        #     is not in the ceiling is rejected with a WARNING.
        #   * ``__all__`` is honoured ONLY in the config. When
        #     it arrives via the port, it is rejected. This
        #     forces the operator to explicitly opt in to full
        #     exposure by editing the config, never by wiring.
        #
        # See ``shared/security/trust.resolve_agent_tools`` for
        # the full rules and rationale.
        from omweb.automation.shared.security.trust import (
            resolve_agent_tools,
        )

        upstream = getattr(context, "upstream_inputs", {}) or {}

        # 5a. Tools (ceiling + narrowing).
        tools_from_port = _extract_string_list(
            upstream.get("tools"), wrap_key="tools"
        )
        config_tools_raw = params.get("allowed_tools")
        allowed_tools, _tool_warnings = resolve_agent_tools(
            config_raw=config_tools_raw,
            port_raw=tools_from_port,
        )
        if _tool_warnings:
            import logging as _logging
            _log = _logging.getLogger(__name__)
            for _w in _tool_warnings:
                _log.warning(
                    "agent.run tool resolution (node=%s): %s",
                    node.id,
                    _w,
                )

        # 5b. Skills.
        skills_from_port = _extract_string_list(
            upstream.get("skills"), wrap_key="skills"
        )
        if skills_from_port:
            skills: tuple[str, ...] = skills_from_port
        else:
            skills = _extract_string_list(
                params.get("skills"), wrap_key="skills"
            )

        # 5c. MCP servers.
        mcp_from_port = _extract_string_list(
            upstream.get("mcp"), wrap_key="mcp_servers"
        )
        if mcp_from_port:
            mcp_servers: tuple[str, ...] = mcp_from_port
        else:
            mcp_servers = _extract_string_list(
                params.get("mcp_servers"), wrap_key="mcp_servers"
            )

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
        # Phase 4b: pass the run's KnowledgeSearchPort (if any)
        # so the adapter can expose a ``knowledge_search`` tool.
        # ``None`` for global automations — the agent then has
        # no knowledge tool and will say so if the user asks
        # about project-specific facts.
        _knowledge_source = getattr(
            context.services, "knowledge_source", None
        )
        # Phase 4c: hand the adapter every project-scoped source
        # it may need to build a tool. The adapter attaches each
        # tool ONLY when the corresponding id appears in
        # ``allowed_tools`` — so passing ``None`` or a real port
        # here is harmless either way.
        #
        # The fields themselves are optional, so a composition
        # root that never wires ``notebook_source`` (older
        # deployments) produces a working run that simply cannot
        # expose the notebook tools.
        _notebook_source = getattr(
            context.services, "notebook_source", None
        )
        _memory_source = getattr(
            context.services, "memory_source", None
        )
        _project_context = getattr(
            context.services, "project_context", None
        )

        # Read the automation-level PermissionSet so the adapter
        # can enforce it on RESTRICTED tools. The field lives on
        # ExecutionServices; when the composition root has not
        # populated it yet, ``getattr`` returns ``None`` and the
        # adapter fails-closed on RESTRICTED tools. This is the
        # correct security default; the fix (populate the field)
        # is a one-line addition in ``_build_services_for_run``.
        _permission_set = getattr(
            context.services, "permission_set", None
        )

        # Auto-grant ActionKinds implied by ``allowed_tools``.
        #
        # RATIONALE: after the "config is ceiling" fix (Batch 1),
        # ``allowed_tools`` is derived ONLY from the node config --
        # a trusted source controlled by the workflow author. The
        # ports can narrow but never widen it. Therefore, if a
        # tool id appears in ``allowed_tools``, the operator has
        # explicitly opted into that capability. Requiring a SECOND
        # opt-in via ``automation.policies`` is redundant and was
        # blocking ``tasks_create`` even though the workflow author
        # had already added it to the node config.
        #
        # The merge below derives one ``ActionKind`` per mapped
        # tool id and unions it into the explicit policy set. The
        # resulting PermissionSet is what the agent adapter checks
        # at runtime. Tools whose id has no mapping (SAFE tools,
        # or genuinely unmapped RESTRICTED tools) are unaffected:
        # SAFE tools pass without a check, and unmapped RESTRICTED
        # tools still fail-closed (the operator must extend
        # ``_TOOL_TO_ACTION_KIND`` in permissions.py).
        from dataclasses import replace as _dc_replace
        from omweb.automation.shared.security.permissions import (
            EMPTY_PERMISSIONS as _EMPTY_PERMS,
            tool_id_to_action_kind as _tool_kind,
        )

        _base_permissions = (
            _permission_set
            if _permission_set is not None
            else _EMPTY_PERMS
        )
        _auto_granted: set = set()
        for _tid in allowed_tools:
            _kind = _tool_kind(_tid)
            if _kind is not None:
                _auto_granted.add(_kind)

        if _auto_granted:
            _effective_permissions = _dc_replace(
                _base_permissions,
                allowed=frozenset(
                    set(_base_permissions.allowed) | _auto_granted
                ),
            )
            import logging as _logging
            _logging.getLogger(__name__).info(
                "agent.run auto-granted %d ActionKind(s) from "
                "allowed_tools (node=%s): %s",
                len(_auto_granted),
                node.id,
                sorted(k.value for k in _auto_granted),
            )
        else:
            _effective_permissions = _base_permissions

        # Build the CaseContext for the ``case_create`` tool. The
        # tool is attached only when every required field is
        # available -- otherwise it is omitted entirely, and the
        # agent has no way to attempt case creation. See
        # ``case_context_builder.build_case_context`` for the
        # extraction rules and fallbacks.
        _case_context = build_case_context(
            data_context=ctx,
            services=context.services,
        )

        request = AgentRunRequest(
            run_id=context.run_id,
            prompt=prompt,
            model_selection=node_model,
            workspace_root=workspace_root,
            project_id=getattr(context.services, "project_id", None),
            system_prompt=system_prompt,
            allowed_tools=allowed_tools,
            skills=skills,
            mcp_servers=mcp_servers,
            knowledge_source=_knowledge_source,
            notebook_source=_notebook_source,
            memory_source=_memory_source,
            project_context=_project_context,
            max_steps=max_steps,
            temperature=temperature,
            timeout_seconds=timeout_seconds,
            project_rules=project_rules,
            permissions=_effective_permissions,
            case_context=_case_context,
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
