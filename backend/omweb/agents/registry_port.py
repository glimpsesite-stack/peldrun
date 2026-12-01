# backend/omweb/agents/registry_port.py
"""
Web-side implementations of the Core delegation ports.

Core (``peldrun``) must never import ``omweb``. The multi-agent coordinator
therefore receives everything it needs from the Web layer through
``RunRequest.metadata``:

  * ``agent_registry`` -> ``WebAgentRegistryPort`` (``AgentRegistryPort``):
    resolves a specialist agent id to its EFFECTIVE manifest (identity,
    system prompt, status, tool allowlist) so a delegated child runs with
    the specialist's real persona instead of an empty prompt.
  * ``tool_resolver``  -> callable built by ``build_child_tool_resolver``:
    binds the specialist's authorized tool ids to workspace-isolated
    executable tools via the full platform resolver, so the child gets
    every tool it is entitled to (http_fetch, browser, source control,
    MCP tools, ...) and not only the Core fallback set.

Both objects are created per run by the engine. They hold no mutable state.

Design rules:
  * ``get_agent`` never raises for an unknown agent; it returns ``None``.
  * Control tools (``delegate_task``, ``delegate``, ``terminate``) are never
    exposed in a specialist's tool allowlist.
  * Heavy platform imports are deferred to call time to avoid import cycles
    and to keep this module cheap to import.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Union

logger = logging.getLogger("omweb.agents.registry_port")

# Tools a delegated child must never receive, whatever its manifest says.
_CONTROL_TOOL_IDS = frozenset({"delegate_task", "delegate", "terminate"})

# Agents allowed to delegate; they are not valid delegation targets.
_LEAD_AGENT_IDS = frozenset({"peldrun", "lead", "team_lead"})


def _strip_control_tools(tool_ids: Iterable[Any]) -> List[str]:
    """Return ``tool_ids`` de-duplicated, order preserved, control tools removed."""
    cleaned: List[str] = []
    seen = set()
    for raw in tool_ids or ():
        tid = str(raw or "").strip()
        if not tid or tid in _CONTROL_TOOL_IDS or tid in seen:
            continue
        seen.add(tid)
        cleaned.append(tid)
    return cleaned


class WebAgentRegistryPort:
    """
    ``AgentRegistryPort`` backed by the Web ``agent_registry``.

    The registry is resolved lazily so constructing the port can never fail
    and a registry reload between calls is observed automatically.
    """

    def __init__(self, registry: Optional[Any] = None) -> None:
        self._registry = registry

    def _resolve_registry(self) -> Any:
        if self._registry is not None:
            return self._registry
        from omweb.agents.registry import agent_registry

        return agent_registry

    def get_agent(self, agent_id: str) -> Optional[Dict[str, Any]]:
        """
        Return the effective manifest of ``agent_id`` or ``None`` if unknown.

        The returned dict carries at least ``id``, ``name``, ``status``,
        ``system_prompt`` and ``tools``. ``tools`` is the user-effective tool
        list (manifest tools minus disabled plus extra) with control tools
        removed. Only genuine I/O failures are swallowed, logged and
        reported as ``None``.
        """
        clean_id = str(agent_id or "").strip()
        if not clean_id:
            return None

        registry = self._resolve_registry()
        try:
            from omweb.agents.registry import AgentNotFoundError

            try:
                manifest = dict(registry.get_effective_agent(clean_id))
            except AgentNotFoundError:
                return None
        except Exception as exc:  # noqa: BLE001 - port contract: never raise
            logger.warning(
                "AgentRegistryPort lookup failed for %r: %s", clean_id, exc
            )
            return None

        tools_source: Iterable[Any] = manifest.get("tools") or ()
        try:
            state = registry.get_agent_tools_state(manifest.get("id") or clean_id)
            effective = state.get("effective_tools")
            if isinstance(effective, (list, tuple)):
                tools_source = effective
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "Effective tool state unavailable for %r (%s); using manifest tools.",
                clean_id,
                exc,
            )

        manifest["tools"] = _strip_control_tools(tools_source)
        manifest["status"] = str(manifest.get("status") or "active")
        manifest["system_prompt"] = str(manifest.get("system_prompt") or "")
        return manifest

    def list_specialist_ids(self) -> List[str]:
        """
        Return the sorted ids of ACTIVE agents that can be delegated to.

        Lead agents are excluded: delegating to the lead itself is pointless
        and a child run can never delegate further. Used to give the model an
        actionable error when it names an unknown specialist.
        """
        try:
            agents = list(self._resolve_registry().list_agents() or [])
        except Exception as exc:  # noqa: BLE001
            logger.warning("Specialist enumeration failed: %s", exc)
            return []

        ids: List[str] = []
        for agent in agents:
            if not isinstance(agent, dict):
                continue
            aid = str(agent.get("id") or "").strip()
            if not aid or aid.lower() in _LEAD_AGENT_IDS:
                continue
            if str(agent.get("status") or "active") != "active":
                continue
            ids.append(aid)
        return sorted(set(ids))


def build_agent_registry_port(registry: Optional[Any] = None) -> WebAgentRegistryPort:
    """Create the ``AgentRegistryPort`` injected into ``RunRequest.metadata``."""
    return WebAgentRegistryPort(registry=registry)


def build_child_tool_resolver(
    registry: Optional[Any] = None,
    emitter: Optional[Any] = None,
) -> Callable[..., List[Any]]:
    """
    Build the ``tool_resolver`` callable used by the coordinator.

    The coordinator calls it with keyword arguments
    ``(authorized_tool_ids, workspace_root, run_id, job_id, chat_id,
    project_id, search_config)`` and, on ``TypeError``, retries positionally
    with ``(authorized_tool_ids, workspace_root)``. The returned callable
    supports both forms.

    ``registry`` is the Web ``ToolRegistry`` (defaults to the global one).
    """

    def _resolve_child_tools(
        authorized_tool_ids: Optional[Iterable[str]] = None,
        workspace_root: Union[Path, str, None] = None,
        run_id: Optional[str] = None,
        job_id: Optional[str] = None,
        chat_id: Optional[str] = None,
        project_id: Optional[str] = None,
        search_config: Optional[Dict[str, Any]] = None,
        **_ignored: Any,
    ) -> List[Any]:
        from omweb.adapters.core_adapter_parts.resolve_tool_runtime import (
            resolve_authorized_tools,
        )

        if workspace_root is None:
            raise ValueError("workspace_root is required to resolve child tools.")

        return resolve_authorized_tools(
            authorized_tool_ids or (),
            workspace_root,
            registry,
            emitter,
            run_id=str(run_id) if run_id is not None else None,
            job_id=job_id,
            session_id=chat_id,
            chat_id=chat_id,
            project_id=project_id,
            search_config=search_config,
        )

    return _resolve_child_tools


__all__ = [
    "WebAgentRegistryPort",
    "build_agent_registry_port",
    "build_child_tool_resolver",
]
