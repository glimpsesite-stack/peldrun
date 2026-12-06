"""
backend/omweb/engines/peldrun_engine.py

PELDRUN Native Embedded Execution Engine.
Executes autonomous workflows by delegating to peldrun-core via RunRequest.
Integrates ContextManager to enforce strict isolation between persistent history
and LLM context.

Design principle: Each agent's manifest is authoritative. The engine does not
impose tool-calling policies, loop detection, watchdogs, or artificial limits.
The agent's own system_prompt, tools list, and max_steps govern its behavior.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import logging
import os
from pathlib import Path
import time
from typing import Any, Dict, List, Optional, Set, Tuple
import uuid

from .base import EngineRunContext, ExecutionEngine

# Project-scoped prompt blocks (user instructions + knowledge listing).
# Kept as a lazy module-level import so that a broken project metadata
# subsystem cannot block the engine from importing. The builders
# themselves never raise (see project_prompting.py), so this is only
# about import-time safety.
from omweb.projects.project_prompting import (
    append_block,
    build_project_prompt_blocks,
)

# Core Public Boundary Imports
#
# [B14 FIX] ``ContextManager`` is intentionally NOT imported here.
# PeldrunEngine no longer assembles the LLM message list — that is
# the sole responsibility of ``CoreRuntimeExecutor.execute`` (see
# ``peldrun/runtime/executor.py``). Building it here as well caused
# the historical "two context builds" drift (B14): the engine used
# ``include_execution=False`` while the executor used
# ``include_execution=True``, producing a metadata preview that
# diverged from what the model actually saw. The engine now passes
# ONLY raw inputs (prompt, sidecar, project_rules, system_prompt)
# and lets the executor be the single source of truth.
from peldrun.context.generative_ui import build_generative_ui_prompt
from peldrun.context.sidecar import build_context_sidecar
from peldrun.events.schema import EventType, PeldrunEvent
from peldrun.runtime.contract import (
    AgentSpec,
    DelegationBudget,
    RunRequest,
    RunStatus,
    WorkspaceContext,
)
from peldrun.runtime.executor import core_executor
from peldrun.runtime.pricing_store import NANO_USD_PER_USD
from peldrun.tools.builtins.human_input import HumanInputRegistry

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Delegation (Team Lead) helpers
# ---------------------------------------------------------------------------

# Agent identifiers allowed to delegate. Must stay aligned with
# ``is_lead_agent`` in ``peldrun.runtime.executor.CoreRuntimeExecutor.execute``.
_DELEGATION_LEAD_AGENT_IDS = frozenset({"peldrun", "lead", "team_lead"})

# ``delegate_task`` tool settings that map 1:1 onto ``DelegationBudget``.
_DELEGATION_BUDGET_KEYS = (
    "max_steps",
    "max_total_tokens",
    "max_cost_nano_usd",
    "timeout_seconds",
    "max_child_runs",
    "max_parallel_children",
)


def _is_delegation_lead_agent(agent_id: Optional[str]) -> bool:
    """Return True when ``agent_id`` identifies the Team Lead agent."""
    return str(agent_id or "").lower().strip() in _DELEGATION_LEAD_AGENT_IDS


# [FIX-OBSOLETE-DEFAULT-MIGRATION] Historical defaults that used to be
# baked into ``DelegationBudget`` and into the ``delegate_task`` tool
# settings schema, and which MUST NOT continue to influence runs when
# found persisting in a user's ``tool_settings.json``.
#
# These values were removed from the model's defaults for the reasons
# documented on ``DelegationBudget`` in ``peldrun.runtime.contract``:
# a hardcoded 12,000-token ceiling silently truncates any child running
# against a model with a larger context window (DeepSeek-flash: 64k,
# Gemini: 1M, ...), producing spurious TOKEN_BUDGET_EXCEEDED failures
# mid-task with no actionable signal to the operator.
#
# The migration strategy below is deliberately narrow:
#
#   * ONLY obsolete DEFAULTS are filtered out -- i.e. values equal to
#     the exact number the retired schema used to suggest.
#   * A user who genuinely wants a 12,000-token cap can still set it
#     via the ``delegate_task`` tool settings AFTER saving a different
#     value once (the next save will no longer match the filter).
#   * Extra keys not in the filter are passed through verbatim -- we
#     do NOT guess.
#
# This is a one-time migration for values persisted by the pre-fix
# schema; it is not a general-purpose "ignore the operator" mechanism.
# If a new default is retired in the future, add it to this dict.
_OBSOLETE_DELEGATION_DEFAULTS: Dict[str, Any] = {
    "max_total_tokens": 12_000,
}


def _filter_obsolete_delegation_defaults(
    raw: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Drop entries from ``raw`` whose value matches a retired
    ``DelegationBudget`` default. See
    ``_OBSOLETE_DELEGATION_DEFAULTS`` for the exact list and the
    migration rationale.
    """
    if not raw:
        return raw
    cleaned: Dict[str, Any] = {}
    for key, value in raw.items():
        retired = _OBSOLETE_DELEGATION_DEFAULTS.get(key, object())
        if retired is not object() and value == retired:
            logger.info(
                "Ignoring retired DelegateBudget default for %r "
                "(value=%r matches a removed hardcoded default). "
                "The active model's real capacity governs the "
                "child's cumulative token usage unless the operator "
                "sets an explicit cap.",
                key,
                value,
            )
            continue
        cleaned[key] = value
    return cleaned


def _build_delegation_budget(settings: Optional[Dict[str, Any]]) -> DelegationBudget:
    """
    Build the child-run budget from the ``delegate_task`` tool settings.

    Unknown or missing keys fall back to ``DelegationBudget`` defaults.
    Invalid values never abort the run: the safe defaults are used instead.

    Migration behavior
    ------------------
    Values from ``_OBSOLETE_DELEGATION_DEFAULTS`` are stripped from the
    source dict before the model is instantiated. This neutralises the
    12,000-token ceiling that older ``tool_settings.json`` files carry
    without forcing the operator to clear it manually -- and without
    breaking any operator who intentionally set a different cap.
    """
    source = settings if isinstance(settings, dict) else {}
    raw = {
        key: source[key]
        for key in _DELEGATION_BUDGET_KEYS
        if source.get(key) is not None
    }
    raw = _filter_obsolete_delegation_defaults(raw)
    try:
        return DelegationBudget(**raw)
    except Exception as exc:  # noqa: BLE001 - never abort a run on bad settings
        logger.warning(
            "Invalid delegate_task budget settings %r (%s); using defaults.",
            raw,
            exc,
        )
        return DelegationBudget()


# ---------------------------------------------------------------------------
# Image search observation parsing (agent mode)
# ---------------------------------------------------------------------------
#
# In agent mode, image_search runs as a core tool and its result arrives
# here as a stringified OBSERVATION event. The structured image metadata
# (image_url, thumbnail_url, width, height) is not carried through the
# event payload, so we re-extract it by parsing the tool's deterministic
# markdown output.
#
# The output format is generated by peldrun/tools/builtins/image_search.py:
#
#   ## Image Search Results for 'QUERY'
#   *(via PROVIDER | N image(s) | Xms | est. $Y)*
#
#   1. **TITLE** (WxH)
#      - **Image URL:** https://...
#      - **Thumbnail:** https://...
#      - **Source Page:** https://...
#      - **Host:** example.com
#
#   2. **TITLE2** ...
#
# Parsing is best-effort: if the format changes, only the gallery
# preview is affected - the agent still sees the full text observation.

import re as _re

_IMAGE_HEADER_RE = _re.compile(
    r"##\s+Image Search Results for\s+'(?P<query>.+?)'",
    _re.IGNORECASE,
)

_IMAGE_PROVIDER_RE = _re.compile(
    r"\*\(via\s+(?P<provider>[^|]+?)\s*\|",
    _re.IGNORECASE,
)

_IMAGE_ENTRY_RE = _re.compile(
    r"^\d+\.\s+\*\*(?P<title>.+?)\*\*"
    r"(?:\s+\((?P<width>\d+)x(?P<height>\d+)\))?"
    r"\n\s+-\s+\*\*Image URL:\*\*\s+(?P<image_url>\S+)"
    r"(?:\n\s+-\s+\*\*Thumbnail:\*\*\s+(?P<thumb_url>\S+))?"
    r"(?:\n\s+-\s+\*\*Source Page:\*\*\s+(?P<source_url>\S+))?"
    r"(?:\n\s+-\s+\*\*Host:\*\*\s+(?P<host>\S+))?",
    _re.MULTILINE,
)


def _parse_image_search_observation(text: str) -> List[Dict[str, Any]]:
    """
    Extract structured image records from image_search's markdown output.
    Returns an empty list when the text does not look like image results.

    Detection is header-based (``## Image Search Results``) rather than
    marker-based so that future per-entry field changes — e.g. adding
    ``Local Image Path`` after ``Image URL`` when auto_download is on —
    do not silently break the gallery. The regex itself returns [] if
    it cannot extract at least one entry, which safely no-ops on any
    observation that does not carry image data.
    """
    if not text or "## Image Search Results" not in text:
        return []

    out: List[Dict[str, Any]] = []
    for match in _IMAGE_ENTRY_RE.finditer(text):
        title = (match.group("title") or "").strip()
        image_url = (match.group("image_url") or "").strip()
        if not title or not image_url:
            continue

        thumb = (match.group("thumb_url") or "").strip()
        src_page = (match.group("source_url") or "").strip()
        src_host = (match.group("host") or "").strip()

        def _to_int(v: Optional[str]) -> Optional[int]:
            if not v:
                return None
            try:
                n = int(v)
                return n if n > 0 else None
            except (TypeError, ValueError):
                return None

        out.append(
            {
                "title": title,
                "image_url": image_url,
                "thumbnail_url": thumb or None,
                "source_url": src_page or None,
                "width": _to_int(match.group("width")),
                "height": _to_int(match.group("height")),
                "source": src_host or None,
            }
        )

    return out


def _is_proxy_url(url: str) -> bool:
    """
    Return True when the URL is already a PELDRUN image-proxy link.

    ``image_search.py`` emits proxied URLs in ``**Image URL:**`` (so
    the agent can download via the proxy). By the time the parser runs
    here, we must detect this case and NOT re-wrap the URL — doing so
    would produce ``/api/search/image-proxy?url=http://127.0.0.1:8088/
    api/search/image-proxy?...`` which the SSRF guard correctly rejects
    (127.0.0.1 is a private host).
    """
    return bool(url) and isinstance(url, str) and "/api/search/image-proxy" in url


def _extract_proxy_path(url: str) -> str:
    """
    Extract the ``/api/search/image-proxy?...`` portion from a full
    proxy URL (e.g. ``http://127.0.0.1:8088/api/search/image-proxy?
    url=...``). Returns the URL unchanged when no proxy path is found.

    Returning the relative path (not the absolute URL) keeps the
    frontend portable: the browser resolves it against the current
    origin, which works via the next.js ``/api/*`` rewrite regardless
    of whether the app is loaded from ``localhost``, a LAN IP, or a
    reverse-proxied hostname.
    """
    if not url:
        return url
    idx = url.find("/api/search/image-proxy")
    if idx >= 0:
        return url[idx:]
    return url


def _extract_query_from_observation(text: str) -> Optional[str]:
    m = _IMAGE_HEADER_RE.search(text)
    return m.group("query").strip() if m else None


def _extract_provider_from_observation(text: str) -> Optional[str]:
    m = _IMAGE_PROVIDER_RE.search(text)
    return m.group("provider").strip() if m else None


# ---------------------------------------------------------------------------
# Tool-call leak detection
# ---------------------------------------------------------------------------
#
# A "tool-call leak" occurs when the model emits the SYNTAX of a tool
# call as PLAIN TEXT in the final response, instead of invoking the
# tool. This happens most often with:
#
#   * Small or quantized models that confuse the "I should call
#     terminate" intent with "I should write 'terminate(...)' as my
#     message."
#   * Models recovering from an INCOMPLETE_STREAM: the retry path in
#     ``ToolCallAgent`` may produce only a partial tool-call fragment
#     as ``response.content``.
#   * Models that hallucinate the ``terminate`` tool before it is
#     registered and fall back to echoing the syntax.
#
# The result of the leak is that ``run_result.output`` contains
# something like:
#
#     terminate(status="success", message="
#
# or
#
#     done()
#
# — which is not a human-readable answer, and which visually REPLACES
# the real content the model streamed earlier in the turn.
#
# The regex below is intentionally conservative:
#   * Anchored with ``^`` — only a response that STARTS with the
#     syntax is flagged. A legitimate answer that happens to mention
#     "call terminate(...) at the end" is not affected.
#   * Length-capped at 500 chars — a real answer that starts with the
#     tool name and continues with 2KB of prose is not flagged. Only
#     short leaks (which are always malformed fragments) are caught.
#   * Case-insensitive so ``TERMINATE(`` / ``Terminate(`` also match.
#   * The ``done`` alternative is included for backward compatibility
#     with the pre-B3 name.
_TOOL_CALL_LEAK_RE = _re.compile(
    r"^\s*(?:call\s+)?(?:terminate|done)\s*\(",
    _re.IGNORECASE,
)

# Maximum length of a string that can still be classified as a
# tool-call leak. Longer strings are assumed to be prose (a real
# answer that happens to start with the tool name).
_TOOL_CALL_LEAK_MAX_LEN = 500


def _looks_like_tool_call_leak(text: Optional[str]) -> bool:
    """Return True if ``text`` looks like leaked tool-call syntax.

    See the module-level comment above for the full rationale, the
    failure modes this detector closes, and the reasons for each
    constraint in the regex.
    """
    if not text or not isinstance(text, str):
        return False
    stripped = text.strip()
    if not stripped:
        return False
    if len(stripped) > _TOOL_CALL_LEAK_MAX_LEN:
        return False
    return bool(_TOOL_CALL_LEAK_RE.match(stripped))


# ---------------------------------------------------------------------------
# Trailing tool-call leak stripper
# ---------------------------------------------------------------------------
#
# A DIFFERENT failure mode from the one `_looks_like_tool_call_leak`
# addresses: the model writes a full, useful summary, THEN appends a
# trailing "Now calling terminate as requested." sentence followed by
# a JSON code block, THEN separately invokes the tool as a real call.
#
# This is the exact shape GigaChat-3-Pro produces when the model
# transitions from "answering" mode to "calling a tool" mode. The
# JSON block is not actionable — the real tool call already happened —
# but if it leaks into the final answer bubble, the user sees raw
# JSON at the bottom of an otherwise-good response.
#
# Observed shape:
#
#     All three files have been created in the current directory:
#     ... (a real, useful summary) ...
#
#     Now calling terminate as requested.
#
#     ```json
#     {
#       "status": "success",
#       "message": "..."
#     }
#     ```
#
# The regex is INTENTIONALLY narrow: it requires the "Now calling /
# invoking / using <tool> [as requested]" preface. A legitimate answer
# that happens to end with a JSON code block (e.g. "Here is the JSON
# schema we use:\n```json\n{...}\n```") is NOT touched — there is no
# "Now calling..." sentence preceding it.
_TRAILING_TOOL_CALL_BLOCK_RE = _re.compile(
    r"\n+\s*"
    r"(?:Now\s+(?:I\s+(?:will|am\s+going\s+to)\s+)?"
    r"(?:calling|invoking|using)|"
    r"Calling|Invoking|Using)\s+[\w.]+\s+"
    r"(?:as\s+requested\.?|now\.?)?\s*"
    r"```(?:json)?\s*\{[^`]*?\}\s*```\s*$",
    _re.IGNORECASE | _re.DOTALL,
)


def _strip_trailing_tool_call_block(text: Optional[str]) -> str:
    """Remove a trailing "Now calling X..." + JSON block from ``text``.

    Returns ``text`` unchanged (after rstrip) when the pattern is not
    present, so a legitimate answer that happens to end with a JSON
    example cannot be corrupted.

    See the regex comment above for the exact shape this targets.
    """
    if not text or not isinstance(text, str):
        return text or ""
    stripped = _TRAILING_TOOL_CALL_BLOCK_RE.sub("", text)
    return stripped.rstrip()


