# backend/omweb/automation/shared/security/trust.py

"""Trust classification for content sources and tool capabilities.

Two orthogonal concerns live here:

  1. **Content trust** -- which prompt sources are trusted
     (owner-written config, project knowledge, notebooks) versus
     untrusted (channel messages, webhook payloads, HTTP
     responses from third-party APIs).

  2. **Tool class** -- which runtime tools are SAFE (no side
     effects outside the automation workspace, or reads only
     from trusted sources), RESTRICTED (side effects, or reads
     from untrusted sources), or FORBIDDEN (must never be
     exposed to an agent that consumes untrusted content).

Security invariant enforced by ``resolve_agent_tools``
------------------------------------------------------

``params.allowed_tools`` in the node config is the **CEILING**
of what an agent may use. The ``tools`` input port may NARROW
this ceiling but **NEVER extend it**. ``__all__`` is honoured
ONLY when it appears in the config -- never when it arrives via
the port.

Rationale: the config is written by the workflow author (a
trusted party). The port may carry values originating from
external sources (trigger payloads, AI output, transform
results). Widening the tool set from those sources would let
an attacker who controls a channel message inject
``telegram_send`` or ``http_request`` into an otherwise
sandboxed run.

Design notes
------------

1. **Fail-closed.** Unknown tool ids default to RESTRICTED.
   The operator can promote a tool to SAFE by adding it to
   ``SAFE_TOOL_IDS`` -- promotion must be explicit.

2. **No circular imports.** The tool registry is imported
   lazily inside ``resolve_agent_tools`` (only when ``__all__``
   appears in config). This module has zero runtime
   dependencies and can be imported from anywhere.

3. **Pure functions.** ``classify_tool`` and ``partition_tools``
   are referentially transparent; ``resolve_agent_tools``
   touches the registry but produces no side effects beyond
   the returned warnings.
"""
from __future__ import annotations

from enum import StrEnum
from typing import Any, Final


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class TrustLevel(StrEnum):
    """Trust classification for a prompt content source."""

    TRUSTED = "trusted"
    """Written by the platform owner. Used verbatim."""

    UNTRUSTED = "untrusted"
    """Written by an external party. MUST be wrapped in
    delimiting markers before being shown to the model."""


class ToolClass(StrEnum):
    """Security classification for a runtime tool."""

    SAFE = "safe"
    """No side effects outside the workspace, reads only from
    trusted sources. No permission check required."""

    RESTRICTED = "restricted"
    """Side effects outside the workspace, or reads from
    untrusted sources. Requires explicit authorization via
    ``config.allowed_tools`` membership (and, when an
    ActionKind mapping exists, via ``PermissionSet``)."""

    FORBIDDEN = "forbidden"
    """Must never be exposed to an agent that consumes
    untrusted content. Reserved for tools that would allow
    arbitrary code execution, unrestricted network access,
    or lateral movement."""


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------


#: Tools that are safe to expose to any agent run.
#: Keep this list SHORT and review every addition.
#:
#: SAFE means "no side effects outside the workspace". It
#: does NOT mean "returns trusted content" -- ``web_search``
#: returns internet content that may be adversarial, so its
#: OUTPUT must still be treated as untrusted at the prompt
#: level (see Batch 3 -- content isolation). The classification
#: here is about whether CALLING the tool requires operator
#: authorization, not whether its output is safe to read.
SAFE_TOOL_IDS: Final[frozenset[str]] = frozenset(
    {
        # Built-ins constructed by core_executor itself.
        "terminate",
        "file_saver",
        # Agent tools that read only from owner-written sources.
        "knowledge_search",
        "notebook_list",
        "notebook_read",
        "tasks_list",
        # Read-only external lookups. No side effects -- the
        # agent cannot modify anything by calling these. Output
        # is untrusted but that is a prompt-isolation concern,
        # not a permissions concern.
        "web_search",
        "web_fetch",
        # Read-only project memory. Output is already wrapped
        # in <untrusted_content> by memory_tool.py (see Batch
        # 6), so its content cannot act as instructions. No
        # side effects, no ActionKind mapping needed.
        "memory_read",
        # case_create returns a JSON snippet naming the created
        # or reused case. The identifier itself is safe, but
        # wrapping keeps agent tool outputs uniform and prevents
        # an attacker from abusing case metadata (subject, etc.)
        # that the tool echoes back. Cheap defense in depth.

    }
)


#: Tool ids that must never be exposed to an agent consuming
#: untrusted content. Kept as a hook for future tools that
#: would allow arbitrary code execution or shell access.
FORBIDDEN_TOOL_IDS: Final[frozenset[str]] = frozenset()


#: Prefix-based classification. Any tool id starting with one
#: of these prefixes is treated as RESTRICTED regardless of
#: SAFE_TOOL_IDS membership. Catches MCP tools (``mcp__*``)
#: and future namespaces without an exhaustive list.
RESTRICTED_PREFIXES: Final[tuple[str, ...]] = (
    "mcp__",
    "http_",
    "shell_",
    "bash_",
    "exec_",
)


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


