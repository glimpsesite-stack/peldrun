# backend/omweb/automation/tests/integration/test_intake.py

"""Integration tests for ``dispatch_due_schedules``.

Uses a fake scheduler + fake automation repo, real
``SqlRunRepository`` and ``SqliteDurableQueue`` (against the real
DB). Covers all three misfire policies, disabled/missing automation
handling, and error recovery via ``release_claim``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.adapters.queue.sqlite_queue import (
    SqliteDurableQueue,
)
from omweb.automation.application.triggers.intake import (
    dispatch_due_schedules,
)
from omweb.automation.domain.automation.entity import (
    Automation,
    AutomationScope,
    ModelSelection,
)
from omweb.automation.domain.automation.status import (
    AutomationStatus,
    ScopeType,
)
from omweb.automation.ports.scheduler import (
    ScheduledRunRequest,
)
from omweb.automation.shared.db.session import DatabaseConfig


pytestmark = pytest.mark.asyncio

_NOW = "2025-01-01T10:00:00Z"
_NOW_PLUS_1H = "2025-01-01T11:00:00Z"


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _FakeAutomationRepo:
    def __init__(self, automations: dict[str, Automation]):
        self._automations = automations

    async def get(
        self, aid: str, *, include_deleted: bool = False
    ) -> Automation | None:
        return self._automations.get(aid)


class _FakeScheduler:
    """In-memory scheduler for testing policy behavior."""

    def __init__(
        self,
        requests: list[ScheduledRunRequest],
        fire_times: dict[str, list[str]] | None = None,
    ):
        self._requests = list(requests)
        self._fire_times = fire_times or {}
        self._fire_index: dict[str, int] = {}
        self.completed: list[tuple[ScheduledRunRequest, str | None]] = []
        self.released: list[ScheduledRunRequest] = []

    async def claim_due_schedules(
        self, now_iso: str, *, max_count: int = 10
    ) -> list[ScheduledRunRequest]:
        claimed = self._requests[:max_count]
        self._requests = self._requests[max_count:]
        return claimed

    async def complete_fire(
        self,
        request: ScheduledRunRequest,
        *,
        next_fire_at: str | None,
        now_iso: str,
    ) -> None:
        self.completed.append((request, next_fire_at))

    async def release_claim(
        self, request: ScheduledRunRequest, *, now_iso: str
    ) -> None:
        self.released.append(request)

    async def compute_next_fire(
        self, schedule_id: str, *, after_iso: str
    ) -> str | None:
        times = self._fire_times.get(schedule_id, [])
        idx = self._fire_index.get(schedule_id, 0)
        self._fire_index[schedule_id] = idx + 1
        if idx >= len(times):
            return None
        return times[idx]

    async def preview_next_fires(
        self,
        schedule_id: str,
        *,
        count: int = 5,
        from_iso: str | None = None,
    ) -> list[str]:
        return self._fire_times.get(schedule_id, [])[:count]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def session(db_config: DatabaseConfig) -> AsyncIterator[AsyncSession]:
    async with db_config.session_factory() as sess:
        yield sess


def _make_automation(
    *,
    aid: str = "auto-1",
    status: AutomationStatus = AutomationStatus.ENABLED,
) -> Automation:
    return Automation(
        id=aid,
        name="test",
        scope=AutomationScope(type=ScopeType.GLOBAL),
        status=status,
        workflow_version=1,
        model=ModelSelection(provider_id="p", model_id="m"),
        created_at=_NOW,
        updated_at=_NOW,
    )


def _make_request(
    *,
    schedule_id: str = "sched-1",
    automation_id: str = "auto-1",
    scheduled_for: str = "2025-01-01T09:00:00Z",
    policy: str = "skip",
    max_catch_up: int = 10,
) -> ScheduledRunRequest:
    return ScheduledRunRequest(
        schedule_id=schedule_id,
        automation_id=automation_id,
        scheduled_for=scheduled_for,
        idempotency_key=f"sched:{schedule_id}:{scheduled_for}",
        misfire_policy=policy,
        max_catch_up=max_catch_up,
    )


async def _seed_workflow(db_config: DatabaseConfig) -> None:
    """Seed automation + workflow with a single END step for auto-1.

    The automations row MUST exist first -- workflow_definitions
    FK-references automations.id. The intake tests use a fake
    AutomationRepository, but create_run still writes into `runs`,
    which also FK-references automations.
    """
    async with db_config.session_factory() as sess:
        await sess.execute(
            text(
                "INSERT INTO automations ("
                "id, scope_type, name, status, workflow_version, "
                "model_provider_id, model_model_id, "
                "triggers_json, context_json, policies_json, "
                "budgets_json, concurrency_json, "
                "failure_policy_json, retention_policy_json, "
                "created_at, updated_at, revision"
                ") VALUES ("
                "'auto-1', 'global', 'seed', 'enabled', 1, "
                "'p', 'm', '[]', '{}', '{}', '{}', '{}', '{}', '{}', "
                ":now, :now, 1"
                ")"
            ),
            {"now": _NOW},
        )
        await sess.execute(
            text(
                "INSERT INTO workflow_definitions ("
                "id, automation_id, name, current_version, "
                "created_at, updated_at"
                ") VALUES ("
                "'wf-def-1', 'auto-1', 'test', 1, :now, :now"
                ")"
            ),
            {"now": _NOW},
        )
        await sess.execute(
            text(
                "INSERT INTO workflow_versions ("
                "id, definition_id, version, created_by, "
                "created_at, metadata_json"
                ") VALUES ("
                "'wf-ver-1', 'wf-def-1', 1, 'test', :now, '{}'"
                ")"
            ),
            {"now": _NOW},
        )
        await sess.execute(
            text(
                "INSERT INTO workflow_steps ("
                "id, workflow_version_id, step_id, order_index, "
                "type, inputs_json, settings_json, "
                "branches_json, retry_json, timeout_seconds"
                ") VALUES ("
                "'step-1', 'wf-ver-1', 'end', 0, 'end', "
                "'{}', '{}', '{}', '{}', 300"
                ")"
            )
        )
        await sess.commit()


# ---------------------------------------------------------------------------
# Skip policy
# ---------------------------------------------------------------------------


class TestSkipPolicy:
    async def test_fires_once_and_advances_past_now(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_workflow(db_config)
        automation = _make_automation()
        request = _make_request(policy="skip")
        scheduler = _FakeScheduler(
            [request],
            fire_times={
                "sched-1": [
                    "2025-01-01T10:00:00Z",  # still <= now
                    "2025-01-01T11:00:00Z",  # first past now
                ]
            },
        )

        result = await dispatch_due_schedules(
            scheduler=scheduler,
            automation_repo=_FakeAutomationRepo(
                {"auto-1": automation}
            ),
            run_repo=SqlRunRepository(session),
            queue=SqliteDurableQueue(session),
            now_iso=_NOW,
        )
        await session.commit()

        assert result.claimed == 1
        assert result.fired == 1
        assert result.skipped == 0
        assert len(scheduler.completed) == 1
        _req, next_fire = scheduler.completed[0]
        assert next_fire == _NOW_PLUS_1H


# ---------------------------------------------------------------------------
# Run_once policy
# ---------------------------------------------------------------------------


class TestRunOncePolicy:
    async def test_fires_once_and_advances_by_one_slot(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_workflow(db_config)
        automation = _make_automation()
        request = _make_request(policy="run_once")
        scheduler = _FakeScheduler(
            [request],
            fire_times={
                "sched-1": ["2025-01-01T10:00:00Z"]
            },
        )

        result = await dispatch_due_schedules(
            scheduler=scheduler,
            automation_repo=_FakeAutomationRepo(
                {"auto-1": automation}
            ),
            run_repo=SqlRunRepository(session),
            queue=SqliteDurableQueue(session),
            now_iso=_NOW,
        )
        await session.commit()

        assert result.fired == 1
        # One slot advanced (not past now).
        _req, next_fire = scheduler.completed[0]
        assert next_fire == "2025-01-01T10:00:00Z"


# ---------------------------------------------------------------------------
# Catch-up policy
# ---------------------------------------------------------------------------


class TestCatchUpPolicy:
    async def test_fires_all_missed_slots(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_workflow(db_config)
        automation = _make_automation()
        request = _make_request(
            policy="catch_up",
            scheduled_for="2025-01-01T07:00:00Z",
        )
        scheduler = _FakeScheduler(
            [request],
            fire_times={
                "sched-1": [
                    "2025-01-01T08:00:00Z",
                    "2025-01-01T09:00:00Z",
                    "2025-01-01T10:00:00Z",  # equals now -> not "past"
                    "2025-01-01T11:00:00Z",
                ]
            },
        )

        result = await dispatch_due_schedules(
            scheduler=scheduler,
            automation_repo=_FakeAutomationRepo(
                {"auto-1": automation}
            ),
            run_repo=SqlRunRepository(session),
            queue=SqliteDurableQueue(session),
            now_iso=_NOW,
        )
        await session.commit()

        # Slots 07:00, 08:00, 09:00, 10:00 all fired (4 runs).
        # 11:00 > now -> stopped.
        assert result.fired == 4
        _req, next_fire = scheduler.completed[0]
        assert next_fire == _NOW_PLUS_1H

    async def test_stops_at_max_catch_up(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_workflow(db_config)
        automation = _make_automation()
        request = _make_request(
            policy="catch_up",
            scheduled_for="2025-01-01T07:00:00Z",
            max_catch_up=2,
        )
        scheduler = _FakeScheduler(
            [request],
            fire_times={
                "sched-1": [
                    "2025-01-01T08:00:00Z",
                    "2025-01-01T09:00:00Z",
                    "2025-01-01T10:00:00Z",
                    "2025-01-01T11:00:00Z",
                ]
            },
        )

        result = await dispatch_due_schedules(
            scheduler=scheduler,
            automation_repo=_FakeAutomationRepo(
                {"auto-1": automation}
            ),
            run_repo=SqlRunRepository(session),
            queue=SqliteDurableQueue(session),
            now_iso=_NOW,
        )
        await session.commit()

        # Only 2 runs (cap), schedule still not caught up.
        assert result.fired == 2
        _req, next_fire = scheduler.completed[0]
        # Schedule continues at the next missed slot.
        assert next_fire == "2025-01-01T09:00:00Z"


# ---------------------------------------------------------------------------
# Automation state
# ---------------------------------------------------------------------------


class TestAutomationState:
    async def test_disabled_automation_skipped(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_workflow(db_config)
        automation = _make_automation(
            status=AutomationStatus.PAUSED
        )
        scheduler = _FakeScheduler([_make_request()])

        result = await dispatch_due_schedules(
            scheduler=scheduler,
            automation_repo=_FakeAutomationRepo(
                {"auto-1": automation}
            ),
            run_repo=SqlRunRepository(session),
            queue=SqliteDurableQueue(session),
            now_iso=_NOW,
        )
        await session.commit()

        assert result.fired == 0
        assert result.skipped == 1
        # Schedule completed, not released.
        assert len(scheduler.completed) == 1
        _req, next_fire = scheduler.completed[0]
        assert next_fire is None

    async def test_missing_automation_skipped(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        scheduler = _FakeScheduler([_make_request()])

        result = await dispatch_due_schedules(
            scheduler=scheduler,
            automation_repo=_FakeAutomationRepo({}),
            run_repo=SqlRunRepository(session),
            queue=SqliteDurableQueue(session),
            now_iso=_NOW,
        )
        await session.commit()

        assert result.fired == 0
        assert result.skipped == 1
        _req, next_fire = scheduler.completed[0]
        assert next_fire is None


# ---------------------------------------------------------------------------
# Error recovery
# ---------------------------------------------------------------------------


class TestErrorRecovery:
    async def test_create_run_failure_releases_claim(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A DB error during create_run triggers release_claim."""
        automation = _make_automation()
        request = _make_request()

        async def _boom(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("simulated DB failure")

        monkeypatch.setattr(
            "omweb.automation.application.triggers.intake.create_run",
            _boom,
        )

        scheduler = _FakeScheduler([request])

        result = await dispatch_due_schedules(
            scheduler=scheduler,
            automation_repo=_FakeAutomationRepo(
                {"auto-1": automation}
            ),
            run_repo=SqlRunRepository(session),
            queue=SqliteDurableQueue(session),
            now_iso=_NOW,
        )
        await session.commit()

        assert result.fired == 0
        assert len(result.errors) == 1
        assert len(scheduler.released) == 1
        assert len(scheduler.completed) == 0


# ---------------------------------------------------------------------------
# Idempotency
# ---------------------------------------------------------------------------


class TestIdempotency:
    async def test_same_request_twice_creates_one_run(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_workflow(db_config)
        automation = _make_automation()

        scheduler1 = _FakeScheduler([_make_request()])
        await dispatch_due_schedules(
            scheduler=scheduler1,
            automation_repo=_FakeAutomationRepo(
                {"auto-1": automation}
            ),
            run_repo=SqlRunRepository(session),
            queue=SqliteDurableQueue(session),
            now_iso=_NOW,
        )
        await session.commit()

        # Second dispatch with the same request (same idempotency key).
        scheduler2 = _FakeScheduler([_make_request()])
        result = await dispatch_due_schedules(
            scheduler=scheduler2,
            automation_repo=_FakeAutomationRepo(
                {"auto-1": automation}
            ),
            run_repo=SqlRunRepository(session),
            queue=SqliteDurableQueue(session),
            now_iso=_NOW,
        )
        await session.commit()

        # create_run returns the existing run -- fired count still 1.
        assert result.fired == 1

        # Verify only one row exists in `runs` for this automation.
        async with db_config.session_factory() as fresh:
            row = await fresh.execute(
                text(
                    "SELECT COUNT(*) FROM runs WHERE "
                    "automation_id = 'auto-1'"
                )
            )
            count = row.scalar_one()
            assert count == 1
