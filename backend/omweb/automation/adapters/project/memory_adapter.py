# backend/omweb/automation/adapters/project/memory_adapter.py

"""Adapter for reading project memory via ``MemoryService``.

Bridges the automation layer's ``MemorySourcePort`` to the
existing ``MemoryService.retrieve()`` entry point.

Design notes
------------

1. **Uses ``retrieve()``, not the tools.**

   ``memory_search.py`` and ``memory_save.py`` exist to be
   invoked by the agent runtime during a chat turn. The plan
   forbids using Agent Tools as Automation's primary execution
   layer (§3 rule 5). ``MemoryService.retrieve()`` is the
   sanctioned programmatic entry point -- every consumer inside
   PELDRUN that is NOT an agent tool goes through it, so
   behavior stays consistent.

2. **``chat_id=None`` is required.**

   The ``retrieve()`` method needs ``chat_id`` as a keyword
   argument, but Automation has no chat. Passing ``None``
   activates the ``project_id`` / ``user_id`` scopes and avoids
   the "let's quietly read the current chat's memory" failure
   mode that the plan explicitly forbids (§3 rule 1).

3. **Empty project → empty list, no exception.**

   Memory might not be configured for a project (no memories
   exist yet, or the project was created before memory was
   enabled). Returning ``[]`` is the correct answer; raising
   would force every caller to wrap calls in try/except.

4. **``MemoryService`` is duck-typed.**

   The adapter needs ``service.retrieve(...)`` returning an
   object with ``.is_empty`` and ``.memories``. That is the
   exact contract documented in
   ``MemoryService.retrieve`` and exercised by
   ``memory_search.py``. Typing the parameter as ``Any`` keeps
   the adapter free of imports from ``omweb.memory`` at module
   load; tests pass a fake service with the same shape.
"""

from __future__ import annotations

import logging
from typing import Any

from omweb.automation.ports.memory_source import MemoryEntryRef
from omweb.automation.shared.errors import ValidationError


logger = logging.getLogger(
    "omweb.automation.adapters.project.memory_adapter"
)


#: Default limit for automation reads. Lower than the memory
#: subsystem's own default (5) because Automation assembles
#: context across MANY sources -- 5 memory entries + instructions
#: + knowledge + tasks is already a meaningful prompt. Callers
#: can override per-step.
_DEFAULT_LIMIT = 5


class MemoryAdapter:
    """Read-only Project Memory access."""

    def __init__(self, memory_service: Any) -> None:
        # ``memory_service`` implements the ``MemoryService``
        # contract: ``await service.retrieve(query=..., chat_id=...,
        # project_id=..., user_id=..., run_id=...) -> MemoryContext``.
        self._service = memory_service

    async def retrieve(
        self,
        project_id: str,
        query: str,
        *,
        run_id: str | None = None,
        user_id: str | None = None,
        limit: int = _DEFAULT_LIMIT,
    ) -> list[MemoryEntryRef]:
        """Return up to ``limit`` memory entries matching ``query``."""
        if not isinstance(project_id, str) or not project_id.strip():
            raise ValidationError(
                "MemoryAdapter.retrieve requires a non-empty "
                "project_id.",
                extra={"project_id": project_id},
            )
        if not isinstance(query, str):
            raise ValidationError(
                "MemoryAdapter.retrieve requires a string query.",
                extra={"query_type": type(query).__name__},
            )
        if limit <= 0:
            raise ValidationError(
                f"MemoryAdapter.retrieve limit must be positive, "
                f"got {limit!r}.",
                extra={"limit": limit},
            )

        try:
            context = await self._service.retrieve(
                query=query,
                chat_id=None,  # Automation has no chat session.
                project_id=project_id,
                user_id=user_id,
                run_id=run_id,
            )
        except Exception as exc:
            # The memory subsystem degrades gracefully in its own
            # code paths, but an unexpected failure here (broken
            # provider, unreachable backend) must not fail the
            # caller. Log and return empty -- an automation step
            # without memories still runs, just less informed.
            logger.warning(
                "MemoryAdapter: retrieve failed for project %r "
                "(query=%r): %s",
                project_id,
                query[:60] if query else "",
                exc,
            )
            return []

        if getattr(context, "is_empty", True):
            return []

        memories = getattr(context, "memories", None) or []
        entries: list[MemoryEntryRef] = []
        for entry in memories:
            if len(entries) >= limit:
                break
            try:
                entries.append(
                    MemoryEntryRef(
                        memory_id=str(entry.memory_id),
                        content=str(entry.content),
                        memory_type=str(entry.memory_type.value),
                        scope_type=str(entry.scope_type.value),
                        scope_id=str(entry.scope_id),
                        importance=int(entry.importance),
                        is_pinned=bool(
                            getattr(entry, "is_pinned", False)
                        ),
                        created_at=entry.created_at.isoformat(),
                        last_used_at=(
                            entry.last_used_at.isoformat()
                            if getattr(entry, "last_used_at", None)
                            is not None
                            else None
                        ),
                    )
                )
            except Exception as exc:
                # A single malformed entry must not break the
                # whole retrieval. Log and skip.
                logger.warning(
                    "MemoryAdapter: skipping malformed entry "
                    "(reason=%s).",
                    exc,
                )
        return entries


__all__ = ["MemoryAdapter"]