def _collect_specialist_tool_allowlists(
    enabled_tool_ids: Set[str],
) -> Dict[str, List[str]]:
    """Build a mapping of specialist agent IDs to their effective tool IDs.

    Uses ``get_agent_tools_state`` so user-saved tool overrides
    (disabled_tools / extra_tools) are honoured when an agent delegates
    to a specialist. Falls back to the raw manifest ``tools`` field if
    the effective lookup fails for any agent, so a corrupted settings
    file cannot break delegation discovery.
    """
    specialist_map: Dict[str, List[str]] = {}
    try:
        from omweb.agents.registry import agent_registry

        agents_list: List[Dict[str, Any]] = []
        if hasattr(agent_registry, "list_agents") and callable(agent_registry.list_agents):
            agents_list = list(agent_registry.list_agents() or [])

        for ag in agents_list:
            if not isinstance(ag, dict):
                continue
            ag_id = str(ag.get("id") or "").strip().lower()
            if not ag_id:
                continue

            # Prefer the effective tool list so overrides are honoured.
            tools_source: List[str] = []
            try:
                state = agent_registry.get_agent_tools_state(ag_id)
                tools_source = list(state.get("effective_tools") or [])
            except Exception:
                raw_tools = ag.get("tools")
                tools_source = list(raw_tools) if isinstance(raw_tools, list) else []

            # MCP tool identifiers (``mcp__server__tool`` or
            # ``mcp::server::tool``) must always pass through to the
            # coordinator, because they are not registered in the Web
            # tool registry (`enabled_tool_ids`). The coordinator
            # resolves them at delegation time via `resolve_tool_runtime`
            # → MCP session pool. Filtering on `enabled_tool_ids` alone
            # would silently strip every MCP tool from delegated
            # children.
            filtered: List[str] = []
            seen_specialist_tools: Set[str] = set()
            for raw_t in tools_source:
                t = str(raw_t).strip()
                if not t or t in ("terminate", "delegate_task", "delegate"):
                    continue
                if t in enabled_tool_ids or t.startswith(("mcp__", "mcp::")):
                    if t not in seen_specialist_tools:
                        seen_specialist_tools.add(t)
                        filtered.append(t)

            # ── Expand the specialist's declared MCP servers ─────
            # ``mcp_servers`` on a manifest is a list of *server* ids
            # (e.g. ``["filesystem"]``), not tool ids. Materialise each
            # into the concrete tools it exposes so the coordinator can
            # forward them to the child. We read from the per-server
            # tool cache populated during the parent's run phase (which
            # executes BEFORE this function, so the cache is warm).
            # Cold-cache servers are skipped silently — their tools
            # will be resolved lazily on first invocation by the
            # server-ID expansion path in ``resolve_authorized_tools``.
            try:
                from omweb.extensions.mcp_pool import mcp_session_pool

                effective_manifest = agent_registry.get_effective_agent(ag_id)
                declared_servers = list(
                    effective_manifest.get("effective_mcp_servers")
                    or effective_manifest.get("mcp_servers")
                    or []
                )
                for srv_id in declared_servers:
                    sid = str(srv_id).strip()
                    if not sid:
                        continue
                    cached_tools = mcp_session_pool.get_cached_tools(sid)
                    if not cached_tools:
                        continue
                    for tool_info in cached_tools:
                        remote_name = tool_info.get("name")
                        if not remote_name:
                            continue
                        expanded = f"mcp__{sid}__{remote_name}"
                        if expanded not in seen_specialist_tools:
                            seen_specialist_tools.add(expanded)
                            filtered.append(expanded)
            except Exception as expansion_exc:
                logger.debug(
                    "Specialist MCP server expansion for '%s' skipped: %s",
                    ag_id,
                    expansion_exc,
                )

            specialist_map[ag_id] = filtered
    except Exception as exc:
        logger.debug("Specialist tool allowlist discovery notice: %s", exc)

    return specialist_map


# ---------------------------------------------------------------------------
# MCP per-chat authentication helpers
# ---------------------------------------------------------------------------
#
# The engine no longer enforces MCP auth eagerly. It resolves whatever
# per-chat credentials the user has ALREADY recorded so that tool
# discovery works with the correct auth context, and defers enforcement
# to the MCP tool executor in resolve_tool_runtime.py — see
# _mcp_tool_executor. That design makes "hi" work without opening the
# auth modal, while still prompting correctly the moment the agent
# actually tries to use an MCP tool.
#
# The helper below is pure and side-effect free. All SSE emission,
# job-failure signalling, and run cancellation live in:
#   * omweb.extensions.mcp_auth_state   (state registry)
#   * omweb.adapters.core_adapter_parts.resolve_tool_runtime (lazy gate)
# ---------------------------------------------------------------------------


def _resolve_mcp_env_optional(
    *,
    chat_id: str,
    server_id: str,
) -> Optional[Dict[str, str]]:
    """
    Return the per-chat env override for an MCP server, or None.

    Unlike `_ensure_mcp_auth`, this function has NO side effects: it
    does not emit SSE events, does not fail the job, and does not
    raise. It simply reports what credentials (if any) the user has
    already recorded for this chat.

    Used only for tool *discovery* so the agent sees the correct
    tool list. Auth enforcement happens lazily inside the MCP tool
    executor at invocation time.

    Returns:
      * The env dict (with OAuth meta-keys when applicable) if the
        user recorded "custom" or "ephemeral" credentials.
      * None if there is no decision, or the decision was "use_global"
        (the caller should then fall back to settings_manager).
    """
    from omweb.extensions.chat_mcp_auth import (
        MODE_CUSTOM,
        MODE_EPHEMERAL,
        get_chat_mcp_auth_store,
    )

    store = get_chat_mcp_auth_store()
    mode = store.get_mode(chat_id, server_id)

    if mode == MODE_CUSTOM:
        env = store.get_env(chat_id, server_id) or {}
        oauth = store.get_oauth_tokens(chat_id, server_id)
        if isinstance(oauth, dict) and oauth.get("access_token"):
            env = dict(env)
            env["_oauth_access_token"] = str(oauth["access_token"])
            env["_oauth_token_type"] = str(
                oauth.get("token_type") or "Bearer"
            )
        return env or None

    if mode == MODE_EPHEMERAL:
        env = store.get_ephemeral(chat_id, server_id) or {}
        oauth = store.get_ephemeral_oauth(chat_id, server_id)
        if isinstance(oauth, dict) and oauth.get("access_token"):
            env = dict(env)
            env["_oauth_access_token"] = str(oauth["access_token"])
            env["_oauth_token_type"] = str(
                oauth.get("token_type") or "Bearer"
            )
        return env or None

    return None


# ---------------------------------------------------------------------------
# Tool Output Streaming feature flag
# ---------------------------------------------------------------------------
def _is_tool_output_streaming_enabled() -> bool:
    """
    Return True when the Tool Output Streaming feature is enabled.

    Reads directly from the runtime settings store (managed by the UI),
    falling back to the environment variable only if the store is
    unavailable.

    Defense in depth: ``tool_call_agent`` also reads this flag (once at
    agent construction time). When the flag is off, the agent does not
    even create the streaming context -- so these events never reach
    the engine. The engine's own check is a second line of defense
    that catches the case where the flag was toggled between agent
    construction and this run's start: the events are produced by the
    agent but dropped here, keeping the frontend consistent with the
    operator's expressed intent.
    """
    try:
        from omweb.services.runtime_settings import resolve
        return bool(resolve("features", "enable_tool_output_streaming"))
    except Exception:
        raw = os.environ.get("PELDRUN_ENABLE_TOOL_OUTPUT_STREAMING", "").strip().lower()
        return raw in ("1", "true", "yes", "on")


