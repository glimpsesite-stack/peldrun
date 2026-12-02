# backend/omweb/automation/application/context/budget.py

"""Token budget trimming for the Context Resolver.

The resolver in ``resolver.py`` gathers project resources without
size limits -- the individual adapters return everything that
exists. This module takes the aggregated ``ResolvedContext`` plus
a token budget and trims sources deterministically until the
total fits.

Design notes
------------

1. **Deterministic trimming order.**

   Sources are trimmed in a FIXED priority, from lowest value to
   highest:

       1. Knowledge file listing    (cheap, low signal per byte)
       2. Task list                 (cheap, low signal per byte)
       3. Memory entries            (medium value)
       4. Instructions              (highest value -- user-authored,
                                     capped at 8 KB by the source)

   Instructions are never truncated by this module; they are
   capped at ``MAX_INSTRUCTIONS_CHARS`` upstream. If the budget
   cannot fit the instructions ALONE, the trimming stops anyway
   -- the instructions are more valuable than an empty prompt.

   The ordering is part of the contract because tests and users
   need predictability: "my instructions are always preserved,
   my knowledge list may be cut."

2. **Token accounting is an estimate, not a count.**

   Real token counts require the model's tokenizer. Phase 7 uses
   a conservative character-based estimate:

       tokens ≈ len(text) / 3

   This is accurate to within ~30% for English, ~15% for Arabic
   and Russian (both denser in tokens per character). Over-
   estimation is preferred (trims slightly more than needed) so
   the caller never exceeds the model's real budget.

   Phase 8 (Model Gateway) can replace this with a provider-
   specific estimate without changing the resolver's API.

3. **The result records what was dropped.**

   ``TrimResult.dropped`` carries one entry per dropped source
   item with its ``source_type`` and estimated tokens. The
   ``ResolvedContext.references`` list is updated to include
   only the items that survived -- a Run's audit trail must
   reflect what the model actually saw, not what was available.

4. **Instructions bypass the trimmer when they are the ONLY
   source.**

   If a config disables every source except instructions, the
   trimmer returns the instructions whole even if they exceed
   the budget. This is intentional: user-authored instructions
   are the highest-signal context available, and truncating
   them silently would break the automation's contract with
   the user. The source-level cap (8 KB) is the real limit.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from typing import Any

from omweb.automation.application.context.resolver import (
    ResolvedContext,
)


logger = logging.getLogger("omweb.automation.context.budget")


#: Character-to-token ratio for the estimate. Deliberately low
#: (conservative) so we trim slightly more than the real model
#: would need.
_CHARS_PER_TOKEN = 3


# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TrimResult:
    """Outcome of a budget pass.

    Attributes:
        context: The trimmed ``ResolvedContext``. Its
            ``references`` list contains only surviving items.
        estimated_tokens: The estimator's total for the trimmed
            context (including instructions and query payload).
        budget: The budget the caller supplied.
        dropped: One entry per dropped item, in the order they
            were dropped. Each entry has at least
            ``source_type`` and ``estimated_tokens``.
        overflow: ``True`` when the budget could not be met even
            after trimming every droppable source. Callers MAY
            choose to fail the step or log a warning -- Phase 7
            returns the (over-budget) context with
            ``overflow=True`` so the caller decides.
    """

    context: ResolvedContext
    estimated_tokens: int
    budget: int
    dropped: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    overflow: bool = False


# ---------------------------------------------------------------------------
# Estimator
# ---------------------------------------------------------------------------


def estimate_tokens(text: str | None) -> int:
    """Estimate the token count of ``text``.

    ``None`` and empty strings yield 0. The estimate is
    ``ceil(len / CHARS_PER_TOKEN)`` -- a slight over-count for
    short strings, but the direction is correct (never
    under-estimate).
    """
    if not text:
        return 0
    return max(1, len(text) // _CHARS_PER_TOKEN + 1)


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def trim_to_budget(
    context: ResolvedContext,
    budget: int,
) -> TrimResult:
    """Trim ``context`` to fit ``budget`` tokens.

    Trimming order (lowest value dropped first):

      1. Knowledge file listing
      2. Task list
      3. Memory entries
      4. Instructions (never trimmed by this module)

    Args:
        context: The resolved context to trim.
        budget: Maximum estimated tokens allowed.

    Returns:
        A ``TrimResult``. Never ``None``. ``overflow=True`` when
        the budget could not be met after trimming every
        droppable source.
    """
    if budget <= 0:
        raise ValueError(
            f"budget must be positive, got {budget!r}"
        )

    # ---- Baseline: instructions are always kept. -----------------
    instructions_text = context.instructions_text
    total = estimate_tokens(instructions_text)

    # ---- Step 1: knowledge files ---------------------------------
    knowledge_files = list(context.knowledge_files)
    dropped: list[dict[str, Any]] = []

    def _drop_knowledge(item_index: int) -> None:
        nonlocal total
        item = knowledge_files[item_index]
        cost = estimate_tokens(item.name)
        total -= cost
        dropped.append(
            {
                "source_type": "project_knowledge",
                "file_name": item.name,
                "estimated_tokens": cost,
            }
        )
        del knowledge_files[item_index]

    # Sum knowledge cost up front, then drop from the TAIL (largest
    # index first) so the most-recently-added file (usually the
    # most-recently-uploaded) is dropped first.
    for item in knowledge_files:
        total += estimate_tokens(item.name)

    while total > budget and knowledge_files:
        _drop_knowledge(len(knowledge_files) - 1)

    # ---- Step 2: tasks -------------------------------------------
    tasks = list(context.tasks)

    def _drop_task(item_index: int) -> None:
        nonlocal total
        item = tasks[item_index]
        # Title + description are what actually land in the prompt.
        cost = estimate_tokens(item.title) + estimate_tokens(
            item.description
        )
        total -= cost
        dropped.append(
            {
                "source_type": "project_task",
                "task_id": item.id,
                "estimated_tokens": cost,
            }
        )
        del tasks[item_index]

    for item in tasks:
        total += estimate_tokens(item.title) + estimate_tokens(
            item.description
        )

    # Drop lower-priority tasks first (highest list index). Task
    # ordering from the adapter is chronological, so this drops
    # the newest additions before the oldest ones.
    while total > budget and tasks:
        _drop_task(len(tasks) - 1)

    # ---- Step 3: memory entries ----------------------------------
    memories = list(context.memories)

    def _drop_memory(item_index: int) -> None:
        nonlocal total
        item = memories[item_index]
        cost = estimate_tokens(item.content)
        total -= cost
        dropped.append(
            {
                "source_type": "project_memory",
                "memory_id": item.memory_id,
                "estimated_tokens": cost,
            }
        )
        del memories[item_index]

    for item in memories:
        total += estimate_tokens(item.content)

    # Drop the lowest-importance memory first. When two entries
    # have the same importance, drop the most recent (highest
    # index) -- recency is less valuable than long-standing facts
    # in most automation contexts.
    while total > budget and memories:
        # Find the lowest-importance entry.
        lowest_idx = min(
            range(len(memories)),
            key=lambda i: (memories[i].importance, -i),
        )
        _drop_memory(lowest_idx)

    # ---- Final result --------------------------------------------
    overflow = total > budget

    if overflow:
        logger.warning(
            "budget.overflow",
            extra={
                "budget": budget,
                "estimated_tokens": total,
                "dropped_count": len(dropped),
            },
        )

    # Rebuild references: keep only those whose identifier still
    # exists in the trimmed context.
    surviving_refs = _filter_references(
        context.references,
        knowledge_files=knowledge_files,
        tasks=tasks,
        memories=memories,
        instructions_enabled=context.instructions_enabled,
    )

    trimmed = replace(
        context,
        knowledge_files=tuple(knowledge_files),
        tasks=tuple(tasks),
        memories=tuple(memories),
        references=tuple(surviving_refs),
    )

    return TrimResult(
        context=trimmed,
        estimated_tokens=total,
        budget=budget,
        dropped=tuple(dropped),
        overflow=overflow,
    )


# ---------------------------------------------------------------------------
# Reference filtering
# ---------------------------------------------------------------------------


def _filter_references(
    references: tuple[dict[str, Any], ...],
    *,
    knowledge_files: list,
    tasks: list,
    memories: list,
    instructions_enabled: bool,
) -> list[dict[str, Any]]:
    """Keep only provenance entries whose item still exists."""
    surviving: list[dict[str, Any]] = []

    kept_knowledge = {item.name for item in knowledge_files}
    kept_tasks = {item.id for item in tasks}
    kept_memories = {item.memory_id for item in memories}

    for ref in references:
        source_type = ref.get("source_type")
        if source_type == "project_instructions":
            if instructions_enabled:
                surviving.append(ref)
        elif source_type == "project_knowledge":
            if ref.get("file_name") in kept_knowledge:
                surviving.append(ref)
        elif source_type == "project_task":
            if ref.get("task_id") in kept_tasks:
                surviving.append(ref)
        elif source_type == "project_memory":
            if ref.get("memory_id") in kept_memories:
                surviving.append(ref)
        else:
            # Unknown source types are preserved verbatim -- they
            # might be added by future resolvers, and dropping
            # them silently would lose provenance.
            surviving.append(ref)

    return surviving


__all__ = [
    "TrimResult",
    "estimate_tokens",
    "trim_to_budget",
]
