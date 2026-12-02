# backend/omweb/automation/tests/unit/test_context_resolver.py

"""Unit tests for ``resolve_context``.

Uses fake ports so the resolver runs without touching any
project subsystem. Covers:
  * All sources enabled -> populated result + provenance entries.
  * Only memory enabled -> only memory populated.
  * Everything disabled -> empty result.
  * Source failure -> isolated (other sources still populate).
  * Memory + no query -> validation error.
"""

from __future__ import annotations

from typing import Any

import pytest

from omweb.automation.application.context.resolver import (
    ContextConfig,
    resolve_context,
)
from omweb.automation.ports.memory_source import MemoryEntryRef
from omweb.automation.ports.project_context import (
    InstructionsResult,
    KnowledgeFile,
    ProjectTask,
)
from omweb.automation.shared.errors import ValidationError


pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _FakeProjectContext:
    """Serves all three ProjectContextPort methods from fixed data."""

    def __init__(
        self,
        *,
        instructions: InstructionsResult | None = None,
        files: list[KnowledgeFile] | None = None,
        tasks: list[ProjectTask] | None = None,
        raise_on: str | None = None,
    ) -> None:
        self._instructions = instructions or InstructionsResult(
            enabled=False, text=""
        )
        self._files = files or []
        self._tasks = tasks or []
        self._raise_on = raise_on

    async def get_instructions(
        self, project_id: str
    ) -> InstructionsResult:
        if self._raise_on == "instructions":
            raise RuntimeError("simulated")
        return self._instructions

    async def list_knowledge_files(
        self, project_id: str
    ) -> list[KnowledgeFile]:
        if self._raise_on == "knowledge":
            raise RuntimeError("simulated")
        return self._files

    async def list_tasks(
        self, project_id: str, *, status: str | None = None
    ) -> list[ProjectTask]:
        if self._raise_on == "tasks":
            raise RuntimeError("simulated")
        return self._tasks


class _FakeMemory:
    def __init__(
        self,
        entries: list[MemoryEntryRef] | None = None,
        raise_on_call: bool = False,
    ) -> None:
        self._entries = entries or []
        self._raise_on_call = raise_on_call

    async def retrieve(
        self,
        project_id: str,
        query: str,
        *,
        run_id: str | None = None,
        user_id: str | None = None,
        limit: int = 5,
    ) -> list[MemoryEntryRef]:
        if self._raise_on_call:
            raise RuntimeError("simulated")
        return self._entries[:limit]


def _mem(mid: str) -> MemoryEntryRef:
    return MemoryEntryRef(
        memory_id=mid,
        content=f"content-{mid}",
        memory_type="semantic",
        scope_type="project",
        scope_id="proj-1",
        importance=70,
        is_pinned=False,
        created_at="2025-01-01T10:00:00+00:00",
        last_used_at=None,
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestResolveContext:
    async def test_all_sources_enabled_populates_everything(self) -> None:
        pcp = _FakeProjectContext(
            instructions=InstructionsResult(
                enabled=True, text="Be concise."
            ),
            files=[
                KnowledgeFile(
                    name="a.txt",
                    path=".peldrun/knowledge/a.txt",
                    size=10,
                )
            ],
            tasks=[
                ProjectTask(
                    id="t-1",
                    project_id="proj-1",
                    title="Fix",
                    description=None,
                    status="todo",
                    priority="medium",
                    assignee=None,
                    created_at="2025-01-01T10:00:00+00:00",
                    updated_at="2025-01-01T10:00:00+00:00",
                    metadata={},
                )
            ],
        )
        mem = _FakeMemory([_mem("m-1")])

        result = await resolve_context(
            project_id="proj-1",
            run_id="run-1",
            config=ContextConfig(
                include_instructions=True,
                include_knowledge_files=True,
                include_tasks=True,
                include_memory=True,
            ),
            query="hello",
            instructions_port=pcp,
            knowledge_port=pcp,
            tasks_port=pcp,
            memory_port=mem,
        )

        assert result.instructions_text == "Be concise."
        assert result.instructions_enabled is True
        assert len(result.knowledge_files) == 1
        assert len(result.tasks) == 1
        assert len(result.memories) == 1
        assert result.is_empty is False

        # Provenance entries: instructions + 1 file + 1 task + 1 memory.
        assert len(result.references) == 4
        types = [r["source_type"] for r in result.references]
        assert "project_instructions" in types
        assert "project_knowledge" in types
        assert "project_task" in types
        assert "project_memory" in types

    async def test_memory_only_config(self) -> None:
        pcp = _FakeProjectContext()  # returns empty for everything
        mem = _FakeMemory([_mem("m-1")])

        result = await resolve_context(
            project_id="proj-1",
            run_id="run-1",
            config=ContextConfig(
                include_instructions=False,
                include_knowledge_files=False,
                include_tasks=False,
                include_memory=True,
            ),
            query="anything",
            instructions_port=pcp,
            knowledge_port=pcp,
            tasks_port=pcp,
            memory_port=mem,
        )

        assert result.instructions_text is None
        assert result.knowledge_files == ()
        assert result.tasks == ()
        assert len(result.memories) == 1

    async def test_all_disabled_returns_empty(self) -> None:
        result = await resolve_context(
            project_id="proj-1",
            run_id="run-1",
            config=ContextConfig(
                include_instructions=False,
                include_knowledge_files=False,
                include_tasks=False,
                include_memory=False,
            ),
            query=None,
            instructions_port=None,
            knowledge_port=None,
            tasks_port=None,
            memory_port=None,
        )

        assert result.is_empty is True
        assert result.references == ()

    async def test_source_failure_is_isolated(self) -> None:
        """Instructions raising must not affect knowledge/tasks."""
        pcp = _FakeProjectContext(
            raise_on="instructions",
            files=[
                KnowledgeFile(
                    name="a.txt",
                    path=".peldrun/knowledge/a.txt",
                    size=10,
                )
            ],
        )

        result = await resolve_context(
            project_id="proj-1",
            run_id="run-1",
            config=ContextConfig(
                include_instructions=True,
                include_knowledge_files=True,
            ),
            query=None,
            instructions_port=pcp,
            knowledge_port=pcp,
        )

        assert result.instructions_text is None
        assert len(result.knowledge_files) == 1

    async def test_memory_without_query_raises(self) -> None:
        with pytest.raises(ValidationError, match="query"):
            await resolve_context(
                project_id="proj-1",
                run_id="run-1",
                config=ContextConfig(
                    include_memory=True,
                ),
                query=None,
                memory_port=_FakeMemory([]),
            )