class PeldrunEngine(ExecutionEngine):
    """Isolated Web execution adapter powered by local PELDRUN Core."""

    engine_id: str = "peldrun"

    async def health(self) -> Dict[str, Any]:
        """Perform health and version diagnostics for the embedded PELDRUN runtime."""
        try:
            import peldrun

            return {
                "engine_id": self.engine_id,
                "available": True,
                "embedded": getattr(peldrun, "__is_embedded__", False),
                "version": getattr(peldrun, "__version__", "unknown"),
                "upstream_commit": getattr(peldrun, "__upstream_commit__", "unknown"),
                "package_path": str(Path(peldrun.__file__).resolve().parent),
            }
        except ImportError as err:
            return {
                "engine_id": self.engine_id,
                "available": False,
                "embedded": False,
                "error": f"Failed to import embedded peldrun package: {err}",
            }

    async def run(self, context: EngineRunContext) -> None:
        """Execute autonomous agent workflow through canonical Core boundaries."""
        from omweb.adapters.core_adapter import resolve_tool_runtime
        from omweb.agent_bridge_parts.state import job_scoped_artifacts
        from omweb.agent_bridge_parts.text_utils import sanitize_final_result_text
        from omweb.chat_storage_engine import chat_storage_engine
        from omweb.extensions.mcp_pool import mcp_session_pool
        from omweb.extensions.registry import extension_registry
        from omweb.job_manager import job_manager
        from omweb.project_manager import project_manager
        from omweb.sse_events import SSEEvent, SSEEventType, dispatch_event
        from omweb.tools.registry import tool_registry as web_tool_registry
        # [RESOURCE-MONITOR-FIX] Lazy imports so that a broken monitor
        # subsystem can never prevent the engine from starting. All
        # uses below are wrapped in try/except as defense in depth.
        from omweb.resource_monitor.models import (
            SpanStatus as _SpanStatus,
            SpanType as _SpanType,
        )
        from omweb.services.resource_monitor_service import (
            get_resource_monitor_service as _get_monitor_service,
        )

        job_id = context.job_id
        run_id_str = str(uuid.uuid4())
        prompt = context.prompt
        agent_id = context.agent_id
        active_llm = context.active_llm
        model_name = context.model_name
        provider_name = context.provider_name
        project_dir = context.project_dir
        chat_id = context.chat_id or f"chat_{job_id}"

        # ── Resolve the effective workspace path from project metadata ──
        #
        # The engine MUST honour ``project.workspace_path``. The caller
        # (dispatcher) sets ``context.project_dir`` before this method
        # runs, but that value is derived from a chat-scoped or default
        # internal path and does NOT reflect the project's configured
        # workspace. Without this override, agent-generated files
        # always land in the internal project directory regardless of
        # ``workspace_type``, which defeats the entire external-workspace
        # feature.
        #
        # Resolution rules:
        #   * ``workspace_type == "external"`` and ``workspace_path`` set
        #     → use that absolute path. The directory is created if it
        #     does not exist so the first tool call never fails.
        #   * Otherwise → fall back to the canonical internal path
        #     ``storage/projects/{project_id}/workspace``. This matches
        #     ``projects.py::_get_project_workspace_path`` exactly, so
        #     the API and the engine agree on ONE location.
        #
        # The override is applied unconditionally: ``context.project_dir``
        # is still used as a last-resort fallback if the project metadata
        # lookup fails, preserving prior behaviour for legacy setups that
        # have no project entry at all (default_project).
        _engine_project_id = str(
            (context.manifest or {}).get("project_id") or "default_project"
        )
        try:
            from omweb.project_manager import project_manager as _pm
            _project_meta = _pm.get_project(_engine_project_id) or {}
        except Exception:
            _project_meta = {}

        _ws_type = (_project_meta.get("workspace_type") or "internal").lower()
        _ws_configured = (_project_meta.get("workspace_path") or "").strip()

        if _ws_type == "external" and _ws_configured:
            _resolved_ws = Path(_ws_configured).expanduser()
        elif _engine_project_id and _engine_project_id != "default_project":
            _resolved_ws = (
                Path(_pm.storage_dir) / "projects" / _engine_project_id / "workspace"
            )
        else:
            # No project context — keep whatever the caller provided.
            _resolved_ws = Path(project_dir)

        try:
            _resolved_ws.mkdir(parents=True, exist_ok=True)
        except OSError as _ws_err:
            logger.warning(
                "[ENGINE PELDRUN] Could not create workspace %s for "
                "project %s (falling back to project_dir): %s",
                _resolved_ws,
                _engine_project_id,
                _ws_err,
            )
            _resolved_ws = Path(project_dir)

        project_dir = _resolved_ws

        # Tool Output Streaming: read once at run start (see the helper's
        # docstring for why we do not read this per-event). When disabled,
        # TOOL_OUTPUT / TOOL_PROGRESS events are dropped at this layer even
        # if a producer emits them anyway -- defense in depth against the
        # agent's own feature flag.
        streaming_enabled = _is_tool_output_streaming_enabled()
        logger.info(
            "[ENGINE PELDRUN] Tool output streaming for job %s: %s",
            job_id,
            "enabled" if streaming_enabled else "disabled",
        )

        # [RESOURCE-MONITOR-FIX] Acquire the monitor service and mark
        # the run RUNNING. The run was already registered in PENDING
        # by start_run.py; without this call the transition to RUNNING
        # never happens and no spans can be attached to it, which is
        # the root cause of "No tool calls recorded for this run".
        #
        # Failure modes are handled per-stage so that a transient
        # error in one stage does not disable the others:
        #   * get_service fails  -> _monitor is None (all uses skip)
        #   * start_run fails    -> _monitor kept alive (span/terminal
        #                           calls may still succeed and are
        #                           independently try/except'd)
        _monitor = None
        try:
            _monitor = _get_monitor_service()
        except Exception as _get_exc:
            logger.warning(
                "[RESOURCE-MONITOR] get_service failed for job %s: %s",
                job_id,
                _get_exc,
            )
            _monitor = None

        # [RESOURCE-MONITOR-FIX] Run lifecycle transitions
        # (start/complete/fail/cancel) are owned by the dispatcher
        # (`omweb.agent_bridge_parts.dispatcher._safe_monitor_*_run`)
        # which wraps this engine and also covers the chat-only path
        # (`run_direct_chat`). Do NOT duplicate those calls here: a
        # second `start_run` re-captures the baseline RSS from a
        # later point, hiding the first phase of memory growth.
        #
        # This engine owns ONLY span lifecycle:
        #   start_span(TOOL_CALL) on TOOL_CALL events,
        #   end_span(COMPLETED|FAILED) on OBSERVATION events.

        # [RESOURCE-MONITOR-FIX] Active tool-call spans keyed by the
        # event's tool_call_id, with tool_name as fallback. Used to
        # close the correct span when the matching OBSERVATION event
        # arrives, including cases where one step invokes multiple
        # tools (parallel tool calls).
        _active_tool_spans: Dict[str, str] = {}

        # Use get_effective_agent so user-saved settings from the Store
        # settings modal (max_steps) are merged into the manifest before
        # the runtime sees it. Only keys declared in
        # settings.schema.properties are eligible for override; identity
        # fields (system_prompt, tools, name, status) are always preserved.
        # Falls back to the raw context manifest if the registry is
        # unavailable so a broken registry never blocks execution.
        manifest = context.manifest
        try:
            from omweb.agents.registry import agent_registry as _agent_registry
            manifest = _agent_registry.get_effective_agent(agent_id)
        except Exception as _eff_err:
            logger.debug(
                "Effective agent manifest lookup failed for %r: %s. "
                "Falling back to raw context manifest.",
                agent_id,
                _eff_err,
            )

        project_id = str(manifest.get("project_id") or "default_project")

        print(f"\n[ENGINE PELDRUN] >>> Starting Task Execution for Job: {job_id} (Chat: {chat_id}) <<<")

        job_scoped_artifacts.setdefault(job_id, [])
        if chat_id:
            job_scoped_artifacts.setdefault(chat_id, [])

        ws_path = project_dir.resolve()
        ws_path_str = str(ws_path)

        def _scan_workspace_files() -> Dict[str, Path]:
            scanned: Dict[str, Path] = {}
            if not project_dir.exists():
                return scanned
            for file_path in project_dir.rglob("*"):
                if file_path.is_file():
                    rel_parts = file_path.relative_to(project_dir).parts
                    if any(part.startswith(".") for part in rel_parts):
                        continue
                    canonical_rel = str(file_path.relative_to(project_dir)).replace("\\", "/")
                    scanned[canonical_rel] = file_path
            return scanned

        files_baseline: Dict[str, Path] = _scan_workspace_files()
        known_artifact_paths: Set[str] = set(files_baseline.keys())
        latest_meaningful_thought: str = ""
        # Accumulated user-visible content, streamed via EventType.CHUNK.
        # Kept separate from ``latest_meaningful_thought`` (reasoning) so
        # the final message is built from the actual response, not from
        # internal chain-of-thought fragments. Falls back to
        # ``latest_meaningful_thought`` only when the stream produced no
        # content at all (non-streaming providers, provider errors).
        accumulated_content: str = ""

        max_steps = int(manifest.get("max_steps") or 30)
        base_system_prompt = manifest.get(
            "system_prompt",
            "You are peldrun, an all-around autonomous specialist agent.",
        )

        # Manifest system_prompt is authoritative. The engine only adds
        # operational guidance common to all agents.
        # [SOFT-COMPLETION DIRECTIVE] Balanced termination contract.
        #
        # The original directive here ("Printing questions as plain text
        # without a tool call terminates execution") was factually wrong
        # after Phase C: a text-only response does NOT end the task, it
        # triggers a reminder and (after retries) a confusing FAILED
        # state. See ``tool_call_agent.step`` for the runtime behavior.
        #
        # The FIRST revision attempt ("Every successful response MUST
        # include a terminate call") was ALSO wrong: it made the model
        # terminate after individual tool results, ending multi-step
        # tasks prematurely. That is worse than the original bug.
        #
        # This directive is the balanced middle ground:
        #
        #   * terminate is required to complete the TASK, not each STEP;
        #   * after a successful tool call, the model must CONTINUE, not
        #     terminate — explicitly stated in rule 4;
        #   * for purely conversational inputs (greeting, simple
        #     question), a text-only reply is the correct answer and the
        #     runtime accepts it as completion (see the
        #     ``_any_tool_executed`` branch in ``tool_call_agent.step``);
        #   * the framework trusts the model's choice: if it terminates
        #     early on a complex task, that is a model quality issue,
        #     not a framework failure — we do not second-guess.
        system_prompt = (
            f"{base_system_prompt}\n\n"
            f"[OPERATIONAL DIRECTIVE]\n"
            f"1. Termination Contract: You run inside an automated "
            f"agent loop. Call the 'terminate' tool ONLY when the "
            f"ENTIRE user task is fully completed (or has failed and "
            f"cannot proceed). 'terminate' signals TASK completion, "
            f"NOT step completion.\n"
            f"   • Task-complete: summarize the deliverable AND call "
            f"terminate(status=\"success\", message=\"<summary>\") in "
            f"the SAME response.\n"
            f"   • Task-failure: call terminate(status=\"failure\", "
            f"message=\"<specific reason>\").\n"
            f"   • Simple greeting or conversational reply (no tools "
            f"needed): just reply with the text. The runtime treats "
            f"a text-only response as the final answer when no tools "
            f"have been used — no terminate call is required.\n"
            f"2. Human Interaction: To ask the user a question or wait "
            f"for input, invoke the 'ask_human' tool. Do NOT print the "
            f"question as plain text.\n"
            f"3. Task Scope Sovereignty: Satisfy the user's objective "
            f"faithfully. Do not invent a need to create files or "
            f"write code unless commanded.\n"
            f"4. Iterative Progress: After each successful tool call, "
            f"CONTINUE to the next step. Do NOT call 'terminate' after "
            f"individual tool results. Only call 'terminate' when the "
            f"whole task is done (see rule 1).\n"
            f"5. Tool Selection: Use the tools best suited to each "
            f"step. The list of available tools is defined by your "
            f"manifest."
        )

        project_rules = (
            "1. User Directive Sovereignty: Follow USER TASK instructions strictly.\n"
            "2. Workspace Operations: Current working directory is already the workspace "
            "root. Use relative paths.\n"
            "3. Task Conclusion: Ensure all parts of the user request are satisfied "
            "before calling 'terminate'."
        )

        # === Project Instructions + Knowledge Base Injection ===
        # Injected between the fixed operational directive and the
        # Generative UI block so that the resulting order is:
        #   agent prompt > operational directive > user project blocks
        #   > Generative UI > MCP access > skills.
        # `project_dir` is already the resolved workspace here (assigned
        # from `_resolved_ws` earlier in this method), matching the
        # canonical path that `_get_project_workspace_path` returns, so
        # the knowledge listing points at the same folder the agent's
        # file tools will read from.
        #
        # The builders never raise: a failure in the knowledge folder
        # listing is logged by `project_prompting` and the run proceeds
        # without the block. Empty result (default project, feature
        # disabled, or no files) leaves `system_prompt` untouched.
        _project_blocks = build_project_prompt_blocks(
            _engine_project_id,
            _project_meta,
            project_dir,
            include_knowledge=True,
        )
        if _project_blocks:
            logger.info(
                "[ENGINE PELDRUN] project prompt blocks injected for %s (%d chars)",
                _engine_project_id,
                len(_project_blocks),
            )
        system_prompt = append_block(system_prompt, _project_blocks)

        # === Generative UI Directive Injection ===
        genui_cfg = active_llm.get("generative_ui") if active_llm else None
        if genui_cfg and genui_cfg.get("enabled"):
            genui_directive = build_generative_ui_prompt(genui_cfg)
            if genui_directive:
                system_prompt = system_prompt.rstrip() + "\n\n" + genui_directive

        # 1. Resolve & Refresh Context Sidecar from disk
        session_dir = project_manager.chats_dir / chat_id
        sidecar = chat_storage_engine.get_sidecar_object(chat_id)
        if not sidecar:
            chat_data = project_manager.get_chat(chat_id) or project_manager.get_chat(job_id) or {}
            sidecar = build_context_sidecar(
                session_id=chat_id,
                session_data=chat_data,
                model_id=model_name,
                storage_root=project_manager.storage_dir,
            )

        # 2. Context assembly is DEFERRED to CoreRuntimeExecutor.
        #
        # [B14 FIX] Prior to this change, PeldrunEngine built the LLM
        # message list here (via ``ContextManager.build_messages``)
        # AND forwarded it in ``run_metadata["context_messages"]``,
        # while ``CoreRuntimeExecutor.execute`` ALSO built its own
        # list from the same sidecar/prompt/project_rules. The two
        # builds used different ``include_execution`` flags
        # (False here, True in the executor), so any UI surface that
        # rendered the metadata copy showed a different message list
        # from what the model actually received. This was B14 in the
        # execution repair plan.
        #
        # The executor is now the SOLE context builder. This method
        # forwards only the raw inputs it already has:
        #
        #   * ``run_request.prompt``               — the user's task
        #   * ``run_request.context_sidecar``      — sidecar object
        #   * ``run_request.project_rules``        — rules block
        #   * ``run_request.agent_spec.system_prompt`` — system directive
        #
        # ``CoreRuntimeExecutor.execute`` calls
        # ``ContextManager.build_messages`` exactly once with
        # ``include_execution=True``, logs the resulting budget, and
        # hands the list to ``ToolCallAgent``. There is no second
        # build anywhere in the pipeline.
        #
        # The observability log line below is preserved for
        # operators, but it now records what the ENGINE is passing
        # to the executor (input sizes), not a duplicated build.
        logger.info(
            "[CONTEXT DEFERRED] Engine will delegate context assembly "
            "to CoreRuntimeExecutor for job %s "
            "(prompt=%d chars, project_rules=%d chars, sidecar=%s).",
            job_id,
            len(prompt or ""),
            len(project_rules or ""),
            "present" if sidecar is not None else "absent",
        )

        # 3. Resolve custom Web tools to adapt into Core tools
        #
        # The effective manifest may carry ``disabled_tools`` and
        # ``extra_tools`` when the agent declares
        # ``settings.tools_editable = true``. Apply them here so both the
        # AgentSpec (tools exposed to the LLM) and the adapter list
        # (tools invokable at runtime) reflect the user's selection.
        #
        # Precedence for a tool ID:
        #   1. If it is in ``disabled_tools`` → excluded.
        #   2. Otherwise kept from the manifest baseline.
        #   3. Any ``extra_tools`` entry is appended if not already
        #      present. Deduplication prevents double-resolution when the
        #      user re-adds a tool already in the manifest.
        manifest_tools = list(manifest.get("tools", []))
        disabled_tools = set(manifest.get("disabled_tools") or [])
        extra_tools = list(manifest.get("extra_tools") or [])

        requested_tools: List[str] = [
            t for t in manifest_tools if t not in disabled_tools
        ]
        for t in extra_tools:
            if t not in requested_tools:
                requested_tools.append(t)

        # 'terminate' is a Core built-in; it must be present in
        # AgentSpec.tools so Core exposes it to the LLM.
        if "terminate" not in requested_tools:
            requested_tools.append("terminate")

        available_web_tools = {
            t["id"]: t
            for t in web_tool_registry.list_tools()
            if t.get("is_enabled", True) and t.get("enabled", True) is not False
        }

        # ── Team Lead delegation gating ─────────────────────────────
        # ``delegate_task`` is a Core-native tool: CoreRuntimeExecutor
        # builds it per run (it needs a live coordinator). The Web layer
        # only decides WHETHER delegation is active for this run:
        #   * the agent must be the Team Lead,
        #   * the user must not have disabled the tool for the agent,
        #   * the tool must be enabled globally in the tool registry.
        # When active, the tool id is advertised in AgentSpec.tools; when
        # not, it is stripped so the LLM is never told about a tool it
        # cannot call.
        # Per-run policy from the composer. ``None`` (field absent) keeps
        # the legacy behavior so automation and older clients are
        # unaffected. A present dict with ``enabled=False`` explicitly
        # disables delegation for this run even when the agent manifest
        # and the tool registry would otherwise permit it.
        _delegation_cfg = (
            active_llm.get("delegation")
            if isinstance(active_llm.get("delegation"), dict)
            else None
        )
        _delegation_run_enabled = (
            True
            if _delegation_cfg is None
            else bool(_delegation_cfg.get("enabled"))
        )
        _delegation_active = (
            _is_delegation_lead_agent(agent_id)
            and _delegation_run_enabled
            and "delegate_task" not in disabled_tools
            and "delegate_task" in available_web_tools
        )
        requested_tools = [t for t in requested_tools if t != "delegate_task"]
        if _delegation_active:
            requested_tools.append("delegate_task")

        adapted_core_tools: List[Any] = []
        resolved_tool_ids: List[str] = []

        try:
            resolve_sig = inspect.signature(resolve_tool_runtime)
            resolve_params = resolve_sig.parameters
            accepts_context_kw = (
                "run_id" in resolve_params
                or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in resolve_params.values())
            )
        except (TypeError, ValueError):
            accepts_context_kw = False

        for req_tool in list(requested_tools):
            # 'terminate' and 'file_saver' are Core built-ins; 'mcp' is a
            # discovery marker (not an invokable tool). Do not inject custom
            # executors for them, but keep terminate/file_saver in AgentSpec.tools.
            if req_tool in ("terminate", "file_saver", "delegate_task", "mcp"):
                continue

            # MCP tool identifiers are resolved dynamically by
            # `resolve_tool_runtime` — they are NOT registered in the
            # Web tool registry. Bypass the `available_web_tools`
            # filter for them so an MCP tool explicitly placed in
            # `extra_tools` actually gets materialised. Without this
            # branch, user-added MCP tool ids would vanish silently
            # from AgentSpec.tools — the LLM would be told the tool
            # does not exist even though the user just added it.
            is_mcp_tool = req_tool.startswith(("mcp__", "mcp::"))
            if not is_mcp_tool and req_tool not in available_web_tools:
                continue

            t_meta = (
                available_web_tools[req_tool]
                if not is_mcp_tool
                else {
                    "id": req_tool,
                    "name": req_tool,
                    "description": f"MCP tool '{req_tool}' resolved at runtime.",
                    "parameters": {"type": "object", "properties": {}},
                }
            )
            try:
                if accepts_context_kw:
                    adapter = resolve_tool_runtime(
                        tool_id=req_tool,
                        tool_meta=t_meta,
                        workspace_root=ws_path,
                        registry=web_tool_registry,
                        run_id=run_id_str,
                        job_id=job_id,
                        session_id=chat_id,
                        chat_id=chat_id,
                        project_id=project_id,
                    )
                else:
                    adapter = resolve_tool_runtime(
                        tool_id=req_tool,
                        tool_meta=t_meta,
                        workspace_root=ws_path,
                        registry=web_tool_registry,
                    )
                adapted_core_tools.append(adapter)
                resolved_tool_ids.append(req_tool)
            except Exception as tool_resolve_err:
                logger.warning(
                    "Failed to resolve tool %r for job %s: %s",
                    req_tool,
                    job_id,
                    tool_resolve_err,
                )

        # ── MCP Protocol Server Tool Discovery & Registration ─────────
        # The manifest may carry per-agent MCP servers either explicitly
        # (effective_mcp_servers / mcp_servers) or via the generic "mcp"
        # tool marker. We probe each active server for its live tool list
        # and register each remote tool under the canonical name:
        #     mcp__{server_id}__{tool_name}
        # Double underscore is used as a separator because most LLM
        # providers reject "::" in function names.
        effective_mcp_servers = list(
            manifest.get("effective_mcp_servers")
            or manifest.get("mcp_servers")
            or []
        )

        target_mcp_servers: List[Dict[str, Any]] = []
        if effective_mcp_servers:
            for s_id in effective_mcp_servers:
                try:
                    srv = extension_registry.get_effective_server(s_id)
                except Exception as srv_lookup_err:
                    logger.debug(
                        "MCP effective-server lookup failed for %r: %s",
                        s_id,
                        srv_lookup_err,
                    )
                    srv = None
                if srv and srv.get("status") == "active":
                    target_mcp_servers.append(srv)
        elif "mcp" in requested_tools:
            # Baseline compatibility: if the agent declares the generic
            # 'mcp' marker, expose every active MCP server.
            try:
                target_mcp_servers = list(
                    extension_registry.get_active_mcp_servers() or []
                )
            except Exception as mcp_list_err:
                logger.debug(
                    "MCP active-server enumeration failed: %s", mcp_list_err
                )
                target_mcp_servers = []

        # ── Lazy MCP credential resolution (NO pre-flight gate) ────
        #
        # We deliberately do NOT fail the run up-front when an MCP
        # server requires credentials that have not been recorded for
        # this chat. Doing so broke the simple case: sending "hi"
        # through an agent that happens to have an authenticated MCP
        # server bound used to fail immediately without the model
        # ever being called.
        #
        # Instead, credentials are resolved here on a best-effort
        # basis for tool DISCOVERY (so the agent knows which MCP
        # tools it could use), and the actual auth check is deferred
        # to the moment the agent tries to invoke an MCP tool — see
        # ``_mcp_tool_executor`` in resolve_tool_runtime.py.
        #
        # A server that requires auth and has no decision simply
        # contributes no MCP tools to this run. If the user's
        # request genuinely needs them, the agent will try to call
        # one, the executor will detect the missing auth, and the
        # modal will open exactly when it's needed.
        env_overrides: Dict[str, Optional[Dict[str, str]]] = {}
        for srv in target_mcp_servers:
            pre_sid = srv.get("id")
            if not pre_sid:
                continue
            env_overrides[pre_sid] = _resolve_mcp_env_optional(
                chat_id=chat_id,
                server_id=pre_sid,
            )

        # ── MCP subsystem kill-switch ──────────────────────────────
        # When the operator has disabled the entire MCP subsystem in
        # Setup → MCP, skip discovery altogether. `target_mcp_servers`
        # remains non-empty (the registry still knows about the
        # servers), but we treat it as empty for this run so no
        # subprocess is spawned and no MCP tool is advertised to the
        # LLM. Existing chat sessions are unaffected because they
        # already have their credentials resolved.
        try:
            from omweb.extensions.mcp_subsystem_settings import (
                is_enabled as _mcp_subsystem_enabled,
            )

            if not _mcp_subsystem_enabled():
                logger.info(
                    "[MCP DISABLED] Subsystem disabled in settings; "
                    "skipping discovery for job %s.",
                    job_id,
                )
                target_mcp_servers = []
        except Exception as kill_switch_err:  # noqa: BLE001
            logger.debug(
                "Could not read MCP kill-switch state for job %s: %s",
                job_id,
                kill_switch_err,
            )

        # ── Inject MCP access hint into system prompt ─────────────
        # Some models (e.g. GigaChat) hallucinate and refuse to use
        # MCP tools if they see a past "Authentication Required" error
        # in the conversation history. This block explicitly informs
        # the model that it has active, working access to these servers.
        #
        # Additionally, if a server declares a ``usage_hint`` field in
        # its manifest, that hint is appended verbatim — it typically
        # describes a multi-step workflow that the raw tool descriptions
        # do not convey (e.g. WordPress meta-tools: discover → get-info
        # → execute). Without this hint, LLMs either guess wrong tool
        # names or skip the discovery step entirely.
        _authenticated_mcp_servers = []
        _usage_hints: list[str] = []
        if target_mcp_servers:
            from omweb.extensions.chat_mcp_auth import get_chat_mcp_auth_store
            from omweb.extensions.mcp_auth_state import manifest_needs_auth

            _auth_store = get_chat_mcp_auth_store()
            for srv in target_mcp_servers:
                s_id = srv.get("id")
                if not s_id:
                    continue
                mode = _auth_store.get_mode(chat_id, s_id)
                # It is "authenticated" if the user made a choice OR
                # if the server doesn't actually need auth.
                if mode in ("custom", "use_global", "ephemeral") or not manifest_needs_auth(srv):
                    _authenticated_mcp_servers.append(srv.get("name") or s_id)
                    # Collect the per-server usage hint (if any).
                    hint = srv.get("usage_hint")
                    if isinstance(hint, str) and hint.strip():
                        _usage_hints.append(
                            f"[{srv.get('name') or s_id}]\n{hint.strip()}"
                        )

        if _authenticated_mcp_servers:
            _access_block = (
                "\n\n[MCP SERVER ACCESS]\n"
                "You have active, authenticated access to the following MCP servers: "
                + ", ".join(_authenticated_mcp_servers)
                + ".\n"
                "Use their tools freely to accomplish the user's task. "
                "Do NOT refuse to use them or claim you lack access."
            )
            if _usage_hints:
                _access_block += (
                    "\n\n[MCP USAGE HINTS]\n"
                    "Follow these workflows when calling tools from the "
                    "servers below. Do NOT skip the discovery step.\n\n"
                    + "\n\n".join(_usage_hints)
                )
            system_prompt = system_prompt.rstrip() + _access_block



        # Discover tools from every target server CONCURRENTLY. A
        # serial loop here contributed N × probe-timeout to the total
        # pre-task latency, so 3 wedged servers would delay the run
        # by 45-90 seconds before any LLM call happened. The parallel
        # gather caps the total at the slowest probe + a small
        # bounded overhead.
        #
        # We also switch from `probe_connection()` to `get_tools()`:
        #   (a) results are cached per server (TTL 300s) so repeated
        #       runs collapse from O(N) subprocess spawns to O(1)
        #       cached lookups per warm server;
        #   (b) the pooled persistent client is reused across runs
        #       instead of spawning a disposable subprocess per step.
        #
        # The per-chat env_override resolved in the pre-flight gate
        # above is forwarded to get_tools so both the MCP client's
        # credentials and the tool-cache key are scoped to the chat.
        async def _probe_one(
            srv: Dict[str, Any],
        ) -> Tuple[Dict[str, Any], Optional[List[Dict[str, Any]]]]:
            try:
                srv_id_probe = srv.get("id", "")
                tools = await mcp_session_pool.get_tools(
                    server_id=srv_id_probe,
                    manifest=srv,
                    workspace_root=ws_path_str,
                    env_override=env_overrides.get(srv_id_probe),
                )
                return srv, list(tools or [])
            except Exception as exc:
                logger.debug(
                    "MCP tool discovery failed for server %r: %s",
                    srv.get("id"),
                    exc,
                )
                return srv, None

        if target_mcp_servers:
            probe_results = await asyncio.gather(
                *[_probe_one(srv) for srv in target_mcp_servers],
                return_exceptions=False,
            )
        else:
            probe_results = []

        # Materialise discovered tools serially after the parallel probe
        # completes (adapter construction is synchronous and cheap).
        #
        # IMPORTANT: an adapter MUST be successfully constructed before
        # its id is added to `requested_tools`. Otherwise AgentSpec.tools
        # would advertise to the LLM a tool that cannot actually be
        # invoked, producing an opaque "tool not found" at call time.
        for srv, tools in probe_results:
            srv_id = srv.get("id")
            if not srv_id or not tools:
                continue

            for tool_info in tools:
                remote_name = tool_info.get("name")
                if not remote_name:
                    continue

                # ── Per-tool enable filter ────────────────────────
                # Tools the user has explicitly disabled in the
                # "Manage Tools" UI are NOT injected into AgentSpec.
                # This cuts tool-definition tokens substantially on
                # large servers (GitHub: 50+ tools) while keeping the
                # ones the user actually needs.
                #
                # `user_enabled` is always present because tools come
                # from the merged cache (see mcp_tool_cache.merge_tools).
                # The .get(..., True) fallback is defensive only for
                # legacy caches written before this feature shipped.
                if not bool(tool_info.get("user_enabled", True)):
                    logger.debug(
                        "Skipping disabled MCP tool '%s::%s' for job %s",
                        srv_id,
                        remote_name,
                        job_id,
                    )
                    continue

                mcp_tool_id = f"mcp__{srv_id}__{remote_name}"
                if mcp_tool_id in resolved_tool_ids:
                    continue
                try:
                    mcp_adapter = resolve_tool_runtime(
                        tool_id=mcp_tool_id,
                        tool_meta={
                            "id": mcp_tool_id,
                            "name": mcp_tool_id,
                            "description": (
                                f"[{srv.get('name', srv_id)}] "
                                f"{tool_info.get('description', '')}"
                            ).strip(),
                            "parameters": tool_info.get("parameters", {}),
                            "server_id": srv_id,
                            "remote_tool_name": remote_name,
                        },
                        workspace_root=ws_path,
                        registry=web_tool_registry,
                        # job_id and chat_id are required so the
                        # executor can perform lazy per-chat auth
                        # resolution at tool-call time. No env_override
                        # is passed: the executor always checks the
                        # store first, then falls back to global.
                        job_id=job_id,
                        chat_id=chat_id,
                    )
                except Exception as reg_exc:
                    logger.warning(
                        "MCP adapter construction failed for %r on job %s: %s",
                        mcp_tool_id,
                        job_id,
                        reg_exc,
                    )
                    continue

                adapted_core_tools.append(mcp_adapter)
                resolved_tool_ids.append(mcp_tool_id)
                if mcp_tool_id not in requested_tools:
                    requested_tools.append(mcp_tool_id)

        # The 'mcp' marker is a discovery trigger, not an invokable tool;
        # strip it now that concrete MCP tool IDs have been materialized
        # into ``requested_tools`` (which feeds AgentSpec.tools below).
        if "mcp" in requested_tools:
            requested_tools = [t for t in requested_tools if t != "mcp"]

        # ── Skill Injection ─────────────────────────────────────────
        # Merge the agent's assigned skills (from agent_settings.json)
        # with any skills explicitly invoked via /<skill-id> from the
        # chat composer. Invoked skills take priority when the same ID
        # appears in both channels. Each skill contributes a
        # self-delimiting "--- BEGIN SKILL: id@version ---" block that
        # the model can read without ambiguity.
        #
        # A skill that fails to load (missing file, oversized body,
        # security violation) is skipped with a warning; the run
        # continues. This ensures a single broken skill cannot take
        # down a chat.
        #
        # Injection point: right before AgentSpec is constructed, so
        # the skill block lands in `spec.system_prompt` — the value
        # Core rebuilds messages from inside `core_executor.execute`.
        # When progressive disclosure is enabled (default), we inject a
        # compact Catalog block and expose the three skill tools so the
        # model can load only the skill bodies it needs. When disabled,
        # we fall back to the legacy behavior of injecting every
        # assigned skill's full body — useful as an emergency escape
        # hatch and as the exact pre-feature behavior.
        _progressive_disclosure_enabled = os.getenv(
            "PELDRUN_PROGRESSIVE_DISCLOSURE", "true"
        ).lower() in ("1", "true", "yes")

        _skill_injection = None
        try:
            if _progressive_disclosure_enabled:
                from omweb.skills.assignments import (
                    resolve_skill_injection_catalog,
                )

                _skill_injection = resolve_skill_injection_catalog(
                    agent_id=agent_id,
                    invoked_skill_ids=context.invoked_skills or [],
                    user_message=prompt,
                )
                _injection_mode = "catalog"
            else:
                from omweb.skills.assignments import resolve_skill_injection

                _skill_injection = resolve_skill_injection(
                    agent_id=agent_id,
                    invoked_skill_ids=context.invoked_skills or [],
                )
                _injection_mode = "full"

            if _skill_injection.text:
                system_prompt = (
                    system_prompt.rstrip()
                    + "\n\n[SKILL INSTRUCTIONS]\n"
                    + _skill_injection.text
                )
                print(
                    f"[ENGINE PELDRUN] Injected "
                    f"{len(_skill_injection.skills)} skill(s) via "
                    f"{_injection_mode} mode for job {job_id}: "
                    f"{[s['id'] for s in _skill_injection.skills]}"
                )
            for _skill_warn in _skill_injection.warnings:
                logger.warning(
                    "[ENGINE PELDRUN] Skill injection warning for job "
                    "%s: %s",
                    job_id,
                    _skill_warn,
                )
        except Exception as _skill_err:
            logger.warning(
                "[ENGINE PELDRUN] Skill injection failed for job %s: %s. "
                "Continuing without skills.",
                job_id,
                _skill_err,
            )

        # ── Skill tools registration (Progressive Disclosure only) ──
        # When the catalog is injected, the model MUST call one of the
        # three skill tools to fetch a body. We construct the adapters
        # DIRECTLY here (instead of going through resolve_tool_runtime)
        # because the skill tools are not registered as AdapterSpecs
        # and do not live under custom_tools_dir — resolve_tool_runtime
        # would return an adapter with executor=None.
        #
        # The wrapper translates our internal {"ok", "content", ...}
        # return shape into WebToolAdapter's expected
        # {"output", "is_error", "metadata"} shape. This keeps the skill
        # tool modules themselves shape-agnostic and testable in
        # isolation.
        if _progressive_disclosure_enabled:
            try:
                from omweb.adapters.core_adapter import WebToolAdapter
                from omweb.skills.tools import load_skill as _load_skill_mod
                from omweb.skills.tools import (
                    load_sub_skill as _load_sub_skill_mod,
                )
                from omweb.skills.tools import (
                    load_reference as _load_reference_mod,
                )

                def _wrap_skill_tool_executor(execute_fn):
                    """Adapt skill tool result shape to WebToolAdapter."""

                    def _executor(**kwargs):
                        try:
                            result = execute_fn(**kwargs)
                        except Exception as exc:  # noqa: BLE001
                            return {
                                "output": f"Skill tool error: {exc}",
                                "is_error": True,
                                "metadata": {
                                    "code": "SKILL_TOOL_EXCEPTION",
                                },
                            }
                        if not isinstance(result, dict):
                            return {
                                "output": str(result),
                                "is_error": False,
                            }
                        if result.get("ok"):
                            metadata = {
                                k: v
                                for k, v in result.items()
                                if k != "content"
                            }
                            return {
                                "output": result.get("content", ""),
                                "is_error": False,
                                "metadata": metadata,
                            }
                        metadata = {
                            k: v
                            for k, v in result.items()
                            if k not in ("error", "code")
                        }
                        metadata["code"] = result.get("code", "UNKNOWN")
                        return {
                            "output": result.get(
                                "error", "Skill tool failed."
                            ),
                            "is_error": True,
                            "metadata": metadata,
                        }

                    return _executor

                def _make_skill_adapter(tool_module):
                    spec = tool_module.TOOL_SCHEMA["function"]
                    return WebToolAdapter(
                        name=spec["name"],
                        description=spec["description"],
                        parameters=spec["parameters"],
                        executor=_wrap_skill_tool_executor(
                            tool_module.execute
                        ),
                        workspace_root=str(ws_path),
                    )

                _registered_skill_tools: List[str] = []
                for _tool_module in (
                    _load_skill_mod,
                    _load_sub_skill_mod,
                    _load_reference_mod,
                ):
                    _tool_name = _tool_module.TOOL_SCHEMA["function"][
                        "name"
                    ]
                    if _tool_name in resolved_tool_ids:
                        continue
                    try:
                        _adapter = _make_skill_adapter(_tool_module)
                    except Exception as _adapter_err:  # noqa: BLE001
                        logger.warning(
                            "[ENGINE PELDRUN] Failed to build skill tool "
                            "adapter %r for job %s: %s",
                            _tool_name,
                            job_id,
                            _adapter_err,
                        )
                        continue
                    adapted_core_tools.append(_adapter)
                    resolved_tool_ids.append(_tool_name)
                    if _tool_name not in requested_tools:
                        requested_tools.append(_tool_name)
                    _registered_skill_tools.append(_tool_name)

                logger.info(
                    "[ENGINE PELDRUN] Registered skill tools for job %s: %s",
                    job_id,
                    _registered_skill_tools,
                )
            except Exception as _skill_tool_err:  # noqa: BLE001
                logger.warning(
                    "[ENGINE PELDRUN] Failed to register skill tools for "
                    "job %s: %s",
                    job_id,
                    _skill_tool_err,
                )

        specialist_tools_map = _collect_specialist_tool_allowlists(set(available_web_tools.keys()))

        # ── Delegation policy prompt block (M9) ─────────────────────
        # Advisory text: tells the lead which specialists it may target
        # and, when smart routing is on, how to pick a tier. Purely a
        # hint — the coordinator enforces the actual allowlist and
        # model selection downstream (see PolicyModelRouter and
        # MultiAgentCoordinator._delegate_inner).
        #
        # Skipped entirely when:
        #   * delegation is inactive for this run (no lead agent, or
        #     `delegation.enabled = false` from the composer), or
        #   * no run policy was supplied in `active_llm["delegation"]`
        #     (legacy behaviour — the manifest-governed path), or
        #   * the policy yields no authorized specialists (empty
        #     intersection with `specialist_tools_map`, e.g. the
        #     operator authorized zero agents).
        if _delegation_active and _delegation_cfg is not None:
            try:
                from omweb.agents.delegation_policy import (
                    build_delegation_prompt_block,
                )

                _delegation_prompt_block = build_delegation_prompt_block(
                    _delegation_cfg,
                    list(specialist_tools_map.keys()),
                )
                if _delegation_prompt_block:
                    system_prompt = (
                        system_prompt.rstrip()
                        + "\n\n"
                        + _delegation_prompt_block
                    )
                    logger.info(
                        "[ENGINE PELDRUN] Delegation policy block "
                        "injected for job %s (%d authorized "
                        "specialist(s), smart_routing=%s).",
                        job_id,
                        len(specialist_tools_map),
                        bool(_delegation_cfg.get("smart_routing")),
                    )
            except Exception as _del_prompt_err:  # noqa: BLE001
                # Prompt injection is best-effort. A failure here must
                # never abort the run — the coordinator still enforces
                # the real allowlist and routing rules, so a run
                # without the advisory block behaves exactly like the
                # pre-M9 path.
                logger.warning(
                    "Failed to inject delegation prompt block for "
                    "job %s: %s",
                    job_id,
                    _del_prompt_err,
                )

        # 4. Build Canonical RunRequest
        workspace_ctx = WorkspaceContext(
            workspace_id=chat_id,
            root_path=ws_path_str,
            chat_id=chat_id,
            project_id=project_id,
            read_only=False,
        )

        agent_spec = AgentSpec(
            id=agent_id,
            name=manifest.get("name") or agent_id,
            system_prompt=system_prompt,
            tools=requested_tools,
            max_steps=max_steps,
            temperature=float(active_llm.get("temperature", 0.2)),
        )

        run_metadata: Dict[str, Any] = {
            "model_name": model_name,
            "chat_id": chat_id,
            "provider": provider_name,
            "session_dir": str(session_dir),
            "project_rules": project_rules,
            "sidecar": sidecar,
            # [B14 FIX] ``context_messages`` and ``context_usage`` are
            # NOT set here. The executor assembles them internally
            # from the raw inputs above (sidecar + prompt +
            # system_prompt + project_rules) and logs the resulting
            # budget in its own diagnostic event. Shipping a
            # pre-built list in metadata would re-introduce the
            # duplicate-build drift this change eliminates.
            "authorized_tools": list(requested_tools),
            "resolved_custom_tools": list(resolved_tool_ids),
            "specialist_tools": specialist_tools_map,
            # Skill injection telemetry: consumed by diagnostics and
            # the run timeline, not by Core. Empty list when no skills
            # were injected.
            "injected_skills": (
                [s["id"] for s in _skill_injection.skills]
                if _skill_injection is not None
                else []
            ),
            "skill_warnings": (
                list(_skill_injection.warnings)
                if _skill_injection is not None
                else []
            ),
            # Progressive Disclosure telemetry. Consumed by diagnostics
            # and the run timeline; not read by Core.
            "progressive_disclosure": _progressive_disclosure_enabled,
            "skill_injection_mode": (
                "catalog" if _progressive_disclosure_enabled else "full"
            ),
            "skill_catalog_chars": (
                len(_skill_injection.text)
                if _skill_injection is not None
                and _skill_injection.text
                else 0
            ),
            # [FIX-MULTIMODAL-PROPAGATE] Forward the multimodal attachment
            # references received from dispatcher.py so that
            # executor.py's [FIX-MULTIMODAL] block can resolve them to
            # image_url content parts before the LLM call. Without this
            # field, attachments are silently dropped between
            # peldrun_engine and executor — the model receives only the
            # text prompt and reports that it cannot see any image.
            #
            # This field is consumed exclusively by
            # CoreRuntimeExecutor.execute via
            # ``request.metadata.get("attachments")``. It is NOT read by
            # any other layer, so adding it cannot cause side effects.
            "attachments": context.attachments or [],
        }

        # ── Delegation wiring (Team Lead only) ──────────────────────
        # Budget and approval policy come from the ``delegate_task`` tool
        # settings. The registry port and child tool resolver are injected
        # through ``request.metadata`` because Core must not import omweb.
        # Both are optional: when the module is unavailable, Core falls back
        # to its built-in specialist and tool resolution.
        _delegation_budget = DelegationBudget()
        if _delegation_active:
            try:
                _delegate_settings = (
                    web_tool_registry.get_tool_settings("delegate_task") or {}
                )
            except Exception as _del_settings_err:  # noqa: BLE001
                logger.warning(
                    "Failed to load delegate_task settings for job %s: %s",
                    job_id,
                    _del_settings_err,
                )
                _delegate_settings = {}
            _delegation_budget = _build_delegation_budget(_delegate_settings)
            run_metadata["require_approval"] = bool(
                _delegate_settings.get("require_approval", False)
            )

            # ── Inject the per-run specialist model router ────────
            # The composer sends a `delegation` payload (allowlist,
            # per-agent models, smart-routing tiers, optional default).
            # We materialize it into a `PolicyModelRouter` and hand it
            # to the Core executor via `request.metadata`.
            #
            # Without this injection, `executor.py` receives no router
            # (`_model_router = None`), so the coordinator silently
            # falls back to the parent's model for every child. The
            # delegation itself still runs — which makes this failure
            # mode particularly confusing: the tool "works" but every
            # child inherits the lead's provider/model, ignoring the
            # per-agent assignments the operator picked in the
            # composer drawer.
            if _delegation_cfg and _delegation_cfg.get("enabled"):
                try:
                    from omweb.agents.delegation_policy import PolicyModelRouter

                    _delegation_router = PolicyModelRouter(
                        _delegation_cfg,
                        admin_cost_cap_nano=getattr(
                            _delegation_budget, "max_cost_nano_usd", None
                        ),
                    )
                    run_metadata["child_model_router"] = _delegation_router
                    logger.info(
                        "[ENGINE PELDRUN] Delegation model router wired "
                        "for job %s: agents=%s, smart_routing=%s, "
                        "default_tier=%s, allowed_agents=%s.",
                        job_id,
                        list(
                            (_delegation_cfg.get("agents") or {}).keys()
                        ),
                        bool(_delegation_cfg.get("smart_routing")),
                        _delegation_cfg.get("default_tier"),
                        _delegation_cfg.get("allowed_agents"),
                    )
                except Exception as _router_err:  # noqa: BLE001
                    logger.warning(
                        "Failed to build the delegation model router for "
                        "job %s: %s",
                        job_id,
                        _router_err,
                    )
            else:
                logger.info(
                    "[ENGINE PELDRUN] Per-run delegation config absent "
                    "or disabled for job %s; children will inherit the "
                    "lead's model (legacy behavior).",
                    job_id,
                )

            try:
                from omweb.agents.registry_port import (
                    build_agent_registry_port,
                    build_child_tool_resolver,
                )

                run_metadata["agent_registry"] = build_agent_registry_port()
                run_metadata["tool_resolver"] = build_child_tool_resolver(
                    registry=web_tool_registry
                )
            except ImportError:
                logger.info(
                    "omweb.agents.registry_port not available for job %s; "
                    "delegation uses Core fallback resolution.",
                    job_id,
                )
            except Exception as _del_wire_err:  # noqa: BLE001
                logger.warning(
                    "Failed to wire delegation ports for job %s: %s",
                    job_id,
                    _del_wire_err,
                )

        # [FIX-TOTAL-TIMEOUT] Enforce an overall ceiling on top of the
        # per-step timeout. Without this, an agent stuck in a slow tool
        # loop (or an LLM that streams for hours) can consume unlimited
        # time and memory. The user can override via config.toml:
        #   [llm]
        #   total_timeout = 900.0   # seconds; 0 disables the ceiling
        raw_total_timeout = active_llm.get("total_timeout")
        if raw_total_timeout is None:
            total_timeout_val: Optional[float] = 600.0
        else:
            try:
                parsed = float(raw_total_timeout)
                # Treat 0 or negative as "no ceiling" (operator override).
                total_timeout_val = parsed if parsed > 0 else None
            except (TypeError, ValueError):
                total_timeout_val = 600.0

        run_request = RunRequest(
            run_id=run_id_str,
            job_id=job_id,
            prompt=prompt,
            agent_spec=agent_spec,
            workspace=workspace_ctx,
            llm_config=active_llm,
            metadata=run_metadata,
            delegation_allowed=_delegation_active,
            delegation_depth=0,
            budget=_delegation_budget,
            context_sidecar=sidecar,
            project_rules=project_rules,
            # [P1.5] Forward the retrieved memory context from the
            # dispatcher (``EngineRunContext.memory_context``) into
            # the RunRequest so ``CoreRuntimeExecutor.execute`` can
            # pass it to ``ContextManager.build_messages`` and the
            # ``[RETRIEVED MEMORY]`` block lands in the assembled
            # system prompt.
            #
            # ``None`` is the fast path -- memory disabled, NO_NEED
            # route, empty result, or retrieval failure. The
            # executor treats it identically to an empty context:
            # no injection, no crash, no log noise.
            memory_context=context.memory_context,
            # [FIX-RUNTIME-TIMEOUTS] Prefer the dedicated ``step_timeout``
            # key (populated by dispatcher from /settings/runtime), then
            # fall back to ``timeout`` (legacy behavior: same key drives
            # both HTTP and step boundaries), then to the historical 120s
            # default. ``total_timeout`` is resolved above from
            # ``active_llm["total_timeout"]``, which dispatcher also
            # populates from runtime_settings when the user configured it.
            step_timeout_seconds=float(
                active_llm.get("step_timeout")
                or active_llm.get("timeout")
                or 120.0
            ),
            total_timeout_seconds=total_timeout_val,
        )

        # 5. Setup Async Event Processing Bridge
        event_queue: asyncio.Queue[Optional[PeldrunEvent]] = asyncio.Queue()
        event_seq: int = 0
        current_core_step: int = 1
        is_first_step_start: bool = True
        terminal_dispatched: bool = False
        # Accumulators for image results captured during this run. They
        # are injected into the final result text as an ``image_gallery``
        # markdown block so the frontend renders the gallery INSIDE the
        # final answer bubble and preserves it across page refresh.
        collected_proxied_images: List[Dict[str, Any]] = []
        collected_images_query: str = ""
        collected_images_provider: str = "unknown"

        def _extract_event_step(evt: PeldrunEvent) -> Optional[int]:
            if hasattr(evt, "step") and isinstance(evt.step, int) and evt.step > 0:
                return evt.step
            if hasattr(evt, "payload") and isinstance(evt.payload, dict):
                p_step = (
                    evt.payload.get("step")
                    or evt.payload.get("step_num")
                    or evt.payload.get("current_step")
                )
                if isinstance(p_step, int) and p_step > 0:
                    return p_step
                if isinstance(p_step, str) and p_step.isdigit() and int(p_step) > 0:
                    return int(p_step)
            return None

        async def _sync_and_dispatch_artifacts(step_num: int) -> List[str]:
            nonlocal event_seq
            current_files = _scan_workspace_files()
            discovered_paths: List[str] = []

            for rel_path, file_path in current_files.items():
                if rel_path not in known_artifact_paths:
                    known_artifact_paths.add(rel_path)
                    discovered_paths.append(rel_path)
                    file_name = file_path.name
                    file_size = file_path.stat().st_size

                    if rel_path not in job_scoped_artifacts[job_id]:
                        job_scoped_artifacts[job_id].append(rel_path)

                    if chat_id and rel_path not in job_scoped_artifacts[chat_id]:
                        job_scoped_artifacts[chat_id].append(rel_path)

                    event_seq += 1
                    print(f"[ENGINE PELDRUN] Detected Artifact Created on Disk: {rel_path} ({file_size} bytes)")

                    await dispatch_event(
                        job_id,
                        SSEEvent(
                            type=SSEEventType.ARTIFACT_CREATED,
                            step=step_num,
                            data={
                                "artifact": rel_path,
                                "path": rel_path,
                                "relative_path": rel_path,
                                "name": file_name,
                                "size_bytes": file_size,
                                "chat_id": chat_id,
                                "job_id": job_id,
                                "seq": event_seq,
                                "model": model_name,
                            },
                        ),
                    )

            return discovered_paths

        # Child-run lifecycle events are forwarded to the client verbatim.
        _CHILD_LIFECYCLE_TYPES = {
            EventType.CHILD_RUN_STARTED: SSEEventType.CHILD_RUN_STARTED,
            EventType.CHILD_RUN_COMPLETED: SSEEventType.CHILD_RUN_COMPLETED,
            EventType.CHILD_RUN_FAILED: SSEEventType.CHILD_RUN_FAILED,
            EventType.CHILD_RUN_CANCELLED: SSEEventType.CHILD_RUN_CANCELLED,
            # Per-child model switch after a provider-side failure.
            # Lives in _CHILD_LIFECYCLE_TYPES (not _CHILD_FORWARDED_TYPES)
            # because the coordinator emits it directly on the parent
            # emitter — there is no inner child emitter producing it, so
            # the `child_run_id` guard on _CHILD_FORWARDED_TYPES is not
            # the right gate. The event carries `child_run_id` in both
            # metadata and payload, so downstream consumers can still
            # route it to the correct lane.
            EventType.CHILD_RUN_MODEL_SWITCHED: SSEEventType.CHILD_RUN_MODEL_SWITCHED,
            # The delegation approval gate must reach the client, otherwise the
            # coordinator blocks on an approval card the user can never see.
            EventType.APPROVAL_REQUIRED: SSEEventType.APPROVAL_REQUIRED,
            EventType.APPROVAL_RESOLVED: SSEEventType.APPROVAL_RESOLVED,
        }
        # Events produced inside a child run, forwarded under the child's own identity.
        _CHILD_FORWARDED_TYPES = {
            EventType.CHILD_RUN_STEP: SSEEventType.CHILD_RUN_STEP,
            EventType.THOUGHT: SSEEventType.THOUGHT,
            EventType.CHUNK: SSEEventType.CHUNK,
            EventType.TOOL_CALL: SSEEventType.TOOL_CALL,
            EventType.OBSERVATION: SSEEventType.OBSERVATION,
            getattr(EventType, "TOOL_OUTPUT", None): SSEEventType.TOOL_OUTPUT,
        }

        async def _forward_delegation_event(event: PeldrunEvent) -> bool:
            """
            Forward child-run traffic to the client without touching the parent's
            accumulated state. Returns True when the event was consumed here.
            """
            nonlocal event_seq
            meta = event.metadata if isinstance(event.metadata, dict) else {}
            payload = dict(event.payload) if isinstance(event.payload, dict) else {}
            child_run_id = meta.get("child_run_id") or payload.get("child_run_id")

            sse_type = _CHILD_LIFECYCLE_TYPES.get(event.type)
            if sse_type is None and child_run_id:
                sse_type = _CHILD_FORWARDED_TYPES.get(event.type)
            if sse_type is None:
                return False

            event_seq += 1
            payload["child_run_id"] = str(child_run_id or "")
            payload["parent_run_id"] = str(meta.get("parent_run_id") or payload.get("parent_run_id") or "")
            payload["delegated_agent"] = str(
                meta.get("delegated_agent") or payload.get("target_agent_id") or ""
            )
            payload["seq"] = event_seq
            await dispatch_event(
                job_id,
                SSEEvent(
                    type=sse_type,
                    step=int(getattr(event, "step", 0) or payload.get("step") or 0),
                    data=payload,
                ),
            )
            return True

        async def _process_single_core_event(event: PeldrunEvent) -> None:
            nonlocal latest_meaningful_thought, accumulated_content, current_core_step, is_first_step_start, event_seq
            nonlocal collected_proxied_images, collected_images_query, collected_images_provider

            # Child traffic must never reach the parent's accumulation logic below.
            if await _forward_delegation_event(event):
                return

            event_seq += 1
            explicit_step = _extract_event_step(event)
            if explicit_step is not None:
                current_core_step = explicit_step
                is_first_step_start = False
            elif event.type == EventType.STEP_START:
                if is_first_step_start:
                    current_core_step = 1
                    is_first_step_start = False
                else:
                    current_core_step += 1

            curr_step = current_core_step

            if event.type == EventType.STEP_START:
                await dispatch_event(
                    job_id,
                    SSEEvent(
                        type=SSEEventType.STEP_START,
                        step=curr_step,
                        data={
                            "step": curr_step,
                            "seq": event_seq,
                            "model": model_name,
                            "engine": self.engine_id,
                            "status": "running",
                        },
                    ),
                )

            elif event.type == EventType.THOUGHT or getattr(event.type, "name", "") == "STEP_PROGRESS":
                # [STREAMING-AGENT] Streaming deltas and full-thought events
                # share the same EventType.THOUGHT channel, discriminated by
                # ``is_delta`` in the payload. Deltas must NOT be stripped
                # (whitespace tokens like " " are semantically meaningful
                # for word boundaries), and must be accumulated into
                # ``latest_meaningful_thought`` rather than replacing it —
                # otherwise a fallback final message derived from this
                # variable would end up being the last single token.
                _thought_payload = (
                    event.payload
                    if isinstance(event.payload, dict)
                    else {}
                )

                # [FIX-THOUGHT-RESET] Handle the retry-reset sentinel
                # emitted by ``ToolCallAgent._emit_reset_events()``
                # BEFORE each retry attempt. Mirrors the CHUNK handler
                # above (Fix 2). The reset event carries no ``thought``
                # field, so the historical code dropped it on the
                # ``should_emit`` gate — leaving both the backend
                # accumulator and the frontend buffer with the failed
                # attempt's text.
                #
                # Consequences of dropping the reset on this channel:
                #   * ``latest_meaningful_thought`` kept the failed
                #     attempt's reasoning. When CHUNK also produced no
                #     content (the common INCOMPLETE_STREAM recovery
                #     path), the fallback final answer was synthesized
                #     from this STALE reasoning — showing the user
                #     partial output from a request that errored.
                #   * The frontend reasoning panel kept the failed
                #     attempt's text visible, then appended the retry's
                #     deltas on top → duplicated reasoning in the UI.
                #
                # New behavior: clear the accumulator locally AND
                # forward the reset to the frontend so both sides
                # restart from a clean slate, matching the CHUNK
                # channel contract.
                if _thought_payload.get("reset"):
                    latest_meaningful_thought = ""
                    await dispatch_event(
                        job_id,
                        SSEEvent(
                            type=SSEEventType.THOUGHT,
                            step=curr_step,
                            data={
                                "reset": True,
                                "attempt_id": _thought_payload.get(
                                    "attempt_id"
                                ),
                                "reason": _thought_payload.get(
                                    "reason", ""
                                ),
                                "seq": event_seq,
                                "model": model_name,
                            },
                        ),
                    )
                    return

                raw_thought = _thought_payload.get("thought", "")
                is_delta = bool(_thought_payload.get("is_delta"))
                thought_text = str(raw_thought)

                # For deltas: keep whitespace-only fragments.
                # For non-deltas: skip whitespace-only noise.
                should_emit = is_delta and thought_text != "" or (
                    not is_delta and thought_text.strip()
                )

                if should_emit:
                    if is_delta:
                        latest_meaningful_thought = (
                            (latest_meaningful_thought or "") + thought_text
                        )
                    else:
                        # [FIX-THOUGHT-NON-DELTA-OVERWRITE] A non-delta
                        # THOUGHT is a one-shot emission (the agent's
                        # fallback for the reasoning channel, or a
                        # ``STEP_PROGRESS`` event forwarded through
                        # this handler). The historical code assigned
                        # it unconditionally, which let a short
                        # fallback fragment wipe a large accumulated
                        # reasoning trace.
                        #
                        # This parallels the CHUNK channel's Fix 2 and
                        # uses the same rule: only accept the
                        # replacement when the incoming text is at
                        # least as long as what we already have, or
                        # when the accumulator is empty. A shorter
                        # replacement is almost always stale noise
                        # from a failed attempt.
                        if (
                            not latest_meaningful_thought
                            or len(thought_text)
                            >= len(latest_meaningful_thought)
                        ):
                            latest_meaningful_thought = thought_text
                        else:
                            logger.info(
                                "[ENGINE PELDRUN] Rejecting non-delta "
                                "THOUGHT for job %s: %d chars would "
                                "overwrite %d chars of already-"
                                "accumulated reasoning (preview: %r).",
                                job_id,
                                len(thought_text),
                                len(latest_meaningful_thought),
                                thought_text[:80],
                            )
                            return

                    await dispatch_event(
                        job_id,
                        SSEEvent(
                            type=SSEEventType.THOUGHT,
                            step=curr_step,
                            data={
                                "thought": thought_text,
                                "content": thought_text,
                                "is_delta": is_delta,
                                "seq": event_seq,
                                "model": model_name,
                            },
                        ),
                    )

            elif event.type == EventType.CHUNK:
                # Streaming content delta from the agent — the model's
                # user-visible output. Dispatched as SSEEventType.CHUNK
                # so the frontend renders it in the main response bubble
                # (finalResult) instead of the reasoning panel.
                _chunk_payload = (
                    event.payload
                    if isinstance(event.payload, dict)
                    else {}
                )

                # [FIX-CHUNK-RESET] Handle the retry-reset sentinel
                # emitted by ``ToolCallAgent._emit_reset_events()``
                # BEFORE each retry attempt.
                #
                # The historical handler dropped this event entirely:
                # the reset payload has no ``delta`` / ``text`` /
                # ``content`` field, so ``delta_text`` was "" and the
                # entire branch was skipped. Two consequences:
                #
                #   1. ``accumulated_content`` retained the failed
                #      attempt's text. When the retry produced a
                #      shorter / partial / malformed response, the
                #      accumulated buffer contained a STALE + FRESH
                #      concatenation that was neither attempt in
                #      isolation — corrupt text.
                #
                #   2. The frontend never saw the reset, so its local
                #      buffer kept the failed attempt's text visible.
                #      If the retry also streamed content, the user
                #      saw DUPLICATE text (failed attempt + retry
                #      attempt) in the same bubble.
                #
                # New behavior: clear the accumulator locally AND
                # forward the reset to the frontend so both sides
                # restart from a clean slate. The ``attempt_id`` is
                # preserved so the frontend can correlate the new
                # attempt's chunks with the reset marker.
                if _chunk_payload.get("reset"):
                    accumulated_content = ""
                    await dispatch_event(
                        job_id,
                        SSEEvent(
                            type=SSEEventType.CHUNK,
                            step=curr_step,
                            data={
                                "reset": True,
                                "attempt_id": _chunk_payload.get(
                                    "attempt_id"
                                ),
                                "reason": _chunk_payload.get(
                                    "reason", ""
                                ),
                                "seq": event_seq,
                                "model": model_name,
                            },
                        ),
                    )
                    return

                raw_delta = (
                    _chunk_payload.get("delta")
                    or _chunk_payload.get("text")
                    or _chunk_payload.get("content")
                    or ""
                )
                delta_text = str(raw_delta)
                is_delta = bool(_chunk_payload.get("is_delta"))
                if delta_text:
                    # Accumulate into `accumulated_content` so the final
                    # message reflects the streamed response even when
                    # `run_result.output` is empty or generic (e.g., when
                    # the agent terminates via the `terminate` tool
                    # without echoing the accumulated content back).
                    if is_delta:
                        accumulated_content = (
                            accumulated_content + delta_text
                        )
                    else:
                        # [FIX-NON-DELTA-OVERWRITE] A non-delta CHUNK
                        # is the agent's non-streaming fallback: the
                        # provider never streamed, so the agent emits
                        # the entire ``response.content`` in one shot.
                        #
                        # The historical ``accumulated_content =
                        # delta_text`` unconditionally REPLACED the
                        # accumulator. That is correct when the
                        # accumulator is empty (nothing was streamed —
                        # this IS the answer). It is catastrophic when:
                        #
                        #   * the previous attempt streamed a LARGE
                        #     answer (accumulator non-empty), AND
                        #   * the retry produced a SHORT / malformed
                        #     ``response.content`` (e.g. a bare
                        #     tool-call echo like
                        #     'terminate(status="success", message="').
                        #
                        # Real-world failure mode (job_4bc33f8fd493
                        # class): a large streamed answer was visible
                        # to the user, a retry fired, the retry's
                        # ``response.content`` contained only the
                        # tool-call fragment, and the fallback CHUNK
                        # overwrote the entire user-visible answer
                        # with that garbage. The user lost the answer
                        # they had already watched being generated.
                        #
                        # Rule: only accept the replacement when the
                        # incoming text is at least as long as what we
                        # already accumulated, OR when the accumulator
                        # is empty. A SHORTER fallback is almost always
                        # stale noise from a failed attempt — reject it
                        # at both the backend (do not update
                        # ``accumulated_content``) AND the frontend (do
                        # not dispatch), so the two sides stay in sync.
                        if (
                            not accumulated_content
                            or len(delta_text) >= len(accumulated_content)
                        ):
                            accumulated_content = delta_text
                        else:
                            logger.info(
                                "[ENGINE PELDRUN] Rejecting non-delta "
                                "CHUNK for job %s: %d chars would "
                                "overwrite %d chars of already-"
                                "accumulated content (preview: %r).",
                                job_id,
                                len(delta_text),
                                len(accumulated_content),
                                delta_text[:80],
                            )
                            return

                    await dispatch_event(
                        job_id,
                        SSEEvent(
                            type=SSEEventType.CHUNK,
                            step=curr_step,
                            data={
                                "delta": delta_text,
                                "text": delta_text,
                                "content": delta_text,
                                "is_delta": is_delta,
                                "seq": event_seq,
                                "model": model_name,
                            },
                        ),
                    )

            elif event.type == getattr(EventType, "IMAGE_OUTPUT", None):
                # [Phase 4 — Image Generation Output]
                #
                # Emitted by ToolCallAgent.think() when the model
                # produces a generated image during the current step.
                # The core event payload already carries every field
                # the frontend needs (image_id, file_id, mime_type,
                # dimensions, sha256, url, inline flag, optional
                # data_base64). This handler is pure forwarding —
                # it adds only the SSE envelope's own attribution
                # fields (seq, model, chat_id, job_id) and dispatches.
                #
                # Two payload shapes (see ImageOutputPayload in
                # peldrun.events.schema):
                #   * Persisted:  inline=False, file_id=<artifact-id>
                #   * Degraded:   inline=True,  data_base64=<bytes>
                #
                # Both are valid; the frontend handles them
                # identically except for src resolution. Keeping the
                # branch agnostic here means future payload
                # extensions (thumbnail_url, revised_prompt, etc.)
                # do not require a code change in this handler.
                _image_payload = (
                    event.payload
                    if isinstance(event.payload, dict)
                    else {}
                )
                await dispatch_event(
                    job_id,
                    SSEEvent(
                        type=SSEEventType.IMAGE_OUTPUT,
                        step=curr_step,
                        data={
                            **_image_payload,
                            "seq": event_seq,
                            "model": model_name,
                            "chat_id": chat_id,
                            "job_id": job_id,
                        },
                    ),
                )

            elif (
                event.type == getattr(EventType, "TOOL_CALL", None)
                or event.type == getattr(EventType, "TOOL_CALLED", None)
            ):
                tool_name = str(event.payload.get("tool_name") or event.payload.get("tool") or "tool")
                arguments = event.payload.get("arguments", {})
                raw_args = (
                    json.dumps(arguments, ensure_ascii=False)
                    if isinstance(arguments, dict)
                    else str(arguments)
                )

                # [RESOURCE-MONITOR-FIX] Open an ExecutionSpanModel for
                # this tool call. The corresponding end_span call fires
                # on the matching OBSERVATION event below. The span ID
                # is stored under tool_call_id (primary) and tool_name
                # (fallback) so parallel tool calls in one step close
                # correctly even when providers omit either field.
                _tc_id = str(event.payload.get("tool_call_id") or "")
                if _monitor is not None:
                    try:
                        _span_id = f"span_{uuid.uuid4().hex[:12]}"
                        _monitor.start_span(
                            span_id=_span_id,
                            run_id=job_id,
                            target_name=tool_name,
                            span_type=_SpanType.TOOL_CALL,
                        )
                        _span_key = _tc_id or tool_name
                        _active_tool_spans[_span_key] = _span_id
                        if _tc_id and _tc_id != tool_name:
                            # Also index by tool_name as secondary key
                            # so an OBSERVATION that carries only the
                            # name can still close the right span.
                            _active_tool_spans.setdefault(
                                tool_name, _span_id
                            )
                    except Exception as _sp_exc:
                        logger.debug(
                            "[RESOURCE-MONITOR] start_span failed for "
                            "tool %s (job %s): %s",
                            tool_name,
                            job_id,
                            _sp_exc,
                        )

                is_human_ask = tool_name in ("ask_human", "human_input")
                tool_call_payload: Dict[str, Any] = {
                    "name": tool_name,
                    "toolName": tool_name,
                    "arguments": raw_args,
                    "content": raw_args,
                    "seq": event_seq,
                    "model": model_name,
                    "requires_input": is_human_ask,
                }
                if is_human_ask and isinstance(arguments, dict):
                    tool_call_payload["prompt"] = (
                        arguments.get("prompt")
                        or arguments.get("query")
                        or arguments.get("question")
                        or ""
                    )
                    tool_call_payload["input_type"] = arguments.get("input_type", "text")
                    tool_call_payload["options"] = arguments.get("options", [])
                    req_id = arguments.get("request_id")
                    if (
                        not req_id
                        and hasattr(HumanInputRegistry, "_pending_requests")
                        and HumanInputRegistry._pending_requests
                    ):
                        req_id = list(HumanInputRegistry._pending_requests.keys())[-1]
                    if req_id:
                        tool_call_payload["request_id"] = req_id

                await dispatch_event(
                    job_id,
                    SSEEvent(
                        type=SSEEventType.TOOL_CALL,
                        step=curr_step,
                        data=tool_call_payload,
                    ),
                )

            elif event.type == getattr(EventType, "TOOL_CALL_STARTING", None):
                # [TOOL_CALL_STARTING] Early signal that the model has
                # begun emitting a tool call. The arguments JSON is
                # still being streamed at this point (typically
                # 5-20 seconds before it is complete). Forwarding this
                # immediately lets the frontend display a
                # "⏳ preparing <tool_name>…" placeholder so the user
                # sees activity during what would otherwise be a
                # silent wait.
                #
                # This is NOT a replacement for TOOL_CALL — the real
                # event arrives later, once the framework has
                # assembled the complete tool_call payload. The
                # frontend replaces the pending placeholder at that
                # point.
                payload = event.payload if isinstance(event.payload, dict) else {}
                await dispatch_event(
                    job_id,
                    SSEEvent(
                        type=SSEEventType.TOOL_CALL_STARTING,
                        step=curr_step,
                        data={
                            "tool_name": str(payload.get("tool_name", "")),
                            "tool_call_id": str(payload.get("tool_call_id", "")),
                            "seq": event_seq,
                            "model": model_name,
                        },
                    ),
                )

            elif event.type == getattr(EventType, "TOOL_OUTPUT", None):
                # Opt-in streaming: raw stdout/stderr chunks emitted by
                # tools that opted into the streaming contract. Forwarded
                # verbatim to the frontend, which appends them to the
                # matching tool card's live-output buffer.
                #
                # The payload shape mirrors the ToolOutputPayload schema
                # in peldrun.events.schema. Every field is forwarded as-
                # is; only `seq` (the SSE envelope sequence) and `model`
                # (informational) are added by this layer. Duplicate
                # filtering after an SSE reconnect is the frontend's
                # responsibility -- the reducer drops chunks whose
                # `sequence` is <= the last one it processed.
                #
                # The engine-level `streaming_enabled` check is defense
                # in depth: the agent should never emit these events when
                # the flag is off, but if it does (e.g. the flag was
                # flipped mid-run), dropping here keeps the frontend
                # consistent with the configured behavior.
                if streaming_enabled:
                    payload = event.payload if isinstance(event.payload, dict) else {}
                    await dispatch_event(
                        job_id,
                        SSEEvent(
                            type=SSEEventType.TOOL_OUTPUT,
                            step=curr_step,
                            data={
                                "tool_call_id": payload.get("tool_call_id", ""),
                                "tool_name": payload.get("tool_name", ""),
                                "stream": payload.get("stream", "stdout"),
                                "chunk": payload.get("chunk", ""),
                                "sequence": payload.get("sequence", 0),
                                "attempt": payload.get("attempt", 1),
                                "seq": event_seq,
                                "model": model_name,
                            },
                        ),
                    )

            elif event.type == getattr(EventType, "TOOL_PROGRESS", None):
                # Opt-in structured progress updates. Same envelope and
                # deduplication contract as TOOL_OUTPUT, but the payload
                # carries current/total/phase instead of `stream`.
                # `stream` is deliberately omitted: for progress events
                # the discriminator is the event type itself, and
                # including `stream="progress"` would duplicate that
                # information in a place the frontend does not read.
                if streaming_enabled:
                    payload = event.payload if isinstance(event.payload, dict) else {}
                    await dispatch_event(
                        job_id,
                        SSEEvent(
                            type=SSEEventType.TOOL_PROGRESS,
                            step=curr_step,
                            data={
                                "tool_call_id": payload.get("tool_call_id", ""),
                                "tool_name": payload.get("tool_name", ""),
                                "chunk": payload.get("chunk", ""),
                                "sequence": payload.get("sequence", 0),
                                "attempt": payload.get("attempt", 1),
                                "current": payload.get("current"),
                                "total": payload.get("total"),
                                "phase": payload.get("phase"),
                                "seq": event_seq,
                                "model": model_name,
                            },
                        ),
                    )

            elif event.type == EventType.ASK_HUMAN:
                payload = event.payload if isinstance(event.payload, dict) else {}
                prompt_text = payload.get("prompt") or payload.get("question") or ""
                req_id = payload.get("request_id") or ""
                tool_call_payload = {
                    "name": "ask_human",
                    "toolName": "ask_human",
                    "prompt": prompt_text,
                    "question": prompt_text,
                    "input_type": payload.get("input_type", "text"),
                    "options": payload.get("options", []),
                    "request_id": req_id,
                    "requires_input": True,
                    "seq": event_seq,
                    "model": model_name,
                }
                await dispatch_event(
                    job_id,
                    SSEEvent(
                        type=SSEEventType.TOOL_CALL,
                        step=curr_step,
                        data=tool_call_payload,
                    ),
                )

            elif (
                event.type == EventType.OBSERVATION
                or event.type == getattr(EventType, "TOOL_COMPLETED", None)
            ):
                obs_out = event.payload.get("output", "") or event.payload.get("error", "")

                # Serialize structured tool outputs as JSON, not as
                # Python `repr`. `str({"approval_id": "x"})` produces
                # "{'approval_id': 'x'}" (single quotes, Python repr),
                # which `JSON.parse` on the frontend rejects. In
                # practice peldrun-core often stringifies tool outputs
                # BEFORE this bridge sees them, so a plain string can
                # still be a Python repr. Handle both shapes:
                #
                #   - dict / list          -> json.dumps
                #   - string beginning "{"/"[" -> try ast.literal_eval,
                #                               then json.dumps
                #   - everything else      -> str()
                if isinstance(obs_out, (dict, list)):
                    obs_str = json.dumps(
                        obs_out, ensure_ascii=False, default=str
                    )
                elif isinstance(obs_out, str) and obs_out.lstrip().startswith(
                    ("{", "[")
                ):
                    stripped = obs_out.strip()
                    try:
                        parsed = ast.literal_eval(stripped)
                        if isinstance(parsed, (dict, list)):
                            obs_str = json.dumps(
                                parsed, ensure_ascii=False, default=str
                            )
                        else:
                            obs_str = str(obs_out)
                    except (ValueError, SyntaxError):
                        obs_str = str(obs_out)
                else:
                    obs_str = str(obs_out)

                is_tool_error = bool(
                    event.payload.get("is_error") or event.payload.get("error")
                )

                await _sync_and_dispatch_artifacts(curr_step)

                # Try to recover the tool name from the event payload.
                # peldrun-core may or may not include it depending on
                # the version; this is best-effort. The frontend no
                # longer requires it (see `extractOperationFromSteps`),
                # but carrying it makes the UI able to group steps more
                # precisely.
                observation_tool = str(
                    event.payload.get("tool_name")
                    or event.payload.get("tool")
                    or event.payload.get("toolName")
                    or ""
                )

                # Image-search detection: parse the image_search tool's
                # output and emit a dedicated IMAGE_RESULTS event so the
                # frontend can render a visual gallery. Best-effort; a
                # parse failure has no effect on the text observation.
                #
                # The observation's tool name may be either:
                #   * "image_search" — when the agent directly invoked
                #     the image search tool, or
                #   * "web_search"   — when the agent invoked the web
                #     search tool but the query had image intent, in
                #     which case web_search transparently routed to
                #     image_search internally and returned its payload
                #     unchanged (including the detailed "**Image URL:**"
                #     markdown format that _parse_image_search_observation
                #     expects).
                #
                # We cannot rely on `observation_tool` to gate the
                # parser: peldrun-core does NOT guarantee that
                # `EventType.OBSERVATION` carries a `tool_name` field.
                # On the current version, `event.payload` contains
                # only `output` / `error` — no tool name. That means
                # an `observation_tool in ("image_search", "web_search")`
                # check would NEVER match in production, silently
                # skipping gallery emission.
                #
                # Instead, we always attempt to parse the observation
                # output. The parser is a strict gate: it returns []
                # unless the text contains the exact "**Image URL:**"
                # markers that image_search emits. Arbitrary markdown
                # text cannot accidentally trigger a spurious
                # IMAGE_RESULTS event.
                if not is_tool_error:
                    try:
                        _parsed_images = _parse_image_search_observation(
                            obs_str
                        )
                        if _parsed_images:
                            from omweb.routers.image_proxy_rtr import (
                                build_proxy_url as _build_proxy_url,
                            )

                            _proxied: List[Dict[str, Any]] = []
                            for _img in _parsed_images:
                                # Detect already-proxied URLs (emitted by
                                # image_search when auto_download is on).
                                # Re-wrapping them would produce a nested
                                # proxy URL that the SSRF guard rejects.
                                _raw_img = _img["image_url"]
                                if _is_proxy_url(_raw_img):
                                    _pu = _extract_proxy_path(_raw_img)
                                else:
                                    _pu = _build_proxy_url(
                                        _raw_img, _img.get("source")
                                    )

                                _pt: Optional[str] = None
                                _raw_thumb = _img.get("thumbnail_url")
                                if _raw_thumb:
                                    if _is_proxy_url(_raw_thumb):
                                        _pt = _extract_proxy_path(_raw_thumb)
                                    else:
                                        _pt = _build_proxy_url(
                                            _raw_thumb, _img.get("source")
                                        )

                                _proxied.append(
                                    {
                                        "title": _img["title"],
                                        "image_url": _pu,
                                        "thumbnail_url": _pt,
                                        "source_url": _img.get("source_url"),
                                        "width": _img.get("width"),
                                        "height": _img.get("height"),
                                        "source": _img.get("source"),
                                    }
                                )
                            if _proxied:
                                await dispatch_event(
                                    job_id,
                                    SSEEvent(
                                        type=SSEEventType.IMAGE_RESULTS,
                                        step=curr_step,
                                        data={
                                            "query": _extract_query_from_observation(
                                                obs_str
                                            )
                                            or "",
                                            "provider": _extract_provider_from_observation(
                                                obs_str
                                            )
                                            or "unknown",
                                            "images": _proxied,
                                            "count": len(_proxied),
                                            "latency_ms": 0.0,
                                            "estimated_cost_usd": 0.0,
                                        },
                                    ),
                                )
                                # Accumulate for injection into the final
                                # result text so the gallery renders inside
                                # the deliverable bubble and survives a
                                # page refresh.
                                collected_proxied_images.extend(_proxied)
                                if not collected_images_query:
                                    collected_images_query = (
                                        _extract_query_from_observation(obs_str)
                                        or ""
                                    )
                                if collected_images_provider == "unknown":
                                    collected_images_provider = (
                                        _extract_provider_from_observation(obs_str)
                                        or "unknown"
                                    )
                    except Exception as _img_exc:
                        logger.debug(
                            "[ENGINE PELDRUN] Image extraction failed "
                            "for job %s: %s",
                            job_id,
                            _img_exc,
                        )

                # [RESOURCE-MONITOR-FIX] Close the tool-call span that
                # was opened on the matching TOOL_CALL event. Lookup
                # order:
                #   1. tool_call_id from the payload (exact match)
                #   2. tool_name from the payload (works for peldrun
                #      versions that only send the name)
                #   3. the oldest pending span (last-resort safety net
                #      so a provider that omits both fields cannot leak
                #      spans forever)
                if _monitor is not None:
                    try:
                        _obs_tc_id = str(
                            event.payload.get("tool_call_id") or ""
                        )
                        _span_id = None
                        _match_key = None
                        if _obs_tc_id and _obs_tc_id in _active_tool_spans:
                            _match_key = _obs_tc_id
                            _span_id = _active_tool_spans.get(_obs_tc_id)
                        elif (
                            observation_tool
                            and observation_tool in _active_tool_spans
                        ):
                            _match_key = observation_tool
                            _span_id = _active_tool_spans.get(
                                observation_tool
                            )
                        elif _active_tool_spans:
                            _match_key = next(iter(_active_tool_spans))
                            _span_id = _active_tool_spans.get(_match_key)

                        if _span_id is not None:
                            _monitor.end_span(
                                span_id=_span_id,
                                status=(
                                    _SpanStatus.FAILED
                                    if is_tool_error
                                    else _SpanStatus.COMPLETED
                                ),
                            )
                            # Remove every key that maps to this span
                            # so the secondary tool_name index cannot
                            # double-close it on the next observation.
                            _stale_keys = [
                                k
                                for k, v in _active_tool_spans.items()
                                if v == _span_id
                            ]
                            for _k in _stale_keys:
                                _active_tool_spans.pop(_k, None)
                    except Exception as _ep_exc:
                        logger.debug(
                            "[RESOURCE-MONITOR] end_span failed for "
                            "tool %s (job %s): %s",
                            observation_tool or "<unknown>",
                            job_id,
                            _ep_exc,
                        )

                # [FIX-SEQ-COLLISION] Bump the sequence counter one more
                # time before dispatching the OBSERVATION event.
                #
                # Background:
                #   `_sync_and_dispatch_artifacts` (called a few lines
                #   above) declares `nonlocal event_seq` and increments
                #   `event_seq` once for EVERY newly discovered artifact,
                #   using the incremented value as that artifact's `seq`.
                #   When at least one artifact was found, `event_seq`
                #   therefore already equals the `seq` of the LAST
                #   artifact_created event.
                #
                #   Without this extra increment, the OBSERVATION event
                #   below would carry the SAME `seq` as the last
                #   artifact_created event. Downstream consumers
                #   (`streaming.py`) deduplicate by strict `<=`
                #   comparison against `max_seen_sequence`, so the
                #   observation would be silently dropped from both the
                #   SSE stream AND the persisted `session.json`.
                #
                # Observed impact before the fix:
                #   * Tools that create files (`str_replace_editor`,
                #     `bash` with `touch`, code generators, ...) lost
                #     their OBSERVATION events entirely.
                #   * Tools that do NOT touch the filesystem (`mkdir`,
                #     `curl`, ...) kept theirs, producing the exact
                #     asymmetry documented in the bug report.
                #
                # The increment is unconditional (even when no artifacts
                # were found) so the observation always has a strictly
                # greater `seq` than every event dispatched before it in
                # this handler. A skipped number in the sequence is
                # harmless: the SSE consumer only requires strict
                # monotonicity, never density.
                event_seq += 1

                await dispatch_event(
                    job_id,
                    SSEEvent(
                        type=SSEEventType.OBSERVATION,
                        step=curr_step,
                        data={
                            "output": obs_str,
                            "content": obs_str,
                            # Field name kept as `tool_name` (snake_case)
                            # because that is the shape produced by every
                            # other dispatch site in this engine. The
                            # companion fix in `streaming.py` teaches the
                            # SSE persister to read `tool_name` directly
                            # instead of guessing between `toolName` and
                            # `name` (the latter caused the persisted
                            # `toolName` to be a filename in
                            # `artifact_created` events).
                            "tool_name": observation_tool,
                            "is_error": is_tool_error,
                            "error": event.payload.get("error") if is_tool_error else None,
                            "seq": event_seq,
                            "model": model_name,
                        },
                    ),
                )

            elif event.type == EventType.ERROR:
                # [FIX] AgentRunner (in peldrun/engine/runner.py) emits
                # EventType.ERROR with payload = {"error": "", "message":
                # "<actual text>", "error_type": ..., ...} — the actual
                # error text lives in "message", NOT "error". Reading
                # only "error" yields an empty string because the key
                # exists (with an empty value), so `.get("error",
                # "Runtime Error")` returns "" not the default.
                #
                # [FIX-FORMAT] The raw payload is a Python dict dump
                # (e.g. `Error code: 400 - {'error': {'code':
                # 'invalid_request_error', ...}}`) which is unreadable
                # in the UI. We apply `format_smart_error` here so the
                # frontend receives a clean markdown error card (OOM,
                # credit balance, provider not responding, etc.)
                # instead of the raw string.
                #
                # Note: this path fires BEFORE the FAILED branch below,
                # so it is the FIRST terminal event the client sees.
                # Once the client receives it, `runStreamManager`
                # marks the stream terminal and ignores any later
                # ERROR event — meaning the FAILED branch's own
                # formatted message NEVER reaches the UI. This is
                # precisely why the raw text was showing up in the
                # user's screenshots despite the FAILED branch
                # already being formatted.
                raw_err_msg = str(
                    event.payload.get("error")
                    or event.payload.get("message")
                    or "Runtime Error"
                )
                if raw_err_msg and raw_err_msg.strip():
                    # Format the raw provider exception into a friendly
                    # markdown card. Falls back to the raw text if
                    # formatting itself raises for any reason.
                    try:
                        from omweb.agent_bridge_parts.errors import (
                            format_smart_error as _fmt_err,
                        )
                        err_msg = _fmt_err(
                            Exception(raw_err_msg),
                            model_name,
                            provider_name,
                        )
                    except Exception:
                        err_msg = raw_err_msg

                    await dispatch_event(
                        job_id,
                        SSEEvent(
                            type=SSEEventType.ERROR,
                            step=curr_step,
                            data={
                                "message": err_msg,
                                "content": err_msg,
                                "seq": event_seq,
                                "model": model_name,
                            },
                        ),
                    )

        async def _ordered_event_consumer() -> None:
            while True:
                event = await event_queue.get()
                if event is None:
                    event_queue.task_done()
                    break
                try:
                    await _process_single_core_event(event)
                except Exception as ex:
                    logger.error(
                        f"[ENGINE PELDRUN ERROR] Consumer failed for job {job_id}: {ex}",
                        exc_info=True,
                    )
                finally:
                    event_queue.task_done()

        consumer_task = asyncio.create_task(_ordered_event_consumer())

        async def _on_core_event(evt: PeldrunEvent) -> None:
            await event_queue.put(evt)

        # 6. Delegate Execution to Core Authority
        try:
            run_result = await core_executor.execute(
                request=run_request,
                event_listener=_on_core_event,
                custom_tools=adapted_core_tools,
            )

            await _sync_and_dispatch_artifacts(run_result.total_steps or current_core_step)
            await event_queue.put(None)
            await consumer_task

            # ── Post-run auth check ───────────────────────────────
            # If a lazy MCP auth failure occurred during the run, the
            # MCP tool executor has already:
            #   1. Recorded the failure in mcp_auth_state.
            #   2. Emitted the mcp_auth_required SSE event (modal opens).
            #   3. Called job_manager.fail_job with the correct message.
            #   4. Signalled core_executor.cancel (best-effort).
            #
            # Our only responsibility here is to NOT overwrite that
            # failure with a successful completion. We simply return.
            from omweb.extensions.mcp_auth_state import pop_auth_required

            _auth_flag = pop_auth_required(job_id)
            if _auth_flag:
                logger.info(
                    "[MCP AUTH] Job %s terminated due to lazy auth "
                    "requirement for server '%s' (chat=%s)",
                    job_id,
                    _auth_flag.get("server_id"),
                    _auth_flag.get("chat_id"),
                )
                return

        except asyncio.CancelledError:
            core_executor.cancel(job_id)
            try:
                await event_queue.put(None)
                await asyncio.wait_for(consumer_task, timeout=1.0)
            except Exception:
                consumer_task.cancel()
            print(f"[ENGINE PELDRUN] Task cancelled by operator for job: {job_id}")

            # ------------------------------------------------------------------
            # [M8.2-CANCEL] Emit a proper CANCELLED event BEFORE re-raising.
            #
            # Pre-M8.2 behavior: the engine re-raised CancelledError, the
            # dispatcher synthesized a bare CANCELLED event with
            # ``{"message": "Execution cancelled."}``. Because the event
            # carried no ``result`` field, the frontend fell back to
            # displaying the last CONTENT delta it had received — often a
            # 20-character fragment mid-word (e.g. ``ism Russia overview".``).
            # That fragment looked like an answer; the user thought the
            # run failed silently.
            #
            # The fix: complete the job with a dedicated cancellation
            # message that embeds the accumulated reasoning so the user
            # sees WHY the run stopped and WHAT the model was doing when
            # it did. The CANCELLED event carries the same message in
            # its ``result`` field so the frontend displays it verbatim.
            #
            # The completion here does NOT use ``job_manager.fail_job``
            # because cancellation is not a failure — the run terminated
            # cleanly on operator request. ``complete_job`` marks the job
            # as "completed" with a result; the streaming layer maps the
            # CANCELLED event to ``status="cancelled"`` on the session,
            # so the final stored state is "cancelled" (correct).
            # ------------------------------------------------------------------
            try:
                cancellation_message = (
                    f"### ⏹️ Execution cancelled by operator\n\n"
                    f"The run was stopped at step {current_core_step}. "
                    f"Partial output below."
                )
                partial_text = (
                    accumulated_content or latest_meaningful_thought
                )
                if partial_text and partial_text.strip():
                    # Cap at 2000 chars to avoid unbounded stored payloads
                    # from runaway reasoning loops.
                    thought_snippet = partial_text.strip()[:2000]
                    cancellation_message += (
                        "\n\n**Partial output before cancellation:**\n\n"
                        f"> {thought_snippet}"
                    )

                job_manager.complete_job(job_id, cancellation_message)

                if not terminal_dispatched:
                    terminal_dispatched = True
                    await dispatch_event(
                        job_id,
                        SSEEvent(
                            type=SSEEventType.CANCELLED,
                            step=current_core_step,
                            data={
                                "message": "Execution cancelled by operator.",
                                "result": cancellation_message,
                                "model": model_name,
                                "engine": self.engine_id,
                            },
                        ),
                    )
            except Exception as cancel_err:
                logger.debug(
                    "[ENGINE PELDRUN] Failed to emit cancellation for job "
                    "%s: %s",
                    job_id,
                    cancel_err,
                )

            raise

        except Exception as exc:
            try:
                await event_queue.put(None)
                await asyncio.wait_for(consumer_task, timeout=1.0)
            except Exception:
                consumer_task.cancel()

            err_msg = f"Task execution interrupted: {exc}"
            print(f"[ENGINE PELDRUN ERROR] {err_msg}")
            job_manager.fail_job(job_id, err_msg)
            if not terminal_dispatched:
                terminal_dispatched = True
                await dispatch_event(
                    job_id,
                    SSEEvent(
                        type=SSEEventType.ERROR,
                        step=current_core_step,
                        data={
                            "message": err_msg,
                            "model": model_name,
                            "seq": event_seq + 1,
                        },
                    ),
                )
            return

        # 7. Extract Telemetry & Usage Metrics
        diag_data = run_result.metadata.get("diagnostics", {})
        inp_tok = int(diag_data.get("total_input_tokens") or 0)
        out_tok = int(diag_data.get("total_output_tokens") or 0)
        tot_tok = int(diag_data.get("total_tokens") or (inp_tok + out_tok))
        cost_nano = int(diag_data.get("total_cost_nano_usd") or 0)
        cost_usd = round(cost_nano / NANO_USD_PER_USD, 6)

        turn_id = f"turn_{int(time.time())}"
        turn_usage_dict = {
            "turn_id": turn_id,
            "prompt_tokens": inp_tok,
            "completion_tokens": out_tok,
            "total_tokens": tot_tok,
            "cached_input_tokens": diag_data.get("total_cached_tokens"),
            "reasoning_output_tokens": diag_data.get("total_reasoning_tokens"),
            "cost_usd": cost_usd,
            "cost_nano_usd": cost_nano,
            "latency_ms": diag_data.get("total_duration_ms"),
            "tokens_per_second": diag_data.get("overall_tokens_per_second"),
            "model": model_name,
            "provider": provider_name,
        }

        # [FIX-5.4] Forward the resolved file references (if any) into the
        # persisted turn record. `context.context_refs` is populated by the
        # dispatcher after mention resolution, and is None when the user did
        # not reference any workspace file for this turn.
        session_usage_summary = project_manager.record_turn_usage(
            chat_id=chat_id,
            turn_id=turn_id,
            turn_usage=turn_usage_dict,
            project_id=workspace_ctx.project_id or "default_project",
            context_refs=context.context_refs,
        )

        all_created = sorted([p for p in known_artifact_paths if p not in files_baseline])
        canonical_deliverables = all_created
        step_count = run_result.total_steps if run_result.total_steps > 0 else current_core_step

        if run_result.status == RunStatus.FAILED:
            raw_err = run_result.error or "Execution failed before reaching completion."
            print(f"[ENGINE PELDRUN] Job {job_id} terminated as FAILED in step {step_count}: {raw_err}")
            job_manager.fail_job(job_id, raw_err)
            if not terminal_dispatched:
                terminal_dispatched = True
                # Format the raw provider exception into a friendly
                # markdown error card (OOM, credit balance, provider
                # not responding, etc.) before sending to the client.
                # Falls back to the raw string if formatting fails.
                try:
                    from omweb.agent_bridge_parts.errors import format_smart_error as _fmt
                    err_msg = _fmt(Exception(raw_err), model_name, provider_name)
                except Exception:
                    err_msg = raw_err
                await dispatch_event(
                    job_id,
                    SSEEvent(
                        type=SSEEventType.ERROR,
                        step=step_count,
                        data={
                            "message": err_msg,
                            "model": model_name,
                            "engine": self.engine_id,
                            "produced_files": canonical_deliverables,
                            "usage": turn_usage_dict,
                            "usage_summary": session_usage_summary,
                            "seq": event_seq + 1,
                        },
                    ),
                )
            return

        if run_result.status == RunStatus.CANCELLED:
            cancel_msg = run_result.error or "Execution was cancelled by operator."
            print(f"[ENGINE PELDRUN] Job {job_id} terminated as CANCELLED in step {step_count}")
            job_manager.fail_job(job_id, cancel_msg)
            if not terminal_dispatched:
                terminal_dispatched = True
                await dispatch_event(
                    job_id,
                    SSEEvent(
                        type=SSEEventType.ERROR,
                        step=step_count,
                        data={
                            "message": cancel_msg,
                            "model": model_name,
                            "engine": self.engine_id,
                            "status": "cancelled",
                            "seq": event_seq + 1,
                        },
                    ),
                )
            return

        # Compose the final message shown to the user.
        #
        # The previous implementation replaced the agent's own output
        # with a generic "Deliverables Created Successfully" block
        # whenever any file appeared in the workspace. For source
        # control this silently dropped the operation IDs, approval
        # IDs, and PR URLs the agent had reported — exactly the data
        # the user needs to complete the approval workflow. The fix
        # preserves the agent's output as the primary message and
        # only falls back to the deliverables block when the agent
        # produced no meaningful output of its own.
        # Prefer the accumulated streamed content over the raw
        # `run_result.output`. Background: agent mode streams content
        # through `EventType.CHUNK`, which is independent of the
        # reasoning channel (`latest_meaningful_thought`). When the
        # provider is non-reasoning (GigaChat, Llama, Mistral, ...) the
        # reasoning channel is empty, so falling back to it would
        # produce either an empty message or a stray reasoning
        # fragment. `accumulated_content` is the authoritative source.
        # [FIX-STRIP-TRAILING-TOOL-CALL] Remove a trailing
        # "Now calling <tool> as requested" + JSON block that some
        # models (notably GigaChat-3-Pro) append AFTER writing a
        # useful summary, right before invoking the tool for real.
        #
        # Without this strip, when the branch logic below prefers
        # `streamed_fallback` over `agent_output` (which is exactly
        # the fix for the "answer was wiped" bug), the user would
        # see the JSON block at the bottom of the final bubble. The
        # block is noise — the real tool call already happened.
        #
        # The strip is applied BEFORE `sanitize_final_result_text`
        # so the fallback argument passed to that helper is clean.
        streamed_fallback = _strip_trailing_tool_call_block(
            accumulated_content or latest_meaningful_thought
        )
        agent_output = sanitize_final_result_text(
            run_result.output, streamed_fallback
        )

        # Ignore generic success strings emitted by the terminate tool so
        # the UI does not display redundant "Task execution finished..." text.
        _GENERIC_STRINGS = {
            "task execution finished with status: success",
            "task execution finished",
            "task completed successfully",
            "task completed.",
            "task execution finished with status: success.",
            "task execution finished with status: failure",
            "task terminated with status: failure",
            "done",
            "task complete",
            "completed",
            "success",
            "ok",
        }
        _normalized = (agent_output or "").strip().lower()
        agent_output_is_meaningful = bool(
            agent_output
            and agent_output.strip()
            and _normalized not in _GENERIC_STRINGS
            # [FIX-TOOL-CALL-LEAK] Reject tool-call syntax that leaked
            # into ``run_result.output`` instead of being invoked.
            # Without this check, a fallback path that surfaces a
            # malformed ``terminate(status="success", message="``
            # would win over a large streamed answer that the user
            # already watched being generated.
            and not _looks_like_tool_call_leak(agent_output)
        )

        # [FIX-ACCUMULATED-CONTENT-FALLBACK] The pre-fix logic discarded
        # `streamed_fallback` whenever `run_result.output` was non-empty
        # but generic. Real-world failure (job_4bc33f8fd493): the
        # terminate tool returned "Task execution finished with status:
        # success", `run_result.output` was non-empty → the sanitizer
        # kept it → the meaningful check correctly rejected it as
        # generic → but the final branch assigned `result_text =
        # agent_output` again, i.e. the generic string. The accumulated
        # streamed content (which the user watched appear on screen for
        # several seconds) was silently discarded.
        #
        # New behavior: whenever `agent_output` is not meaningful
        # (empty OR generic), prefer `streamed_fallback` if IT is
        # meaningful. Only fall through to deliverables or the raw
        # generic string when neither side produced real content.
        _streamed_normalized = (streamed_fallback or "").strip().lower()
        streamed_is_meaningful = bool(
            streamed_fallback
            and streamed_fallback.strip()
            and _streamed_normalized not in _GENERIC_STRINGS
            # [FIX-TOOL-CALL-LEAK] Same rationale as the agent_output
            # side: a streamed buffer that ends up containing only the
            # tool-call fragment must not be selected as the final
            # answer. It would appear as garbage in the deliverable
            # bubble.
            and not _looks_like_tool_call_leak(streamed_fallback)
        )

        # [FIX-PRESERVE-STREAMED] Precedence rules when BOTH sources
        # produced meaningful text:
        #
        #   * If the streamed content is clearly richer than the
        #     terminate summary (>= 1.5x length), prefer the streamed
        #     content. The user WATCHED it being generated during the
        #     run — replacing it with a shorter terminate confirmation
        #     looks like the answer shrank on completion.
        #
        #   * Otherwise, prefer the terminate summary. It is clean,
        #     concise, and deliberately chosen by the model as the
        #     closing message. When the two are roughly equivalent,
        #     the shorter / cleaner one is the better UX.
        #
        # Real-world failure mode this fixes (job_d8f686c39f15 class):
        #   Step 4 streamed a ~700-char summary through CHUNK events
        #   that the user watched appear in real time. Step 5 then
        #   invoked terminate with a ~130-char recap. The pre-fix
        #   logic always preferred `agent_output` (the terminate
        #   message), silently discarding the 700-char answer the
        #   user had just finished reading. Visually the answer
        #   "shrank" on completion, which looked like a data-loss bug.
        if agent_output_is_meaningful and streamed_is_meaningful:
            streamed_len = len((streamed_fallback or "").strip())
            agent_len = len((agent_output or "").strip())
            if streamed_len >= agent_len * 1.5:
                result_text = streamed_fallback
                logger.info(
                    "[ENGINE PELDRUN] Preferring streamed content "
                    "(%d chars) over terminate summary (%d chars) "
                    "for job %s — preserving the richer answer the "
                    "user watched being generated.",
                    streamed_len,
                    agent_len,
                    job_id,
                )
            else:
                result_text = agent_output
                logger.info(
                    "[ENGINE PELDRUN] Using terminate summary "
                    "(%d chars) over streamed content (%d chars) "
                    "for job %s — the two are roughly equivalent, "
                    "and the terminate message is the model's "
                    "chosen closing text.",
                    agent_len,
                    streamed_len,
                    job_id,
                )
        elif agent_output_is_meaningful:
            # The agent produced a meaningful message. Keep it as the
            # final result.
            result_text = agent_output
        elif streamed_is_meaningful:
            # [FIX-ACCUMULATED-CONTENT-FALLBACK] run_result.output was
            # generic but the user watched meaningful content stream
            # through CHUNK events. Use that accumulated content so the
            # final message reflects what the user actually saw.
            result_text = streamed_fallback
            logger.info(
                "[ENGINE PELDRUN] Using accumulated streamed content "
                "(%d chars) as final result for job %s (run_result "
                "output was generic).",
                len(streamed_fallback or ""),
                job_id,
            )
        elif canonical_deliverables:
            # The agent produced no meaningful message; fall back to
            # the deliverables block so the user still knows what was
            # created. This matches the historical behavior for
            # agents that only produce files (e.g. code generators)
            # and terminate without a summary.
            file_bullets = "\n".join(
                [f"- `{f}`" for f in canonical_deliverables]
            )
            result_text = (
                f"### Deliverables Created Successfully\n\n"
                f"The requested project files have been built and "
                f"saved in your workspace:\n\n"
                f"{file_bullets}\n\n"
                f"You can preview and interact with the application "
                f"live in the **Preview** panel."
            )
        else:
            # Neither the agent nor the streamed content produced
            # meaningful text, and there are no deliverables. This is
            # the "everything empty" corner case.
            #
            # Historical behavior: surface whatever ``agent_output``
            # held — even a malformed tool-call fragment. The user
            # then saw ``terminate(status="success", message="`` as
            # the entire answer, which is exactly the failure this
            # fix set out to eliminate.
            #
            # New behavior:
            #   * If the retained text is a tool-call leak, replace it
            #     with an honest diagnostic so the user understands
            #     the run completed but produced no readable output.
            #   * Otherwise preserve the raw text for backward
            #     compatibility — some agents legitimately terminate
            #     with a bare string like "done", and replacing it
            #     with a synthetic message would be a regression.
            if _looks_like_tool_call_leak(agent_output):
                logger.warning(
                    "[ENGINE PELDRUN] Detected tool-call leak in the "
                    "final output for job %s: %r. Replacing with a "
                    "diagnostic message.",
                    job_id,
                    (agent_output or "")[:120],
                )
                result_text = (
                    "### Execution completed\n\n"
                    "The agent finished the task but produced no "
                    "readable output. Check the raw trace for "
                    "details, or regenerate the response."
                )
            else:
                result_text = agent_output

        # Inject any collected image results as an ``image_gallery``
        # markdown block. MarkdownRenderer turns this into an inline
        # gallery that renders INSIDE the ChatDeliverable bubble. Persisted
        # to disk via job_manager.complete_job, so it survives a page
        # refresh — the frontend cannot reconstruct proxy URLs on its own.
        #
        # [CARD-IMAGES] This now goes through the SAME helper chat mode
        # uses (dispatcher/chat_media.append_image_gallery_block). Besides
        # serializing ``collected_proxied_images`` it also:
        #   * resolves the ``image.query`` strings the agent wrote inside
        #     ```ui cards (when ``cards_auto_images`` is on) and records
        #     them in ``query_map`` so the frontend can show the photos;
        #   * sets ``used_in_cards`` so the plain gallery is hidden when
        #     the cards already show the pictures.
        # The old inline code only serialized the agent's own image_search
        # results, so card images were never resolved in agent mode.
        #
        # Lazy import: the dispatcher package imports the engines, so a
        # module-level import here would create a cycle. The helper never
        # raises; the except below only guards the import itself and falls
        # back to the previous inline behaviour.
        try:
            from omweb.agent_bridge_parts.dispatcher.chat_media import (
                append_image_gallery_block as _append_image_gallery_block,
            )

            result_text = await _append_image_gallery_block(
                result_text,
                collected_proxied_images,
                collected_images_query,
                collected_images_provider,
                job_id,
                chat_id=chat_id,
                project_id=project_id,
                active_llm=active_llm,
            )
        except Exception as _gal_err:
            logger.warning(
                "[ENGINE PELDRUN] Shared gallery helper unavailable for "
                "job %s (%s); using inline fallback.",
                job_id,
                _gal_err,
            )
            if collected_proxied_images:
                try:
                    import json as _json_mod

                    _gallery_payload = _json_mod.dumps(
                        {
                            "images": collected_proxied_images,
                            "query": collected_images_query,
                            "provider": collected_images_provider,
                        },
                        ensure_ascii=False,
                    )
                    result_text = (
                        result_text
                        + f"\n\n```image_gallery\n{_gallery_payload}\n```\n"
                    )
                except Exception as _gal_err2:
                    logger.debug(
                        "[ENGINE PELDRUN] Failed to append image_gallery "
                        "block for job %s: %s",
                        job_id,
                        _gal_err2,
                    )

        print(
            f"[ENGINE PELDRUN] Job {job_id} completed successfully in step {step_count}. "
            f"Tokens: {tot_tok} | Cost: ${cost_usd}"
        )

        job_manager.complete_job(job_id, result_text)

        # 8. Atomically Synchronize Context Sidecar after task conclusion
        try:
            chat_storage_engine.sync_sidecar(chat_id, model_id=model_name)
        except Exception as sidecar_err:
            logger.debug(f"[ENGINE PELDRUN] Sidecar synchronization notice: {sidecar_err}")

        if not terminal_dispatched:
            terminal_dispatched = True
            await dispatch_event(
                job_id,
                SSEEvent(
                    type=SSEEventType.FINAL,
                    step=step_count,
                    data={
                        "result": result_text,
                        "model": model_name,
                        "engine": self.engine_id,
                        "produced_files": canonical_deliverables,
                        "usage": turn_usage_dict,
                        "usage_summary": session_usage_summary,
                        "cost_usd": cost_usd,
                        "seq": event_seq + 1,
                    },
                ),
            )
