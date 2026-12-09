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


logger = logging.getLogger(
    "omweb.automation.adapters.agents.peldrun"
)


_DEFAULT_SYSTEM_PROMPT = (
    "You are peldrun, an autonomous specialist agent. Follow the "
    "user's task faithfully. Use the tools provided. Call the "
    "'terminate' tool ONLY when the entire task is done, with a "
    "concise summary of what was accomplished."
)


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

        # 4. Build AgentSpec.
        system_prompt = (
            request.system_prompt
            if isinstance(request.system_prompt, str)
            and request.system_prompt.strip()
            else _DEFAULT_SYSTEM_PROMPT
        )
        tools_list = ["terminate", "file_saver"]
        for t in request.allowed_tools:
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
            "model_name": request.model_selection.model_id,
            "connection_id": connection.connection_id,
            "base_url": connection.base_url,
            "api_key": connection.api_key,
            "extra_params": dict(connection.extra_params or {}),
        }

        # 7. Resolve custom tools.
        custom_tools = self._resolve_tools(
            request.allowed_tools,
            workspace_root=workspace_root,
            job_id=job_id,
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
        status_map = {
            RunStatus.SUCCESS: "succeeded",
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
    ) -> list[Any]:
        """Resolve tool ids to ``WebToolAdapter`` instances.

        Built-ins (``terminate``, ``file_saver``) are skipped —
        they are constructed by ``core_executor`` itself.
        Unresolvable tools are logged and dropped (never raise —
        a single bad tool id must not fail the whole run).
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
