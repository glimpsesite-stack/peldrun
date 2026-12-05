# backend/omweb/automation/tests/integration/test_project_adapters.py

"""Integration tests for Phase 6 project adapters.

Each test exercises one adapter end-to-end against a fake
underlying source (a fake TaskManager, a temp knowledge folder, a
fake project config dict, a fake MemoryService). No real
TaskManager DB, no real MemoryService -- the goal is to prove the
translation layer (source-shape -> DTO) is correct, not to
re-test the underlying systems (they have their own tests).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from omweb.automation.adapters.project.instructions_adapter import (
    InstructionsAdapter,
)
from omweb.automation.adapters.project.knowledge_adapter import (
    KnowledgeAdapter,
)
from omweb.automation.adapters.project.memory_adapter import (
    MemoryAdapter,
)
from omweb.automation.adapters.project.tasks_adapter import (
    TasksAdapter,
)
from omweb.automation.ports.project_tasks import (
    CreateTaskRequest,
)
from omweb.automation.shared.errors import (
    ExecutionError,
    NotFoundError,
    ValidationError,
)


pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# TasksAdapter
# ---------------------------------------------------------------------------


class _FakeTaskManager:
    """Minimal TaskManager stand-in (read + write surface)."""

    def __init__(self, tasks: list[dict[str, Any]]) -> None:
        self._tasks = tasks
        self._by_id: dict[str, dict[str, Any]] = {
            t["id"]: t for t in tasks
        }
        self.calls: list[tuple[str, str | None]] = []
        self.create_calls: list[dict[str, Any]] = []
        self.update_calls: list[dict[str, Any]] = []

    def get_project_tasks(
        self, project_id: str, status_filter: str | None = None
    ) -> list[dict[str, Any]]:
        self.calls.append((project_id, status_filter))
        if status_filter is None:
            return list(self._tasks)
        return [
            t for t in self._tasks if t["status"] == status_filter
        ]

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        return self._by_id.get(task_id)

    def create_task(
        self,
        task_id: str,
        project_id: str,
        title: str,
        description: str | None = None,
        priority: str = "medium",
        assignee: str | None = None,
        metadata: dict[str, Any] | None = None,
        actor: str = "system",
    ) -> dict[str, Any]:
        now = "2025-01-01T10:00:00+00:00"
        row = {
            "id": task_id,
            "project_id": project_id,
            "title": title,
            "description": description,
            "status": "todo",
            "priority": priority,
            "assignee": assignee,
            "created_at": now,
            "updated_at": now,
            "metadata": metadata or {},
            "relationships": [],
        }
        self._by_id[task_id] = row
        self._tasks.append(row)
        self.create_calls.append(
            {
                "task_id": task_id,
                "project_id": project_id,
                "title": title,
                "actor": actor,
                "metadata": dict(metadata or {}),
            }
        )
        return dict(row)

    def update_task_status(
        self,
        task_id: str,
        new_status: str,
        actor: str,
        reason: str | None = None,
    ) -> dict[str, Any]:
        row = self._by_id.get(task_id)
        if row is None:
            raise RuntimeError(f"Task not found: {task_id}")
        row["status"] = new_status
        row["updated_at"] = "2025-01-01T11:00:00+00:00"
        self.update_calls.append(
            {
                "task_id": task_id,
                "new_status": new_status,
                "actor": actor,
                "reason": reason,
            }
        )
        return dict(row)


class TestTasksAdapter:
    async def test_maps_dicts_to_dtos(self) -> None:
        fake_tm = _FakeTaskManager(
            [
                {
                    "id": "t-1",
                    "project_id": "proj-1",
                    "title": "Fix bug",
                    "description": "Login broken",
                    "status": "todo",
                    "priority": "high",
                    "assignee": "alice",
                    "created_at": "2025-01-01T10:00:00+00:00",
                    "updated_at": "2025-01-01T10:00:00+00:00",
                    "metadata": {"source": "manual"},
                    "relationships": [],
                }
            ]
        )
        adapter = TasksAdapter(fake_tm)

        tasks = await adapter.list_tasks("proj-1")

        assert len(tasks) == 1
        assert tasks[0].id == "t-1"
        assert tasks[0].title == "Fix bug"
        assert tasks[0].status == "todo"
        assert tasks[0].priority == "high"
        assert tasks[0].metadata == {"source": "manual"}
        # ``relationships`` is intentionally dropped from the DTO.
        assert not hasattr(tasks[0], "relationships")

    async def test_invalid_status_rejected(self) -> None:
        adapter = TasksAdapter(_FakeTaskManager([]))
        with pytest.raises(ValidationError, match="Invalid task status"):
            await adapter.list_tasks("proj-1", status="nonsense")


# ---------------------------------------------------------------------------
# KnowledgeAdapter
# ---------------------------------------------------------------------------


class TestKnowledgeAdapter:
    async def test_lists_files_from_workspace(
        self, tmp_path: Path
    ) -> None:
        # Create <tmp>/.peldrun/knowledge/{a.txt, sub/b.md}
        kdir = tmp_path / ".peldrun" / "knowledge"
        kdir.mkdir(parents=True)
        (kdir / "a.txt").write_text("hello", encoding="utf-8")
        (kdir / "sub").mkdir()
        (kdir / "sub" / "b.md").write_text("world", encoding="utf-8")

        adapter = KnowledgeAdapter(
            workspace_resolver=lambda _pid: tmp_path
        )

        files = await adapter.list_knowledge_files("proj-1")

        names = sorted(f.name for f in files)
        assert names == ["a.txt", "sub/b.md"]
        assert all(f.path.startswith(".peldrun/knowledge/") for f in files)

    async def test_read_missing_file_raises_execution_error(
        self, tmp_path: Path
    ) -> None:
        kdir = tmp_path / ".peldrun" / "knowledge"
        kdir.mkdir(parents=True)

        adapter = KnowledgeAdapter(
            workspace_resolver=lambda _pid: tmp_path
        )
        with pytest.raises(ExecutionError, match="not found"):
            await adapter.read_knowledge_file("proj-1", "missing.txt")


# ---------------------------------------------------------------------------
# InstructionsAdapter
# ---------------------------------------------------------------------------


class TestInstructionsAdapter:
    async def test_strict_enable_check(self) -> None:
        # ``True`` enables, ``"true"`` does not.
        configs = {
            "proj-on": {
                "project_instructions_enabled": True,
                "project_instructions": "Follow the style guide.",
            },
            "proj-str": {
                "project_instructions_enabled": "true",
                "project_instructions": "Should be ignored.",
            },
        }
        adapter = InstructionsAdapter(
            config_loader=lambda pid: configs.get(pid)
        )

        on = await adapter.get_instructions("proj-on")
        assert on.enabled is True
        assert on.text == "Follow the style guide."

        str_case = await adapter.get_instructions("proj-str")
        assert str_case.enabled is False
        assert str_case.text == ""


# ---------------------------------------------------------------------------
# MemoryAdapter
# ---------------------------------------------------------------------------


class _FakeMemoryService:
    """Minimal MemoryService stand-in returning a MemoryContext-like."""

    class _Entry:
        def __init__(self, mid: str, content: str) -> None:
            from datetime import datetime, timezone

            self.memory_id = mid
            self.content = content
            class _Type:
                value = "semantic"
            class _Scope:
                value = "project"
            self.memory_type = _Type()
            self.scope_type = _Scope()
            self.scope_id = "proj-1"
            self.importance = 70
            self.is_pinned = False
            self.created_at = datetime.now(tz=timezone.utc)
            self.last_used_at = None

    class _Context:
        def __init__(self, entries: list) -> None:
            self.memories = entries
            self.is_empty = not entries

    def __init__(self, entries: list | None = None) -> None:
        self._entries = entries or []
        self.calls: list[dict[str, Any]] = []

    async def retrieve(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        return _FakeMemoryService._Context(
            [
                _FakeMemoryService._Entry(
                    e["id"], e["content"]
                )
                for e in self._entries
            ]
        )


class TestMemoryAdapter:
    async def test_chat_id_none_and_limit_respected(self) -> None:
        fake_svc = _FakeMemoryService(
            [
                {"id": "m-1", "content": "first"},
                {"id": "m-2", "content": "second"},
                {"id": "m-3", "content": "third"},
            ]
        )
        adapter = MemoryAdapter(fake_svc)

        entries = await adapter.retrieve(
            "proj-1", "query", run_id="run-1", limit=2
        )

        # Only 2 entries despite 3 available.
        assert len(entries) == 2
        assert [e.memory_id for e in entries] == ["m-1", "m-2"]

        # The adapter MUST pass ``chat_id=None`` -- that is the
        # isolation guarantee the plan requires.
        assert fake_svc.calls[0]["chat_id"] is None
        assert fake_svc.calls[0]["project_id"] == "proj-1"
        assert fake_svc.calls[0]["run_id"] == "run-1"


# ---------------------------------------------------------------------------
# TasksAdapter -- write surface (Phase 11.4)
# ---------------------------------------------------------------------------


def _sample_task_row(
    task_id: str = "t-1",
    project_id: str = "proj-1",
    status: str = "todo",
) -> dict[str, Any]:
    return {
        "id": task_id,
        "project_id": project_id,
        "title": "Sample",
        "description": None,
        "status": status,
        "priority": "medium",
        "assignee": None,
        "created_at": "2025-01-01T10:00:00+00:00",
        "updated_at": "2025-01-01T10:00:00+00:00",
        "metadata": {},
        "relationships": [],
    }


class TestTasksAdapterWrites:
    async def test_create_task_happy_path(self) -> None:
        tm = _FakeTaskManager([])
        adapter = TasksAdapter(tm)

        task = await adapter.create_task(
            project_id="proj-1",
            request=CreateTaskRequest(
                title="Fix login",
                description="Session expires",
                priority="high",
                metadata={"source": "automation"},
            ),
            actor="automation:auto-1",
            idempotency_key="auto-1:run-1",
        )

        assert task.title == "Fix login"
        assert task.status == "todo"
        assert task.priority == "high"
        assert task.metadata == {"source": "automation"}
        assert len(tm.create_calls) == 1
        assert tm.create_calls[0]["actor"] == "automation:auto-1"
        assert tm.create_calls[0]["project_id"] == "proj-1"

    async def test_create_task_idempotent(self) -> None:
        tm = _FakeTaskManager([])
        adapter = TasksAdapter(tm)
        req = CreateTaskRequest(title="Fix login")

        t1 = await adapter.create_task(
            project_id="proj-1",
            request=req,
            actor="automation:auto-1",
            idempotency_key="key-1",
        )
        t2 = await adapter.create_task(
            project_id="proj-1",
            request=req,
            actor="automation:auto-1",
            idempotency_key="key-1",
        )

        assert t1.id == t2.id
        # Manager called ONCE -- the second call short-circuited.
        assert len(tm.create_calls) == 1

    async def test_create_task_different_keys_different_tasks(
        self,
    ) -> None:
        tm = _FakeTaskManager([])
        adapter = TasksAdapter(tm)

        t1 = await adapter.create_task(
            project_id="proj-1",
            request=CreateTaskRequest(title="A"),
            actor="automation:auto-1",
            idempotency_key="key-A",
        )
        t2 = await adapter.create_task(
            project_id="proj-1",
            request=CreateTaskRequest(title="B"),
            actor="automation:auto-1",
            idempotency_key="key-B",
        )

        assert t1.id != t2.id
        assert len(tm.create_calls) == 2

    async def test_create_task_key_across_projects_rejected(
        self,
    ) -> None:
        tm = _FakeTaskManager([])
        adapter = TasksAdapter(tm)

        await adapter.create_task(
            project_id="proj-A",
            request=CreateTaskRequest(title="X"),
            actor="automation:auto-1",
            idempotency_key="shared-key",
        )
        with pytest.raises(
            ValidationError, match="different project"
        ):
            await adapter.create_task(
                project_id="proj-B",
                request=CreateTaskRequest(title="X"),
                actor="automation:auto-1",
                idempotency_key="shared-key",
            )

    async def test_create_task_invalid_priority(self) -> None:
        adapter = TasksAdapter(_FakeTaskManager([]))
        with pytest.raises(
            ValidationError, match="Invalid task priority"
        ):
            await adapter.create_task(
                project_id="proj-1",
                request=CreateTaskRequest(
                    title="X", priority="nonsense"
                ),
                actor="automation:auto-1",
                idempotency_key="key-1",
            )

    async def test_update_status_happy_path(self) -> None:
        tm = _FakeTaskManager([_sample_task_row()])
        adapter = TasksAdapter(tm)

        task = await adapter.update_status(
            project_id="proj-1",
            task_id="t-1",
            status="in_progress",
            actor="automation:auto-1",
            reason="Starting work",
        )

        assert task.status == "in_progress"
        assert (
            tm.update_calls[0]["new_status"] == "in_progress"
        )
        assert (
            tm.update_calls[0]["actor"]
            == "automation:auto-1"
        )
        assert tm.update_calls[0]["reason"] == "Starting work"

    async def test_update_status_missing_raises_not_found(
        self,
    ) -> None:
        adapter = TasksAdapter(_FakeTaskManager([]))
        with pytest.raises(NotFoundError, match="not found"):
            await adapter.update_status(
                project_id="proj-1",
                task_id="missing",
                status="done",
                actor="op",
            )

    async def test_update_status_wrong_project_raises_not_found(
        self,
    ) -> None:
        tm = _FakeTaskManager(
            [_sample_task_row(project_id="proj-A")]
        )
        adapter = TasksAdapter(tm)
        with pytest.raises(NotFoundError, match="not found"):
            await adapter.update_status(
                project_id="proj-B",
                task_id="t-1",
                status="done",
                actor="op",
            )

    async def test_update_status_invalid_status(self) -> None:
        adapter = TasksAdapter(_FakeTaskManager([]))
        with pytest.raises(
            ValidationError, match="Invalid task status"
        ):
            await adapter.update_status(
                project_id="proj-1",
                task_id="t-1",
                status="nonsense",
                actor="op",
            )

    async def test_get_task_project_isolated(self) -> None:
        tm = _FakeTaskManager(
            [_sample_task_row(project_id="proj-A")]
        )
        adapter = TasksAdapter(tm)

        assert (
            await adapter.get_task(
                project_id="proj-A", task_id="t-1"
            )
        ) is not None
        assert (
            await adapter.get_task(
                project_id="proj-B", task_id="t-1"
            )
        ) is None
        assert (
            await adapter.get_task(
                project_id="proj-A", task_id="missing"
            )
        ) is None
