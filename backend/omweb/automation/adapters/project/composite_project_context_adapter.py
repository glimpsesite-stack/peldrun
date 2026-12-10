# backend/omweb/automation/adapters/project/composite_project_context_adapter.py

"""Composite ``ProjectContextPort`` implementation.

Delegates each method of ``ProjectContextPort`` to a dedicated
adapter. Three separate sources, one unified interface:

  * Instructions  -> ``InstructionsAdapter.get_instructions``
  * Knowledge     -> ``KnowledgeAdapter.list_knowledge_files`` /
                     ``KnowledgeAdapter.read_knowledge_file``
  * Tasks         -> ``TasksAdapter.list_tasks``

Design notes
------------

1. **Why a composite?**

   ``ProjectContextPort`` is intentionally the union of every
   project resource Automation needs. Implementing it in one
   class would force that class to depend on THREE unrelated
   subsystems (project prompting, filesystem, task database),
   violating the single-responsibility rule the existing
   per-source adapters follow. The composite combines them
   without coupling them.

2. **Bound to a single ``project_id`` at construction.**

   Every method still accepts ``project_id`` (the port contract
   requires it), but the composite REJECTS any call for a
   different project with a clear ``ValidationError``. This is
   the run-time enforcement of the plan's "no cross-project
   reads" rule: the composition root builds ONE composite per
   run, scoped to ``automation.project_id``. Even a buggy
   caller cannot read another project's data through this
   instance.

3. **All three delegates are REQUIRED.**

   There is no partial composite. A missing delegate is a
   composition-root bug, not a graceful degradation scenario.
   Callers who genuinely have no knowledge folder still get a
   ``KnowledgeAdapter`` -- that adapter returns an empty list,
   which is the correct behavior for an unpopulated source.
   The composite's job is dispatch, not degradation.

4. **The composite carries NO per-run mutable state.**

   Every delegate is stateless (or holds only a reference to a
   service). The composite itself stores a single immutable
   string (the bound project_id) plus three delegate
   references. It is safe to build per-run and to share
   across the run's lifetime.
"""

from __future__ import annotations

from typing import Any

from omweb.automation.ports.project_context import (
    InstructionsResult,
    KnowledgeFile,
    ProjectContextPort,
    ProjectTask,
)
from omweb.automation.shared.errors import ValidationError


class CompositeProjectContextAdapter:
    """Unified ``ProjectContextPort`` assembled from three sub-adapters.

    Every public method is a thin delegation to the corresponding
    sub-adapter, guarded by a scope assertion that forbids
    cross-project reads. See the module docstring for the design
    rationale behind the composition and the binding.
    """

    def __init__(
        self,
        *,
        project_id: str,
        knowledge: Any,
        instructions: Any,
        tasks: Any,
    ) -> None:
        """Build a composite scoped to ``project_id``.

        Args:
            project_id: The one project this composite may read.
                Empty or whitespace-only is rejected -- a
                composition-root bug, never a runtime scenario.
            knowledge: An adapter exposing ``list_knowledge_files``
                and ``read_knowledge_file`` (typically
                ``KnowledgeAdapter``).
            instructions: An adapter exposing ``get_instructions``
                (typically ``InstructionsAdapter``).
            tasks: An adapter exposing ``list_tasks`` (typically
                ``TasksAdapter``).
        """
        if not isinstance(project_id, str) or not project_id.strip():
            raise ValueError(
                "CompositeProjectContextAdapter requires a "
                "non-empty project_id."
            )
        self._project_id: str = project_id.strip()
        self._knowledge = knowledge
        self._instructions = instructions
        self._tasks = tasks

    # ------------------------------------------------------------------
    # Public ProjectContextPort surface
    # ------------------------------------------------------------------

    async def get_instructions(
        self, project_id: str
    ) -> InstructionsResult:
        """Return the project's user-authored instructions."""
        self._assert_scope(project_id)
        return await self._instructions.get_instructions(
            project_id
        )

    async def list_knowledge_files(
        self, project_id: str
    ) -> list[KnowledgeFile]:
        """Return every visible file in the project's knowledge folder."""
        self._assert_scope(project_id)
        return await self._knowledge.list_knowledge_files(
            project_id
        )

    async def read_knowledge_file(
        self, project_id: str, name: str
    ) -> str:
        """Return the UTF-8 text content of one knowledge file."""
        self._assert_scope(project_id)
        return await self._knowledge.read_knowledge_file(
            project_id, name
        )

    async def list_tasks(
        self,
        project_id: str,
        *,
        status: str | None = None,
    ) -> list[ProjectTask]:
        """Return project tasks, optionally filtered by status."""
        self._assert_scope(project_id)
        return await self._tasks.list_tasks(
            project_id, status=status
        )

    async def create_task(
        self,
        project_id: str,
        *,
        request: Any,
        actor: str,
        idempotency_key: str,
    ) -> ProjectTask:
        """Create a new task in the project.

        Extends the read-only ``ProjectContextPort`` surface
        with a write method used by the ``tasks_create``
        capability tool. Scope is enforced identically to the
        read methods.
        """
        self._assert_scope(project_id)
        return await self._tasks.create_task(
            project_id=project_id,
            request=request,
            actor=actor,
            idempotency_key=idempotency_key,
        )

    # ------------------------------------------------------------------
    # Scope enforcement
    # ------------------------------------------------------------------

    def _assert_scope(self, project_id: str) -> None:
        """Raise ``ValidationError`` when ``project_id`` != bound id.

        Defense in depth: the composition root already builds one
        composite per run, so this should never trigger in
        production. It exists to (a) catch a future refactor that
        accidentally shares a composite across runs, and (b) give
        the isolation test (Gate G3) a concrete assertion target.
        """
        if project_id != self._project_id:
            raise ValidationError(
                f"CompositeProjectContextAdapter is bound to "
                f"project {self._project_id!r} but received a "
                f"call for {project_id!r}. Cross-project reads "
                f"are forbidden.",
                extra={
                    "bound_project_id": self._project_id,
                    "requested_project_id": project_id,
                },
            )

    # Convenience accessors (read-only; used by diagnostics)
    @property
    def project_id(self) -> str:
        """The project this composite is bound to."""
        return self._project_id


__all__ = ["CompositeProjectContextAdapter"]
