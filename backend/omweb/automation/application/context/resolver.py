# backend/omweb/automation/application/context/resolver.py

"""Context Resolver use case.

Aggregates project-scoped context from up to four sources into
one ``ResolvedContext`` that a workflow's AI step can inject into
its prompt. This is the automation-side analogue of PELDRUN's
chat dispatcher, but with three differences dictated by the plan:

  1. **No chat session.** Automation never reads chat-scoped
     memory or triggers chat-specific behaviors. Only
     project-scoped and user-scoped memory can be read.

  2. **Config-driven source selection.** Each automation declares
     which sources it wants (``ContextConfig``). The resolver
     honors that config exactly -- no implicit source
     activation.

  3. **Explicit provenance.** Every retrieved item is recorded
     in ``ResolvedContext.references`` with its source type and
     identifier, so a Run's audit trail can prove exactly what
     the model saw.

Design notes
------------

1. **The resolver does NOT format the prompt.**

   It returns raw DTOs (``InstructionsResult``, ``KnowledgeFile``,
   ``ProjectTask``, ``MemoryEntryRef``). Formatting a prompt
   block is the caller's job -- the WorkflowExecutor will own
   that in Phase 7 because the same resolver serves several
   step types with different formatting needs.

2. **Token budgets are NOT enforced here yet.**

   ``ContextConfig.max_context_tokens`` is accepted but not
   applied in Phase 6. Phase 7 introduces the token accounting
   pass. Accepting the field now means Phase 7 can land without
   an API break, and tests can already assert the field flows
   through.

3. **Every source is optional; failures are isolated.**

   Missing instructions, missing knowledge folder, disabled
   memory, broken task DB -- all are handled as "empty result
   from that source", not as resolver failures. An automation
   step must still run (with less context) when one subsystem
   is down; that is the same resilience model the chat
   dispatcher uses.

4. **No concurrency across sources (yet).**

   Phase 6 runs the four reads sequentially. It is simple, and
   the individual reads are all SQLite/FTS-bounded (single-digit
   milliseconds). Parallelizing is a Phase 7 optimization once
   the budget accounting lands and we know which sources actually
   take meaningful time.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from omweb.automation.ports.memory_source import (
    MemoryEntryRef,
    MemorySourcePort,
)
from omweb.automation.ports.notebook_source import (
    NotebookEntry,
    NotebookSourcePort,
)
from omweb.automation.ports.project_context import (
    KnowledgeFile,
    ProjectContextPort,
    ProjectTask,
)
from omweb.automation.shared.errors import ValidationError


logger = logging.getLogger("omweb.automation.context.resolver")


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ContextConfig:
    """Which sources to include, and how much of each.

    Attributes:
        include_instructions: Read the project's instructions.
        include_knowledge_files: Enumerate the project's knowledge
            files.
        knowledge_max_files: Cap the number of files returned.
            ``None`` returns every visible file.
        include_tasks: Read project tasks.
        tasks_status: Optional status filter (``todo``,
            ``in_progress``, ``review``, ``done``, ``blocked``).
        include_memory: Retrieve memory entries matching ``query``.
        memory_limit: Max memory entries to return.
        max_context_tokens: Accepted for forward compatibility
            with Phase 7. Currently unused.
    """

    include_instructions: bool = True
    include_knowledge_files: bool = True
    knowledge_max_files: int | None = None
    include_tasks: bool = False
    tasks_status: str | None = None
    include_memory: bool = False
    memory_limit: int = 5
    include_notebooks: bool = True
    notebooks_max_files: int | None = None
    max_context_tokens: int = 5000

    def __post_init__(self) -> None:
        if self.memory_limit <= 0:
            raise ValidationError(
                "memory_limit must be positive.",
                extra={"memory_limit": self.memory_limit},
            )
        if (
            self.knowledge_max_files is not None
            and self.knowledge_max_files <= 0
        ):
            raise ValidationError(
                "knowledge_max_files must be positive when set.",
                extra={
                    "knowledge_max_files": self.knowledge_max_files
                },
            )
        if (
            self.notebooks_max_files is not None
            and self.notebooks_max_files <= 0
        ):
            raise ValidationError(
                "notebooks_max_files must be positive when set.",
                extra={
                    "notebooks_max_files": self.notebooks_max_files
                },
            )


# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ResolvedContext:
    """Aggregated context for one automation step.

    All fields are populated (as empty containers) when the
    corresponding source was disabled or failed. ``references``
    carries a flat list of provenance entries so the caller can
    persist exactly what the resolver saw.
    """

    instructions_text: str | None
    instructions_enabled: bool
    knowledge_files: tuple[KnowledgeFile, ...]
    tasks: tuple[ProjectTask, ...]
    memories: tuple[MemoryEntryRef, ...]
    notebooks: tuple[NotebookEntry, ...]
    references: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    @property
    def is_empty(self) -> bool:
        """True when no source produced any data."""
        return (
            self.instructions_text is None
            and not self.knowledge_files
            and not self.tasks
            and not self.memories
            and not self.notebooks
        )


# ---------------------------------------------------------------------------
# Use case
# ---------------------------------------------------------------------------


async def resolve_context(
    *,
    project_id: str,
    run_id: str,
    config: ContextConfig,
    query: str | None,
    instructions_port: ProjectContextPort | None = None,
    knowledge_port: ProjectContextPort | None = None,
    tasks_port: ProjectContextPort | None = None,
    memory_port: MemorySourcePort | None = None,
    notebooks_port: NotebookSourcePort | None = None,
) -> ResolvedContext:
    """Resolve project context according to ``config``.

    Args:
        project_id: Non-empty project identifier.
        run_id: Current Run identifier, forwarded to memory and
            recorded in provenance.
        config: Source selection and limits.
        query: The AI step's intended question. Required when
            ``config.include_memory`` is True; ignored otherwise.
        instructions_port: Adapter implementing
            ``ProjectContextPort.get_instructions``.
        knowledge_port: Adapter implementing
            ``ProjectContextPort.list_knowledge_files``.
        tasks_port: Adapter implementing
            ``ProjectContextPort.list_tasks``.
        memory_port: Adapter implementing
            ``MemorySourcePort.retrieve``.

    Returns:
        A ``ResolvedContext`` that is never ``None``. Every field
        is populated (empty containers when the source is off or
        failed).
    """
    if not isinstance(project_id, str) or not project_id.strip():
        raise ValidationError(
            "resolve_context requires a non-empty project_id.",
            extra={"project_id": project_id},
        )
    if config.include_memory and not query:
        raise ValidationError(
            "resolve_context requires a query when include_memory "
            "is enabled.",
            extra={"project_id": project_id},
        )

    references: list[dict[str, Any]] = []

    # --- Instructions -------------------------------------------------
    instructions_text: str | None = None
    instructions_enabled = False
    if config.include_instructions and instructions_port is not None:
        try:
            result = await instructions_port.get_instructions(project_id)
            if result.enabled and result.text:
                instructions_text = result.text
                instructions_enabled = True
                references.append(
                    {
                        "source_type": "project_instructions",
                        "project_id": project_id,
                        "run_id": run_id,
                        "length": len(result.text),
                    }
                )
        except Exception as exc:
            logger.warning(
                "resolve_context: instructions failed for "
                "project %r: %s",
                project_id,
                exc,
            )

    # --- Knowledge files ---------------------------------------------
    knowledge_files: tuple[KnowledgeFile, ...] = ()
    if config.include_knowledge_files and knowledge_port is not None:
        try:
            raw = await knowledge_port.list_knowledge_files(project_id)
            if config.knowledge_max_files is not None:
                raw = raw[: config.knowledge_max_files]
            knowledge_files = tuple(raw)
            for item in knowledge_files:
                references.append(
                    {
                        "source_type": "project_knowledge",
                        "project_id": project_id,
                        "run_id": run_id,
                        "file_name": item.name,
                        "size": item.size,
                    }
                )
        except Exception as exc:
            logger.warning(
                "resolve_context: knowledge failed for "
                "project %r: %s",
                project_id,
                exc,
            )

    # --- Tasks --------------------------------------------------------
    tasks: tuple[ProjectTask, ...] = ()
    if config.include_tasks and tasks_port is not None:
        try:
            raw_tasks = await tasks_port.list_tasks(
                project_id, status=config.tasks_status
            )
            tasks = tuple(raw_tasks)
            for task in tasks:
                references.append(
                    {
                        "source_type": "project_task",
                        "project_id": project_id,
                        "run_id": run_id,
                        "task_id": task.id,
                        "task_status": task.status,
                    }
                )
        except Exception as exc:
            logger.warning(
                "resolve_context: tasks failed for project %r: %s",
                project_id,
                exc,
            )

    # --- Notebooks ----------------------------------------------------
    notebooks: tuple[NotebookEntry, ...] = ()
    if config.include_notebooks and notebooks_port is not None:
        try:
            raw_nb = await notebooks_port.list_notebooks(project_id)
            # Skip entries whose file is missing on disk -- a
            # stale index entry is not useful context.
            raw_nb = [n for n in raw_nb if n.is_available]
            if config.notebooks_max_files is not None:
                raw_nb = raw_nb[: config.notebooks_max_files]
            notebooks = tuple(raw_nb)
            for item in notebooks:
                references.append(
                    {
                        "source_type": "project_notebook",
                        "project_id": project_id,
                        "run_id": run_id,
                        "file_name": item.name,
                        "display_name": item.display_name,
                    }
                )
        except Exception as exc:
            logger.warning(
                "resolve_context: notebooks failed for "
                "project %r: %s",
                project_id,
                exc,
            )

    # --- Memory -------------------------------------------------------
    memories: tuple[MemoryEntryRef, ...] = ()
    if (
        config.include_memory
        and memory_port is not None
        and query
    ):
        try:
            raw_memories = await memory_port.retrieve(
                project_id,
                query,
                run_id=run_id,
                limit=config.memory_limit,
            )
            memories = tuple(raw_memories)
            for entry in memories:
                references.append(
                    {
                        "source_type": "project_memory",
                        "project_id": project_id,
                        "run_id": run_id,
                        "memory_id": entry.memory_id,
                        "memory_type": entry.memory_type,
                        "scope": f"{entry.scope_type}:{entry.scope_id}",
                    }
                )
        except Exception as exc:
            logger.warning(
                "resolve_context: memory failed for project %r: %s",
                project_id,
                exc,
            )

    return ResolvedContext(
        instructions_text=instructions_text,
        instructions_enabled=instructions_enabled,
        knowledge_files=knowledge_files,
        tasks=tasks,
        memories=memories,
        notebooks=notebooks,
        references=tuple(references),
    )


__all__ = ["ContextConfig", "ResolvedContext", "resolve_context"]
