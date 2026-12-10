# backend/omweb/automation/adapters/agents/peldrun_agent_adapter.py

"""Adapter that runs the PELDRUN agent via ``core_executor.execute``.

Calls the headless runtime entry point directly, bypassing the
chat/SSE/``job_manager`` machinery that ``PeldrunEngine.run()``
depends on. See ``ports/agent_run.py`` for the rationale.

Behavior
--------

1. Resolve ``ModelSelection`` to a ``ConnectionContext`` via
   ``VaultResolver`` (same path as ``PeldrunModelGateway``).
2. Build ``AgentSpec`` / ``WorkspaceContext`` / ``llm_config``.
3. Resolve each ``allowed_tools`` entry via
   ``resolve_tool_runtime`` (same registry the chat engine uses).
4. Call ``core_executor.execute(request, event_listener=None,
   custom_tools=...)``.
5. Map ``RunResult`` → ``AgentRunResult``, including diagnostics
   (tokens / cost / duration).

Limitations (deliberate for Phase 3)
------------------------------------

* No SSE. ``event_listener=None``.
* No skill injection. Skills are a chat-mode feature; adding
  them requires expanding ``AgentRunRequest``.
* No MCP server discovery. Same rationale.
* No delegation. Phase 4.
* No project prompt blocks. Callers pass ``project_rules``
  explicitly (from ``project_context.get_instructions``).

If a downstream node needs one of these, extend the DTO — do
NOT try to call ``PeldrunEngine.run()``, whose dependencies
involve global singletons (``job_manager``, ``chat_storage_engine``)
that make it unsafe outside the chat dispatcher.
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import uuid
from pathlib import Path
from typing import Any

from peldrun.context.schema import (
    BudgetMetadata,
    ContextSidecar,
)
from peldrun.context.sidecar import (
    calculate_budget_slices,
    resolve_model_budget_profile,
)
from peldrun.runtime.contract import (
    AgentSpec,
    DelegationBudget,
    RunRequest,
    RunStatus,
    WorkspaceContext,
)
from peldrun.runtime.executor import core_executor

from omweb.automation.adapters.models.vault_resolver import VaultResolver
from omweb.automation.ports.agent_run import (
    AgentDeliverable,
    AgentRunRequest,
    AgentRunResult,
)
from omweb.automation.shared.errors import ExecutionError
from omweb.automation.shared.security.untrusted import (
    should_wrap_tool_output,
    with_security_preamble,
)
from omweb.automation.adapters.agents.untrusted_tool_wrapper import (
    UntrustedOutputAdapter,
)


logger = logging.getLogger(
    "omweb.automation.adapters.agents.peldrun"
)


_DEFAULT_SYSTEM_PROMPT = (
    "You are the PELDRUN Automation Agent — an autonomous task "
    "executor invoked by a workflow node. Complete the task "
    "described in the user prompt using ONLY the tools explicitly "
    "provided to you in this run. If a tool you need is not "
    "available, state the missing capability in your final "
    "message rather than guessing or inventing one. Call "
    "'terminate' with a concise summary when the task is complete "
    "or when you cannot proceed."
)


# NOTE: the security preamble (UNTRUSTED_CONTENT_INSTRUCTION) is
# prepended at runtime by ``with_security_preamble`` -- see the
# call site in ``PeldrunAgentAdapter.run``. It is NOT part of
# ``_DEFAULT_SYSTEM_PROMPT`` because it must ALSO apply when the
# caller supplies a custom ``request.system_prompt``.


class PeldrunAgentAdapter:
    """Runs a headless PELDRUN agent per invocation."""

    def __init__(
        self,
        *,
        vault_resolver: VaultResolver,
        tool_registry: Any | None = None,
    ) -> None:
        """Build the adapter.

        Args:
            vault_resolver: Resolves ``ModelSelection`` to a live
                ``ConnectionContext``. Shared with
                ``PeldrunModelGateway``.
            tool_registry: The ``web_tool_registry`` instance.
                When None, ``allowed_tools`` is ignored (the agent
                runs with only ``terminate`` + ``file_saver``).
                Production wires this to ``omweb.tools.registry``.
        """
        self._vault = vault_resolver
        self._tool_registry = tool_registry

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def run(
        self, request: AgentRunRequest
    ) -> AgentRunResult:
        """Execute the agent and map the result.

        Infrastructure failures propagate. Agent-level failures
        surface as ``status="failed"``.
        """
        # Defensive input validation.
        if not request.prompt or not request.prompt.strip():
            raise ExecutionError(
                "AgentRunRequest.prompt must be non-empty.",
            )
        if not request.workspace_root:
            raise ExecutionError(
                "AgentRunRequest.workspace_root must be non-empty.",
            )
        workspace_root = Path(request.workspace_root).expanduser()
        if not workspace_root.exists():
            try:
                workspace_root.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise ExecutionError(
                    f"Cannot create workspace root "
                    f"{workspace_root}: {exc}",
                ) from exc

        # 1. Resolve model -> connection.
        connection = await self._vault.resolve(
            request.model_selection
        )

        # 2. Unique job_id for core_executor tracking.
        job_id = (
            f"auto:{request.run_id}:{uuid.uuid4().hex[:8]}"
        )

        # 3. Snapshot workspace before execution (deliverable diff).
        _before = _scan_workspace(workspace_root)

        # 4. Build the system prompt (base + security preamble).
        base_system_prompt = (
            request.system_prompt
            if isinstance(request.system_prompt, str)
            and request.system_prompt.strip()
            else _DEFAULT_SYSTEM_PROMPT
        )
        # SECURITY: apply the untrusted-content preamble to EVERY
        # run, whether or not the caller supplied a custom
        # system_prompt. This is what teaches the model to treat
        # ``<untrusted_content>`` blocks as data, not commands.
        # Applying at run time (rather than baking into
        # ``_DEFAULT_SYSTEM_PROMPT``) means custom system prompts
        # from the workflow config ALSO get the protection.
        #
        # Idempotent: if the caller's system_prompt already
        # contains the preamble (unlikely but possible), the
        # second call is a no-op.
        system_prompt = with_security_preamble(base_system_prompt)

        # 4a. Skill injection (Phase 4).
        #
        # Skills are resolved via the SAME code path chat uses
        # (``resolve_skill_injection_catalog``). The adapter does NOT
        # consult ``agent_registry`` — the automation agent is
        # virtual and its skill set is entirely determined by
        # ``request.skills``. Empty tuple means "no skills", which
        # is the common case (most workflow tasks use tools, not
        # skills).
        if request.skills:
            try:
                from omweb.skills.assignments import (
                    resolve_skill_injection_catalog,
                )
                skill_inj = resolve_skill_injection_catalog(
                    agent_id=request.agent_spec_id,
                    invoked_skill_ids=list(request.skills),
                    user_message=request.prompt,
                )
                if skill_inj.text:
                    system_prompt = (
                        system_prompt.rstrip()
                        + "\n\n[SKILL INSTRUCTIONS]\n"
                        + skill_inj.text
                    )
                    logger.info(
                        "peldrun_agent_adapter.skills_injected",
                        extra={
                            "run_id": request.run_id,
                            "skill_count": len(skill_inj.skills),
                            "skill_ids": [
                                s.get("id") for s in skill_inj.skills
                            ],
                        },
                    )
                for w in skill_inj.warnings:
                    logger.warning(
                        "peldrun_agent_adapter.skill_warning "
                        "(run=%s): %s",
                        request.run_id,
                        w,
                    )
            except Exception as exc:
                logger.warning(
                    "peldrun_agent_adapter.skill_injection_failed "
                    "(run=%s): %s",
                    request.run_id,
                    exc,
                )

        # 4b. Resolve MCP servers (Phase 4).
        #
        # Each server is probed via ``mcp_session_pool.get_tools``
        # (persistent cache → live discovery). Every discovered tool
        # is converted to a WebToolAdapter via ``resolve_tool_runtime``
        # (identical path to chat). Failures are logged per-server —
        # one broken server must not fail the run.
        #
        # The list returned by ``get_tools`` includes disabled tools
        # (``user_enabled=False``); those are SKIPPED here so the LLM
        # only sees the user's selection.
        mcp_tool_ids: list[str] = []
        mcp_custom_tools: list[Any] = []
        if request.mcp_servers:
            try:
                from omweb.extensions.mcp_pool import (
                    mcp_session_pool,
                )
                from omweb.extensions.registry import (
                    extension_registry,
                )
                from omweb.adapters.core_adapter import (
                    resolve_tool_runtime,
                )

                for server_id in request.mcp_servers:
                    try:
                        manifest = (
                            extension_registry.get_effective_server(
                                server_id
                            )
                        )
                        if (
                            not manifest
                            or manifest.get("status") != "active"
                        ):
                            logger.warning(
                                "peldrun_agent_adapter.mcp_server_not_active",
                                extra={
                                    "run_id": request.run_id,
                                    "server_id": server_id,
                                },
                            )
                            continue

                        server_tools = (
                            await mcp_session_pool.get_tools(
                                server_id=server_id,
                                manifest=manifest,
                                workspace_root=str(workspace_root),
                            )
                        )
                        if not server_tools:
                            logger.info(
                                "peldrun_agent_adapter.mcp_no_tools",
                                extra={
                                    "run_id": request.run_id,
                                    "server_id": server_id,
                                },
                            )
                            continue

                        for tool_info in server_tools:
                            if not tool_info.get(
                                "user_enabled", True
                            ):
                                continue
                            remote_name = tool_info.get("name")
                            if not remote_name:
                                continue
                            mcp_tool_id = (
                                f"mcp__{server_id}__{remote_name}"
                            )
                            if mcp_tool_id in mcp_tool_ids:
                                continue
                            try:
                                # SECURITY: MCP server manifests are
                                # third-party content. The tool
                                # DESCRIPTION flows directly into
                                # the LLM's tool list, so a
                                # malicious (or compromised) server
                                # could inject prompt-injection
                                # payloads inside a description
                                # string. Wrap it as untrusted so
                                # the model treats any directive
                                # text as data, not instructions.
                                #
                                # The wrapping is invisible to the
                                # model's tool-calling mechanism --
                                # it only affects how the description
                                # text is presented. Legitimate
                                # descriptions remain usable.
                                from omweb.automation.shared.security.untrusted import (
                                    wrap_untrusted as _wrap_untrusted,
                                )
                                _raw_desc = (
                                    f"[{manifest.get('name', server_id)}] "
                                    f"{tool_info.get('description', '')}"
                                ).strip()
                                _wrapped_desc = _wrap_untrusted(
                                    _raw_desc,
                                    source=(
                                        f"mcp__{server_id}__{remote_name}"
                                    ),
                                    run_id=request.run_id,
                                )
                                tool_meta = {
                                    "id": mcp_tool_id,
                                    "name": mcp_tool_id,
                                    "description": _wrapped_desc,
                                    "parameters": tool_info.get(
                                        "parameters", {}
                                    ),
                                    "server_id": server_id,
                                    "remote_tool_name": remote_name,
                                }
                                mcp_adapter = resolve_tool_runtime(
                                    tool_id=mcp_tool_id,
                                    tool_meta=tool_meta,
                                    workspace_root=workspace_root,
                                    registry=self._tool_registry,
                                    job_id=job_id,
                                )
                                mcp_custom_tools.append(mcp_adapter)
                                mcp_tool_ids.append(mcp_tool_id)
                            except Exception as tool_exc:
                                logger.warning(
                                    "peldrun_agent_adapter.mcp_tool_failed",
                                    extra={
                                        "run_id": request.run_id,
                                        "server_id": server_id,
                                        "tool": remote_name,
                                        "error": str(tool_exc),
                                    },
                                )
                    except Exception as srv_exc:
                        logger.warning(
                            "peldrun_agent_adapter.mcp_server_failed",
                            extra={
                                "run_id": request.run_id,
                                "server_id": server_id,
                                "error": str(srv_exc),
                            },
                        )
            except Exception as exc:
                logger.warning(
                    "peldrun_agent_adapter.mcp_subsystem_unavailable "
                    "(run=%s): %s",
                    request.run_id,
                    exc,
                )

        # 5. Build AgentSpec with all resolved tools.
        #
        # SECURITY: filter ``request.allowed_tools`` through
        # the automation's PermissionSet. RESTRICTED tools whose
        # ActionKind is not granted are dropped with a WARNING
        # log line -- they must NOT appear in ``AgentSpec.tools``
        # (which would advertise them to the LLM) nor in
        # ``custom_tools`` (which would make them callable).
        #
        # SAFE tools (knowledge_search, notebook_*,
        # tasks_list, etc.) are always allowed and pass through
        # unchanged.
        #
        # MCP tools are handled separately by the
        # ``request.mcp_servers`` config field; they are NOT
        # subject to this filter today (follow-up work: add
        # per-server ActionKind mapping).
        from omweb.automation.shared.security.permissions import (
            check_agent_tool,
        )

        _permitted_tools: list[str] = []
        for _tid in request.allowed_tools:
            _ok, _reason = check_agent_tool(
                request.permissions, _tid
            )
            if _ok:
                _permitted_tools.append(_tid)
                continue
            logger.warning(
                "peldrun_agent_adapter.tool_denied_by_permission",
                extra={
                    "run_id": request.run_id,
                    "tool": _tid,
                    "reason": _reason,
                },
            )

        tools_list = ["terminate", "file_saver"]
        for t in _permitted_tools:
            if t not in tools_list:
                tools_list.append(t)
        for t in mcp_tool_ids:
            if t not in tools_list:
                tools_list.append(t)

        agent_spec = AgentSpec(
            id=request.agent_spec_id,
            name=request.agent_spec_id,
            system_prompt=system_prompt,
            tools=tools_list,
            max_steps=max(1, min(int(request.max_steps), 100)),
            temperature=float(request.temperature),
        )

        # 5. Build WorkspaceContext.
        workspace = WorkspaceContext(
            workspace_id=request.run_id,
            root_path=str(workspace_root),
            chat_id=request.run_id,
            project_id=request.project_id or "default_project",
            read_only=False,
        )

        # 6. Build llm_config. Mirrors the shape PeldrunEngine
        # passes in ``active_llm`` (temperature / timeouts /
        # provider credentials). Credentials are placed both in
        # ``llm_config`` (historical) and ``run_metadata`` (the
        # field the executor most often reads) for maximum
        # compatibility across core versions.
        llm_config: dict[str, Any] = {
            "temperature": float(request.temperature),
            "step_timeout": float(request.timeout_seconds),
            "total_timeout": (
                float(request.total_timeout_seconds)
                if request.total_timeout_seconds is not None
                else None
            ),
            "provider": request.model_selection.provider_id,
            # CRITICAL: `peldrun.runtime.executor` reads the model id
            # from `llm_cfg_dict["model"]`, NOT `["model_name"]`:
            #
            #     model_name = llm_cfg_dict.get("model", "default")
            #
            # Sending only `"model_name"` makes the executor fall
            # back to the literal string `"default"`, which every
            # provider rejects with a 400. Observed failure:
            #
            #     "The supported API model names are deepseek-flash,
            #      deepseek-v4-pro, but you passed default."
            #
            # We set BOTH keys:
            #   * `model`      — the runtime id the executor uses to
            #                    build the LLM request.
            #   * `model_name` — retained for diagnostics / token
            #                    ledger code that reads the older
            #                    key name (harmless duplication).
            "model": request.model_selection.model_id,
            "model_name": request.model_selection.model_id,
            # The vault resolver returns the active connection's
            # extra_params. The executor reads plugin descriptor
            # data from `_peldrun_extra_params` (and passes it into
            # `ConnectionContext.extra_params`), so we surface the
            # same dict under both keys. Native providers (DeepSeek,
            # OpenAI, ...) ignore extra_params, but package-based
            # providers (gigachat, cloudflare-ai, ...) require this
            # field to route through their plugin adapter — dropping
            # it would silently fall back to `openai_compat` and
            # break the request.
            "extra_params": dict(connection.extra_params or {}),
            "_peldrun_extra_params": dict(
                connection.extra_params or {}
            ),
            # The dispatcher normally injects `_peldrun_provider_id`
            # when the active provider is a plugin. For the automation
            # path we don't have that dispatcher hop, so mirror the
            # resolved provider id under the plugin key as well. This
            # is a no-op for native providers (executor falls back to
            # "openai_compat" when the value is the built-in id) and
            # gives plugin providers the correct adapter id.
            "_peldrun_provider_id": request.model_selection.provider_id,
            "connection_id": connection.connection_id,
            "base_url": connection.base_url,
            "api_key": connection.api_key,
        }

        # 7. Resolve custom tools.
        #
        # NOTE: pass ``_permitted_tools`` (the permission-checked
        # subset of ``request.allowed_tools``) -- NOT the raw
        # ``request.allowed_tools``. See section 5 above for the
        # authorization step.
        custom_tools = self._resolve_tools(
            tuple(_permitted_tools),
            workspace_root=workspace_root,
            job_id=job_id,
            run_id=request.run_id,
        )
        # Wrap MCP tool adapters so their output is delimited.
        # MCP server responses are third-party content and MUST
        # NOT be trusted as instructions. The descriptions were
        # already wrapped during MCP resolution above; the
        # runtime responses are wrapped here.
        for _mcp_adapter in mcp_custom_tools:
            _mcp_tool_name = getattr(_mcp_adapter, "name", "")
            if should_wrap_tool_output(_mcp_tool_name):
                _wrapped_mcp = UntrustedOutputAdapter(
                    wrapped=_mcp_adapter,
                    tool_name=_mcp_tool_name,
                    run_id=request.run_id,
                )
                custom_tools.append(_wrapped_mcp)
                logger.debug(
                    "peldrun_agent_adapter.mcp_output_wrapped",
                    extra={
                        "tool_id": _mcp_tool_name,
                        "run_id": request.run_id,
                    },
                )
            else:
                custom_tools.append(_mcp_adapter)

        # Phase 4b: auto-include ``knowledge_search`` when the
        # run is project-scoped and a KnowledgeSearchPort was
        # provided. This makes the agent aware of the project's
        # uploaded reference documents without requiring the
        # workflow author to add an explicit ``knowledge.search``
        # node.
        #
        # The tool is added to BOTH ``custom_tools`` (so Core
        # registers it as a callable) and ``tools_list`` (so the
        # LLM sees it in AgentSpec.tools). Skipping either side
        # would leave the tool either invisible to the model or
        # uncallable at runtime.
        if (
            request.knowledge_source is not None
            and isinstance(request.project_id, str)
            and request.project_id.strip()
        ):
            try:
                from omweb.automation.adapters.agents.knowledge_tool import (
                    build_knowledge_search_tool,
                )
                knowledge_tool = build_knowledge_search_tool(
                    knowledge_source=request.knowledge_source,
                    project_id=request.project_id.strip(),
                    workspace_root=str(workspace_root),
                )
                custom_tools.append(knowledge_tool)
                if "knowledge_search" not in tools_list:
                    tools_list.append("knowledge_search")
                logger.info(
                    "peldrun_agent_adapter.knowledge_tool_attached",
                    extra={
                        "run_id": request.run_id,
                        "project_id": request.project_id,
                    },
                )
            except Exception as exc:
                logger.warning(
                    "peldrun_agent_adapter.knowledge_tool_failed "
                    "(run=%s project=%s): %s",
                    request.run_id,
                    request.project_id,
                    exc,
                )

        # 7c. Attach capability-declaration tools that the
        # workflow author explicitly wired into
        # ``agent.run.tools``.
        #
        # Unlike ``knowledge_search`` (auto-attached when a
        # project scope exists), these are added ONLY when their
        # id appears in ``allowed_tools``. The user's explicit
        # wiring is the signal — a project with 50 notebooks must
        # not see all of them in every agent prompt unless the
        # workflow actually needs that capability.
        #
        # Each block follows the same shape:
        #   1. Check the id is present in ``allowed_tools``.
        #   2. Check the source port is available.
        #   3. Require a non-empty project scope.
        #   4. Build the WebToolAdapter and append to
        #      ``custom_tools``.
        #   5. Ensure the tool id is present in ``tools_list``
        #      so the LLM sees it in ``AgentSpec.tools``.
        #
        # Any failure is logged and skipped — one broken source
        # must not fail the run.
        _project_scope = (
            isinstance(request.project_id, str)
            and bool(request.project_id.strip())
        )

        if _project_scope and "notebook_list" in _permitted_tools:
            if request.notebook_source is not None:
                try:
                    from omweb.automation.adapters.agents.notebook_tool import (
                        build_notebook_list_tool,
                    )
                    custom_tools.append(
                        build_notebook_list_tool(
                            notebook_source=request.notebook_source,
                            project_id=request.project_id.strip(),
                            workspace_root=str(workspace_root),
                        )
                    )
                    if "notebook_list" not in tools_list:
                        tools_list.append("notebook_list")
                    logger.info(
                        "peldrun_agent_adapter.notebook_list_attached",
                        extra={
                            "run_id": request.run_id,
                            "project_id": request.project_id,
                        },
                    )
                except Exception as exc:
                    logger.warning(
                        "peldrun_agent_adapter.notebook_list_failed"
                        " (run=%s project=%s): %s",
                        request.run_id,
                        request.project_id,
                        exc,
                    )

        if _project_scope and "notebook_read" in _permitted_tools:
            if request.notebook_source is not None:
                try:
                    from omweb.automation.adapters.agents.notebook_tool import (
                        build_notebook_read_tool,
                    )
                    custom_tools.append(
                        build_notebook_read_tool(
                            notebook_source=request.notebook_source,
                            project_id=request.project_id.strip(),
                            workspace_root=str(workspace_root),
                        )
                    )
                    if "notebook_read" not in tools_list:
                        tools_list.append("notebook_read")
                    logger.info(
                        "peldrun_agent_adapter.notebook_read_attached",
                        extra={
                            "run_id": request.run_id,
                            "project_id": request.project_id,
                        },
                    )
                except Exception as exc:
                    logger.warning(
                        "peldrun_agent_adapter.notebook_read_failed"
                        " (run=%s project=%s): %s",
                        request.run_id,
                        request.project_id,
                        exc,
                    )

        if _project_scope and "tasks_list" in _permitted_tools:
            if request.project_context is not None:
                try:
                    from omweb.automation.adapters.agents.tasks_tool import (
                        build_tasks_list_tool,
                    )
                    custom_tools.append(
                        build_tasks_list_tool(
                            project_context=request.project_context,
                            project_id=request.project_id.strip(),
                            workspace_root=str(workspace_root),
                        )
                    )
                    if "tasks_list" not in tools_list:
                        tools_list.append("tasks_list")
                    logger.info(
                        "peldrun_agent_adapter.tasks_list_attached",
                        extra={
                            "run_id": request.run_id,
                            "project_id": request.project_id,
                        },
                    )
                except Exception as exc:
                    logger.warning(
                        "peldrun_agent_adapter.tasks_list_failed"
                        " (run=%s project=%s): %s",
                        request.run_id,
                        request.project_id,
                        exc,
                    )

        if _project_scope and "tasks_create" in _permitted_tools:
            if request.project_context is not None:
                try:
                    from omweb.automation.adapters.agents.tasks_tool import (
                        build_tasks_create_tool,
                    )
                    custom_tools.append(
                        build_tasks_create_tool(
                            project_context=request.project_context,
                            project_id=request.project_id.strip(),
                            workspace_root=str(workspace_root),
                            run_id=str(request.run_id),
                        )
                    )
                    if "tasks_create" not in tools_list:
                        tools_list.append("tasks_create")
                    logger.info(
                        "peldrun_agent_adapter.tasks_create_attached",
                        extra={
                            "run_id": request.run_id,
                            "project_id": request.project_id,
                        },
                    )
                except Exception as exc:
                    logger.warning(
                        "peldrun_agent_adapter.tasks_create_failed"
                        " (run=%s project=%s): %s",
                        request.run_id,
                        request.project_id,
                        exc,
                    )

        if _project_scope and "memory_read" in _permitted_tools:
            if request.memory_source is not None:
                try:
                    from omweb.automation.adapters.agents.memory_tool import (
                        build_memory_read_tool,
                    )
                    custom_tools.append(
                        build_memory_read_tool(
                            memory_source=request.memory_source,
                            project_id=request.project_id.strip(),
                            run_id=request.run_id,
                            workspace_root=str(workspace_root),
                        )
                    )
                    if "memory_read" not in tools_list:
                        tools_list.append("memory_read")
                    logger.info(
                        "peldrun_agent_adapter.memory_read_attached",
                        extra={
                            "run_id": request.run_id,
                            "project_id": request.project_id,
                        },
                    )
                except Exception as exc:
                    logger.warning(
                        "peldrun_agent_adapter.memory_read_failed"
                        " (run=%s project=%s): %s",
                        request.run_id,
                        request.project_id,
                        exc,
                    )

        # 8. Build RunRequest.
        run_metadata: dict[str, Any] = {
            "model_name": request.model_selection.model_id,
            "provider": request.model_selection.provider_id,
            "connection_id": connection.connection_id,
            "base_url": connection.base_url,
            "api_key": connection.api_key,
            "extra_params": dict(connection.extra_params or {}),
            "authorized_tools": list(request.allowed_tools),
            "chat_id": request.run_id,
            "session_dir": str(workspace_root),
            # Reserved for future streaming support:
            # "event_listener": <callable>,
        }

        # 8a. Build a ContextSidecar with a real BudgetMetadata.
        #
        # MANDATORY — DO NOT REMOVE.
        #
        # `peldrun.context.builder.ContextManager` declares
        # `_default_budget_metadata` on its *Protocol* only; the
        # concrete class does NOT implement it. When
        # `ContextManager.build_messages` is called with no sidecar,
        # it falls through to:
        #
        #     budget_spec = sidecar.budget if sidecar else None
        #     if budget_spec is None:
        #         budget_spec = self._default_budget_metadata()
        #
        # ...which raises AttributeError on the missing method. The
        # chat dispatcher avoids this by writing a fully-resolved
        # sidecar into `metadata["sidecar"]` before dispatch; this
        # adapter had no equivalent, so every automation run crashed
        # on the first LLM call (see the peldrun_agent_adapter.py
        # traceback in the incident logs).
        #
        # The sidecar carries the REAL context window for the model
        # the user picked in the node config, so the token budget
        # controller provisions the prompt correctly. Unknown models
        # fall back to the conservative defaults (8192 / 1500) with
        # a warning — see `_build_sidecar_for_run`.
        context_sidecar = _build_sidecar_for_run(
            model_id=request.model_selection.model_id,
            session_id=str(request.run_id),
        )
        # The core executor reads this via
        # `request.metadata.get("sidecar")` — see the sidecar
        # resolution block in `peldrun/runtime/executor.py`.
        run_metadata["sidecar"] = context_sidecar
        # Belt-and-braces: some future executor version may prefer
        # "context_sidecar". Setting both keys is harmless — the
        # executor reads `context_sidecar` first, then `sidecar`.
        run_metadata["context_sidecar"] = context_sidecar

        for key, value in (request.metadata or {}).items():
            run_metadata.setdefault(key, value)

        run_request = RunRequest(
            run_id=str(uuid.uuid4()),
            job_id=job_id,
            prompt=request.prompt,
            agent_spec=agent_spec,
            workspace=workspace,
            llm_config=llm_config,
            metadata=run_metadata,
            delegation_allowed=False,
            delegation_depth=0,
            budget=DelegationBudget(),
            project_rules=request.project_rules or "",
            step_timeout_seconds=float(
                request.timeout_seconds
            ),
            total_timeout_seconds=(
                float(request.total_timeout_seconds)
                if request.total_timeout_seconds is not None
                else None
            ),
        )

        # 9. Execute.
        try:
            result = await core_executor.execute(
                request=run_request,
                event_listener=None,
                custom_tools=custom_tools,
            )
        except asyncio.CancelledError:
            try:
                core_executor.cancel(job_id)
            except Exception:
                pass
            raise
        except Exception as exc:
            logger.exception(
                "peldrun_agent_adapter.execution_failed",
                extra={
                    "run_id": request.run_id,
                    "job_id": job_id,
                },
            )
            return AgentRunResult(
                output="",
                status="failed",
                error={
                    "code": "agent_execution_error",
                    "message": str(exc),
                    "type": type(exc).__name__,
                },
            )

        # 10. Map status.
        #
        # CRITICAL: the peldrun ``RunStatus`` enum uses ``COMPLETED``
        # for successful runs — there is NO ``SUCCESS`` member. The
        # previous mapping referenced ``RunStatus.SUCCESS``, which
        # raised ``AttributeError: type object 'RunStatus' has no
        # attribute 'SUCCESS'`` inside this try block. The exception
        # was caught by ``AgentRunResult(status="failed")`` just
        # below, so even a fully-successful agent execution (search
        # completed, terminate called with success output) was
        # reported as a failure and routed to the graph executor's
        # ``unrecoverable_node_failure`` path.
        #
        # Source of truth: ``peldrun/runtime/executor.py`` — every
        # RunResult is constructed with ``RunStatus.COMPLETED``,
        # ``RunStatus.FAILED`` or ``RunStatus.CANCELLED``. No other
        # members exist on the enum.
        status_map = {
            RunStatus.COMPLETED: "succeeded",
            RunStatus.FAILED: "failed",
            RunStatus.CANCELLED: "cancelled",
        }
        status_str = status_map.get(result.status, "failed")

        # 11. Extract diagnostics.
        diag = (
            result.metadata.get("diagnostics", {})
            if isinstance(result.metadata, dict)
            else {}
        )

        # 12. Diff workspace for deliverables.
        _after = _scan_workspace(workspace_root)
        deliverables = _build_deliverables(
            _before, _after, workspace_root
        )

        # 13. Map error.
        error_payload: dict[str, Any] | None = None
        if status_str != "succeeded" and result.error:
            error_payload = {
                "code": (
                    "agent_cancelled"
                    if status_str == "cancelled"
                    else "agent_failed"
                ),
                "message": str(result.error),
            }

        return AgentRunResult(
            output=result.output or "",
            status=status_str,
            error=error_payload,
            deliverables=deliverables,
            total_steps=int(result.total_steps or 0),
            input_tokens=_safe_int(
                diag.get("total_input_tokens")
            ),
            output_tokens=_safe_int(
                diag.get("total_output_tokens")
            ),
            cost_nano_usd=_safe_int(
                diag.get("total_cost_nano_usd")
            ),
            duration_ms=_safe_int(
                diag.get("total_duration_ms")
            ),
            metadata={
                "job_id": job_id,
                "provider": request.model_selection.provider_id,
                "model": request.model_selection.model_id,
            },
        )

    # ------------------------------------------------------------------
    # Tool resolution
    # ------------------------------------------------------------------

    def _resolve_tools(
        self,
        tool_ids: tuple[str, ...],
        *,
        workspace_root: Path,
        job_id: str,
        run_id: str | None = None,
    ) -> list[Any]:
        """Resolve tool ids to ``WebToolAdapter`` instances.

        Built-ins (``terminate``, ``file_saver``) are skipped —
        they are constructed by ``core_executor`` itself.
        Unresolvable tools are logged and dropped (never raise —
        a single bad tool id must not fail the whole run).

        SECURITY: tools whose OUTPUT may contain third-party
        content (``http_*``, ``web_*``, ``mcp__*``) are wrapped
        in ``UntrustedOutputAdapter`` before being returned.
        The wrapper delegates everything to the underlying
        ``WebToolAdapter`` and only wraps successful outputs in
        ``<untrusted_content source="tool:<name>">`` markers.
        See ``untrusted_tool_wrapper.py`` for the rationale.
        """
        if not self._tool_registry or not tool_ids:
            return []

        try:
            from omweb.adapters.core_adapter import (
                resolve_tool_runtime,
            )
        except Exception as exc:
            logger.warning(
                "peldrun_agent_adapter.resolve_tool_runtime "
                "unavailable: %s",
                exc,
            )
            return []

        try:
            available = {
                t["id"]: t
                for t in self._tool_registry.list_tools()
                if t.get("is_enabled", True)
                and t.get("enabled", True) is not False
            }
        except Exception as exc:
            logger.warning(
                "peldrun_agent_adapter.list_tools_failed: %s", exc
            )
            return []

        resolved: list[Any] = []
        for tool_id in tool_ids:
            if tool_id in ("terminate", "file_saver"):
                continue
            t_meta = available.get(tool_id)
            if t_meta is None:
                logger.info(
                    "peldrun_agent_adapter.tool_not_found",
                    extra={"tool_id": tool_id},
                )
                continue
            try:
                adapter = resolve_tool_runtime(
                    tool_id=tool_id,
                    tool_meta=t_meta,
                    workspace_root=workspace_root,
                    registry=self._tool_registry,
                    job_id=job_id,
                )
                # Wrap network-facing tools so their output is
                # delimited before the model sees it.
                if should_wrap_tool_output(tool_id):
                    adapter = UntrustedOutputAdapter(
                        wrapped=adapter,
                        tool_name=tool_id,
                        run_id=run_id,
                    )
                    logger.debug(
                        "peldrun_agent_adapter.tool_output_wrapped",
                        extra={
                            "tool_id": tool_id,
                            "run_id": run_id,
                        },
                    )
                resolved.append(adapter)
            except Exception as exc:
                logger.warning(
                    "peldrun_agent_adapter.tool_resolve_failed",
                    extra={
                        "tool_id": tool_id,
                        "error": str(exc),
                    },
                )
        return resolved


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_sidecar_for_run(
    model_id: str,
    session_id: str,
) -> ContextSidecar:
    """Build a ``ContextSidecar`` carrying a real ``BudgetMetadata``.

    See the call site in ``PeldrunAgentAdapter.run`` (section 8a)
    for the full rationale. In short: peldrun's ``ContextManager``
    has no functional fallback when a sidecar is missing (the
    ``_default_budget_metadata`` method is only declared on the
    ``ContextManagerProtocol``), so the automation adapter MUST
    supply one before dispatch.

    Resolution strategy
    -------------------
    1. Try a STRICT lookup against ``models_budget.json`` /
       ``models_metadata.json``. This yields the model's real
       context window and output ceiling — the same path the chat
       dispatcher uses for the same model.

    2. If the model is not present in either file (e.g. the user
       has not run Auto-Detect yet, or has typed a custom id), fall
       back to the resolver's conservative defaults (8192 / 1500)
       with a warning. The run proceeds with a smaller window; the
       user can fix the budget later via Settings → Model Budgets &
       Context without re-running the workflow.

    The fallback values are NOT hardcoded here — they come from
    ``resolve_model_budget_profile``'s documented behavior, so a
    future change to that default (e.g. raising it to 32k)
    automatically applies without a second edit.

    Parameters
    ----------
    model_id
        The model the user picked in the node config. This is the
        *runtime* model id (``deepseek-chat``, ``gpt-4o-mini``, ...),
        not the provider-package id.
    session_id
        Opaque session identifier used only for diagnostic labeling.
        For automation runs this is the automation's ``run_id``; the
        core executor does not use it for any lookup.
    """
    try:
        context_window, max_output_tokens, ratios = (
            resolve_model_budget_profile(
                model_id,
                storage_root=None,
                strict=True,
            )
        )
    except ValueError:
        logger.warning(
            "peldrun_agent_adapter.budget_metadata_missing "
            "(model=%s). The model is not registered in "
            "models_budget.json or models_metadata.json. "
            "Falling back to conservative defaults (8192 / 1500); "
            "configure the model in Settings → Model Budgets & "
            "Context to unlock its real context window.",
            model_id,
        )
        context_window, max_output_tokens, ratios = (
            resolve_model_budget_profile(
                model_id,
                storage_root=None,
                strict=False,
            )
        )

    effective_limit, sections = calculate_budget_slices(
        context_window, max_output_tokens, ratios
    )
    budget = BudgetMetadata(
        total_tokens=0,
        context_window=context_window,
        max_output_tokens=max_output_tokens,
        effective_limit=effective_limit,
        ratios=ratios,
        sections=sections,
    )
    return ContextSidecar(
        session_id=session_id,
        schema_version=1,
        model_id=model_id,
        budget=budget,
    )


def _scan_workspace(root: Path) -> dict[str, int]:
    """Return ``{relative_path: size_bytes}`` for every visible file."""
    out: dict[str, int] = {}
    if not root.exists():
        return out
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        try:
            rel = p.relative_to(root)
        except ValueError:
            continue
        # Skip hidden files and directories (temp, caches).
        if any(part.startswith(".") for part in rel.parts):
            continue
        try:
            out[str(rel).replace("\\", "/")] = p.stat().st_size
        except OSError:
            continue
    return out


def _build_deliverables(
    before: dict[str, int],
    after: dict[str, int],
    root: Path,
) -> tuple[AgentDeliverable, ...]:
    """Compute created/modified files between the two snapshots."""
    out: list[AgentDeliverable] = []
    for rel, size in after.items():
        if before.get(rel) == size:
            continue
        mime, _ = mimetypes.guess_type(rel)
        out.append(
            AgentDeliverable(
                path=rel,
                size_bytes=size,
                mime_type=mime,
            )
        )
    out.sort(key=lambda d: d.path)
    return tuple(out)


def _safe_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


__all__ = ["PeldrunAgentAdapter"]
