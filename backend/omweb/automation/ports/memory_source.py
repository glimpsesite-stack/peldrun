# backend/omweb/automation/ports/memory_source.py

"""Port for reading PELDRUN project memory from Automation.

Wraps ``MemoryService.retrieve()`` behind a stable contract so
Automation never depends on the memory subsystem's internal
classes (MemoryContext, MemoryEntry, RouteDecision, ...). The
adapter translates those into the flat DTO defined here.

Design notes
------------

1. **No chat_id in the contract.**

   The plan (§3 binding rules) states: Automation does NOT create
   chat sessions. ``MemoryService.retrieve`` requires ``chat_id``
   as a keyword but accepts ``None``; the adapter passes ``None``
   unconditionally and relies on the ``project_id`` / ``user_id``
   scopes. This is the crucial isolation boundary -- an Automation
   run must never accidentally read memories that belong to a
   user's chat session.

2. **Query is required.**

   Memory retrieval is always query-driven. Even "get recent
   memories" is expressed as an empty query to ``retrieve()``,
   which triggers its recency fallback. There is no "list all"
   variant because that would encourage unbounded reads.

3. **Return is a flat list, not a context object.**

   The caller (``ContextResolver``) owns the token budget and the
   provenance tracking. Passing a ``MemoryContext`` through would
   leak PELDRUN's internal shape into Automation, which is exactly
   what the port is meant to prevent.

4. **Empty list is the correct "nothing retrieved" answer.**

   Never raises for empty results. Only raises for programmer
   errors (empty project_id) or unexpected failures inside the
   memory subsystem. A memory outage should NOT fail an
   automation run -- the caller treats an empty list as
   "no memories available" and proceeds.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


# ---------------------------------------------------------------------------
# DTO
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MemoryEntryRef:
    """One retrieved memory entry.

    Field set matches the projection used by
    ``MemorySearchTool.execute`` (see ``peldrun.memory.tools.builtins.memory_search``)
    so the shape is consistent across callers. Dates are ISO 8601
    strings -- the domain layer never carries ``datetime`` objects
    across the port boundary.
    """

    memory_id: str
    content: str
    memory_type: str
    scope_type: str
    scope_id: str
    importance: int
    is_pinned: bool
    created_at: str
    last_used_at: str | None


# ---------------------------------------------------------------------------
# Port
# ---------------------------------------------------------------------------


@runtime_checkable
class MemorySourcePort(Protocol):
    """Read-only access to project memory."""

    async def retrieve(
        self,
        project_id: str,
        query: str,
        *,
        run_id: str | None = None,
        user_id: str | None = None,
        limit: int = 5,
    ) -> list[MemoryEntryRef]:
        """Return up to ``limit`` memory entries for ``query``.

        Args:
            project_id: Non-empty project identifier. Required.
            query: Search query. May be empty (recency fallback).
            run_id: Optional run identifier, forwarded to the
                memory subsystem for usage accounting. Automation
                passes this from the current Run.
            user_id: Optional user identifier. When ``None``, the
                memory subsystem's default user scope applies
                (``user:default`` in single-user deployments).
            limit: Upper bound on returned entries. Must be
                positive and <= 50 (bounded by MemorySettings).

        Returns:
            A list of ``MemoryEntryRef``, possibly empty. Never
            ``None``.

        Raises:
            ValidationError: empty ``project_id``, non-positive
                ``limit``, or ``limit`` beyond the memory
                subsystem's configured max.
        """
        ...


__all__ = ["MemoryEntryRef", "MemorySourcePort"]
