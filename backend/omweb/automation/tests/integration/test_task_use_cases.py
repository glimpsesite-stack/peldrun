# backend/omweb/automation/tests/integration/test_task_use_cases.py

"""Integration tests for the Tasks use cases.

Both use cases are thin validation layers over ``ProjectTaskPort``.
The tests here exercise the validation surface (empty args,
invalid status/priority) and confirm the delegation contract
(trimming, pass-through) without re-testing the adapter -- the
adapter has its own coverage in ``test_project_adapters.py``.

No DB is required. The port is substituted with an in-memory
fake that mirrors the real adapter's contract.
"""

from __future__ import annotations

import pytest

from omweb.automation.application.tasks.create_task import (
    create_task,
)
from omweb.automation.application.tasks.update_status import (
    update_task_status,
)
from omweb.automation.ports.project_context import ProjectTask
from omweb.automation.ports.project_tasks import (
    CreateTaskRequest,
)
from omweb.automation.shared.errors import ValidationError


pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# Fake port
# ---------------------------------------------------------------------------


class _FakeProjectTaskPort:
    """Implements the three write methods of ``ProjectTaskPort``.

    Records every call so tests can assert on the exact arguments
    the use case forwarded (after trimming / validation). The
    returned ``ProjectTask`` is a canned DTO -- its field values
    are not part of the contract being tested here.
    """

    def __init__(self) -> None:
        self.create_calls: list[dict] = []
        self.update_calls: list[dict] = []

    async def get_task(
        self, *, project_id: str, task_id: str
    ) -> ProjectTask | None:
        return None

    async def create_task(
        self,
        *,
        project_id: str,
        request: CreateTaskRequest,
        actor: str,
        idempotency_key: str,
    ) -> ProjectTask:
        self.create_calls.append(
            {
                "project_id": project_id,
                "title": request.title,
                "description": request.description,
                "priority": request.priority,
                "assignee": request.assignee,
                "metadata": dict(request.metadata),
                "actor": actor,
                "idempotency_key": idempotency_key,
            }
        )
        return ProjectTask(
            id="task-1",
            project_id=project_id,
            title=request.title,
            description=request.description,
            status="todo",
            priority=request.priority,
            assignee=request.assignee,
            created_at="2025-01-01T10:00:00+00:00",
            updated_at="2025-01-01T10:00:00+00:00",
            metadata=dict(request.metadata),
        )

    async def update_status(
        self,
        *,
        project_id: str,
        task_id: str,
        status: str,
        actor: str,
        reason: str | None = None,
    ) -> ProjectTask:
        self.update_calls.append(
            {
                "project_id": project_id,
                "task_id": task_id,
                "status": status,
                "actor": actor,
                "reason": reason,
            }
        )
        return ProjectTask(
            id=task_id,
            project_id=project_id,
            title="Existing",
            description=None,
            status=status,
            priority="medium",
            assignee=None,
            created_at="2025-01-01T10:00:00+00:00",
            updated_at="2025-01-01T11:00:00+00:00",
            metadata={},
        )


# ===========================================================================
# create_task
# ===========================================================================