def classify_tool(tool_id: str) -> ToolClass:
    """Return the security class of ``tool_id``.

    Order of resolution:

      1. Empty / blank id -> FORBIDDEN (programming error).
      2. Explicit FORBIDDEN list -> FORBIDDEN.
      3. Restricted prefix -> RESTRICTED.
      4. Explicit SAFE list -> SAFE.
      5. Default -> RESTRICTED (fail-closed).
    """
    if not isinstance(tool_id, str):
        return ToolClass.FORBIDDEN
    tid = tool_id.strip()
    if not tid:
        return ToolClass.FORBIDDEN
    if tid in FORBIDDEN_TOOL_IDS:
        return ToolClass.FORBIDDEN
    for prefix in RESTRICTED_PREFIXES:
        if tid.startswith(prefix):
            return ToolClass.RESTRICTED
    if tid in SAFE_TOOL_IDS:
        return ToolClass.SAFE
    return ToolClass.RESTRICTED


def is_safe(tool_id: str) -> bool:
    """Convenience -- True iff ``tool_id`` classifies as SAFE."""
    return classify_tool(tool_id) is ToolClass.SAFE


def partition_tools(
    tool_ids: tuple[str, ...],
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """Split ``tool_ids`` into (safe, restricted, forbidden).

    Order preserved within each bucket. Duplicates kept (the
    caller is responsible for deduplication if needed).
    """
    safe: list[str] = []
    restricted: list[str] = []
    forbidden: list[str] = []
    for tid in tool_ids:
        cls = classify_tool(tid)
        if cls is ToolClass.SAFE:
            safe.append(tid)
        elif cls is ToolClass.RESTRICTED:
            restricted.append(tid)
        else:
            forbidden.append(tid)
    return tuple(safe), tuple(restricted), tuple(forbidden)


# ---------------------------------------------------------------------------
# Resolution (the security boundary)
# ---------------------------------------------------------------------------


def resolve_agent_tools(
    *,
    config_raw: Any,
    port_raw: tuple[str, ...],
) -> tuple[tuple[str, ...], list[str]]:
    """Resolve the effective tool list for an ``agent.run`` step.

    Implements the "config is ceiling, port narrows" invariant
    documented in the module docstring.

    Args:
        config_raw: Raw value of ``params["allowed_tools"]``
            from the node config. May be ``None``, a list of
            strings, or contain the sentinel ``"__all__"``.
            ``__all__`` expands to every enabled tool in the
            registry -- ONLY here, never via the port.
        port_raw: Tool ids arriving via the ``tools`` input
            port (already deduplicated and stripped by
            ``_extract_string_list``). May be empty.

    Returns:
        ``(allowed_tools, warnings)`` where:

          * ``allowed_tools`` is a sorted tuple of tool ids
            that passed classification as SAFE or RESTRICTED.
            FORBIDDEN tools are never included.
          * ``warnings`` is a list of human-readable strings
            describing every rejection or anomaly. The caller
            SHOULD log each at WARNING level so the operator
            can fix the config or the workflow wiring.
    """
    warnings: list[str] = []

    # ---- 1. Build the config ceiling. ---------------------------------
    config_ceiling: set[str] = set()
    if isinstance(config_raw, list):
        for entry in config_raw:
            if not isinstance(entry, str):
                continue
            tid = entry.strip()
            if not tid:
                continue
            if tid == "__all__":
                # Expand via the tool registry. Any failure
                # yields an incomplete expansion (fail-closed).
                try:
                    from omweb.tools.registry import (
                        tool_registry as _reg,
                    )
                except Exception as exc:
                    warnings.append(
                        f"__all__ expansion failed "
                        f"(registry unavailable: {exc}); "
                        f"ceiling will be empty."
                    )
                    continue
                try:
                    for tool_entry in _reg.list_tools():
                        _tid = tool_entry.get("id")
                        if (
                            _tid
                            and tool_entry.get(
                                "is_enabled", True
                            )
                            and tool_entry.get(
                                "enabled", True
                            )
                            is not False
                        ):
                            config_ceiling.add(_tid)
                except Exception as exc:
                    warnings.append(
                        f"__all__ expansion failed "
                        f"(list_tools error: {exc}); "
                        f"ceiling may be incomplete."
                    )
                continue
            config_ceiling.add(tid)

    # ---- 2. Apply port narrowing. -------------------------------------
    if port_raw:
        effective: list[str] = []
        for tid in port_raw:
            if tid == "__all__":
                warnings.append(
                    "Tool id '__all__' arriving via the "
                    "'tools' port was rejected. If full "
                    "exposure is intended, set "
                    "config.allowed_tools = ['__all__'] in "
                    "the node parameters (an explicit "
                    "operator decision)."
                )
                continue
            if tid not in config_ceiling:
                warnings.append(
                    f"Tool id {tid!r} arriving via the "
                    f"'tools' port was rejected: not in "
                    f"config.allowed_tools ceiling. "
                    f"Ceiling: {sorted(config_ceiling)!r}. "
                    f"Add it to the node parameters if "
                    f"intended."
                )
                continue
            if tid not in effective:
                effective.append(tid)
    else:
        effective = sorted(config_ceiling)

    # ---- 3. Filter FORBIDDEN tools. -----------------------------------
    final: list[str] = []
    for tid in effective:
        cls = classify_tool(tid)
        if cls is ToolClass.FORBIDDEN:
            warnings.append(
                f"Tool id {tid!r} was rejected: classified "
                f"as FORBIDDEN (must never be exposed to "
                f"an agent that consumes untrusted content)."
            )
            continue
        final.append(tid)

    return tuple(sorted(final)), warnings


__all__ = [
    "FORBIDDEN_TOOL_IDS",
    "RESTRICTED_PREFIXES",
    "SAFE_TOOL_IDS",
    "ToolClass",
    "TrustLevel",
    "classify_tool",
    "is_safe",
    "partition_tools",
    "resolve_agent_tools",
]
