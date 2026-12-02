# backend/omweb/automation/ports/project_context.py

"""Port for reading PELDRUN project resources from Automation.

Wraps four existing sources -- Tasks, Project Instructions, Knowledge
Base files, and (once available) Project Memory -- behind a single
stable contract. Automation NEVER touches those systems' databases
or FastAPI routers directly; it goes through an adapter that
implements this port.

Design notes
------------

1. **Read-only by default.**

   Phase 6 exposes read operations only. Write operations (Task
   create/update, Knowledge upload) land in Phase 9 behind the
   Policy Broker, because they require authorization decisions that
   this port intentionally cannot make on its own.

2. **Structured results, not formatted strings.**

   ``project_prompting.build_instructions_block`` returns a formatted
   prompt block; that is the right shape for the chat dispatcher but
   the wrong shape for Automation, which needs to enforce its own
   token budget and assemble its own prompt. This port returns the
   raw text and lets the caller decide how to present it.

3. **Every operation is project-scoped.**

   There is no "global" variant because project resources only make
   sense within a project. The composition root resolves
   ``project_id`` from the run's Automation scope before calling
   these methods.

4. **Defensive reads.**

   The three PELDRUN subsystems return heterogeneous shapes and have
   different failure modes (missing project, unreadable file, DB
   locked). The adapter normalizes all of these into typed results
   or explicit exceptions. Callers should not need to know which
   subsystem raised what.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


# ---------------------------------------------------------------------------
# DTOs
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InstructionsResult:
    """Project instructions as the user configured them.

    Attributes:
        enabled: True only when the user explicitly enabled the
            feature (matching ``project_prompting.build_instructions_block``'s
            strict ``is not True`` check).
        text: The raw instructions text, already trimmed and capped
            at ``MAX_INSTRUCTIONS_CHARS``. Empty when disabled.
    """

    enabled: bool
    text: str


@dataclass(frozen=True, slots=True)
class KnowledgeFile:
    """One visible file in the project's knowledge folder.

    Attributes mirror ``project_prompting.list_knowledge_files``:
    relative name, project-relative path, size in bytes.
    """

    name: str
    path: str
    size: int


@dataclass(frozen=True, slots=True)
class ProjectTask:
    """One task from ``TaskManager.get_project_tasks``.

    Field set matches the SQLite schema in ``task_manager.py``.
    ``metadata`` is the parsed dict, not the raw JSON string.
    """

    id: str
    project_id: str
    title: str
    description: str | None
    status: str
    priority: str
    assignee: str | None
    created_at: str
    updated_at: str
    metadata: dict


# ---------------------------------------------------------------------------
# Port
# ---------------------------------------------------------------------------


@runtime_checkable
class ProjectContextPort(Protocol):
    """Read-only access to project-scoped resources.

    Every method MUST:
      * raise ``ProjectNotFoundError`` when ``project_id`` is unknown;
      * be safe to call from multiple asyncio tasks;
      * never mutate the underlying storage.

    Implementations may wrap synchronous helpers (``TaskManager`` is
    fully synchronous) by executing them in the event loop -- the
    operations are small enough that this is not a bottleneck.
    """

    async def get_instructions(
        self, project_id: str
    ) -> InstructionsResult:
        """Return the project's user-authored instructions."""
        ...

    async def list_knowledge_files(
        self, project_id: str
    ) -> list[KnowledgeFile]:
        """Return every visible file in the project's knowledge folder.

        Hidden files (leading dot) are excluded -- they are upload
        temp files and must never be exposed.
        """
        ...

    async def read_knowledge_file(
        self, project_id: str, name: str
    ) -> str:
        """Return the UTF-8 text content of one knowledge file.

        Raises:
            ValidationError: when ``name`` attempts path traversal
                or resolves outside the knowledge folder.
            ExecutionError: when the file is missing, unreadable,
                or exceeds the configured size cap.
        """
        ...

    async def list_tasks(
        self,
        project_id: str,
        *,
        status: str | None = None,
    ) -> list[ProjectTask]:
        """Return project tasks, optionally filtered by status.

        ``status`` values match ``TaskManager``'s vocabulary:
        ``todo``, ``in_progress``, ``review``, ``done``, ``blocked``.
        Passing ``None`` returns all tasks.
        """
        ...


__all__ = [
    "InstructionsResult",
    "KnowledgeFile",
    "ProjectContextPort",
    "ProjectTask",
]