class TestCreateTask:
    async def test_happy_path_delegates_with_trimmed_args(
        self,
    ) -> None:
        port = _FakeProjectTaskPort()
        result = await create_task(
            task_port=port,
            project_id="  proj-1  ",
            request=CreateTaskRequest(
                title="Fix login",
                description="Session broken",
                priority="high",
                metadata={"case_id": "case-1"},
            ),
            actor="  automation:auto-1  ",
            idempotency_key="  auto-1:case-1:reason-1  ",
        )

        assert result.title == "Fix login"
        assert len(port.create_calls) == 1
        call = port.create_calls[0]
        assert call["project_id"] == "proj-1"
        assert call["actor"] == "automation:auto-1"
        assert call["idempotency_key"] == "auto-1:case-1:reason-1"
        assert call["priority"] == "high"
        assert call["metadata"] == {"case_id": "case-1"}

    async def test_empty_project_id_raises(self) -> None:
        port = _FakeProjectTaskPort()
        with pytest.raises(ValidationError, match="project_id"):
            await create_task(
                task_port=port,
                project_id="",
                request=CreateTaskRequest(title="X"),
                actor="op",
                idempotency_key="k",
            )
        assert port.create_calls == []

    async def test_empty_actor_raises(self) -> None:
        port = _FakeProjectTaskPort()
        with pytest.raises(ValidationError, match="actor"):
            await create_task(
                task_port=port,
                project_id="proj-1",
                request=CreateTaskRequest(title="X"),
                actor="   ",
                idempotency_key="k",
            )
        assert port.create_calls == []

    async def test_empty_idempotency_key_raises(self) -> None:
        port = _FakeProjectTaskPort()
        with pytest.raises(
            ValidationError, match="idempotency_key"
        ):
            await create_task(
                task_port=port,
                project_id="proj-1",
                request=CreateTaskRequest(title="X"),
                actor="op",
                idempotency_key="",
            )
        assert port.create_calls == []

    async def test_empty_title_raises(self) -> None:
        port = _FakeProjectTaskPort()
        with pytest.raises(ValidationError, match="title"):
            await create_task(
                task_port=port,
                project_id="proj-1",
                request=CreateTaskRequest(title="  "),
                actor="op",
                idempotency_key="k",
            )
        assert port.create_calls == []

    async def test_invalid_priority_raises(self) -> None:
        port = _FakeProjectTaskPort()
        with pytest.raises(
            ValidationError, match="Invalid priority"
        ):
            await create_task(
                task_port=port,
                project_id="proj-1",
                request=CreateTaskRequest(
                    title="X", priority="nonsense"
                ),
                actor="op",
                idempotency_key="k",
            )
        assert port.create_calls == []


# ===========================================================================
# update_task_status
# ===========================================================================


class TestUpdateTaskStatus:
    async def test_happy_path_delegates(
        self,
    ) -> None:
        port = _FakeProjectTaskPort()
        result = await update_task_status(
            task_port=port,
            project_id="proj-1",
            task_id="  task-9  ",
            status="in_progress",
            actor="  automation:auto-1  ",
            reason="  starting work  ",
        )

        assert result.status == "in_progress"
        assert len(port.update_calls) == 1
        call = port.update_calls[0]
        assert call["project_id"] == "proj-1"
        assert call["task_id"] == "task-9"
        assert call["status"] == "in_progress"
        assert call["actor"] == "automation:auto-1"
        # ``reason`` is passed through verbatim -- no trimming,
        # no None-to-empty normalization. The adapter forwards it
        # to TaskManager's audit log unchanged.
        assert call["reason"] == "  starting work  "

    async def test_none_reason_passes_through(
        self,
    ) -> None:
        port = _FakeProjectTaskPort()
        await update_task_status(
            task_port=port,
            project_id="proj-1",
            task_id="task-9",
            status="done",
            actor="op",
        )
        assert port.update_calls[0]["reason"] is None

    async def test_empty_project_id_raises(self) -> None:
        port = _FakeProjectTaskPort()
        with pytest.raises(ValidationError, match="project_id"):
            await update_task_status(
                task_port=port,
                project_id="",
                task_id="task-9",
                status="done",
                actor="op",
            )
        assert port.update_calls == []

    async def test_empty_task_id_raises(self) -> None:
        port = _FakeProjectTaskPort()
        with pytest.raises(ValidationError, match="task_id"):
            await update_task_status(
                task_port=port,
                project_id="proj-1",
                task_id="   ",
                status="done",
                actor="op",
            )
        assert port.update_calls == []

    async def test_empty_actor_raises(self) -> None:
        port = _FakeProjectTaskPort()
        with pytest.raises(ValidationError, match="actor"):
            await update_task_status(
                task_port=port,
                project_id="proj-1",
                task_id="task-9",
                status="done",
                actor="",
            )
        assert port.update_calls == []

    async def test_empty_status_raises(self) -> None:
        port = _FakeProjectTaskPort()
        with pytest.raises(ValidationError, match="status"):
            await update_task_status(
                task_port=port,
                project_id="proj-1",
                task_id="task-9",
                status="   ",
                actor="op",
            )
        assert port.update_calls == []

    async def test_invalid_status_raises(self) -> None:
        port = _FakeProjectTaskPort()
        with pytest.raises(
            ValidationError, match="Invalid status"
        ):
            await update_task_status(
                task_port=port,
                project_id="proj-1",
                task_id="task-9",
                status="nonsense",
                actor="op",
            )
        assert port.update_calls == []
