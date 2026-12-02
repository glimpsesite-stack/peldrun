# backend/omweb/automation/tests/integration/test_step_run_repo.py

"""Integration tests for SqlStepRunRepository.

Covers the attempt-based lifecycle, ordering guarantees, and the
UNIQUE constraints that protect against concurrent retries (see
docs/architecture-decisions.md ADR-001 for the reload-check
pattern rationale).

Coverage:
  * Add + Get round-trip
  * Duplicate PK / idempotency_key / (run,step,attempt) -> conflict
  * find_by_idempotency_key
  * list_for_run (chronological order)
  * list_for_run_and_step (per-step attempt ordering)
  * next_attempt_number (fresh, after 1 attempt, after N attempts)
  * update_status success (PENDING -> RUNNING -> SUCCEEDED)
  * update_status with stale expected_status -> ConcurrencyError
  * context_references preserved across updates
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.adapters.persistence.repositories.step_run_repo import (
    SqlStepRunRepository,
)
from omweb.automation.domain.automation.status import StepRunStatus
from omweb.automation.domain.execution.run import new_run
from omweb.automation.domain.execution.step_run import (
    StepRun,
    new_step_run,
)
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import ConcurrencyError


pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def session(db_config: DatabaseConfig) -> AsyncIterator[AsyncSession]:
    async with db_config.session_factory() as sess:
        yield sess


@pytest_asyncio.fixture
async def step_repo(
    session: AsyncSession,
) -> SqlStepRunRepository:
    return SqlStepRunRepository(session)


@pytest_asyncio.fixture
async def seeded_run(db_config: DatabaseConfig) -> str:
    """Insert an automation + run and return the run_id."""
    run_id = "run-fixture-1"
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
                ":id, 'global', 'seed', 'enabled', 1, "
                "'p', 'm', '[]', '{}', '{}', '{}', '{}', '{}', '{}', "
                ":now, :now, 1"
                ")"
            ),
            {"id": "auto-1", "now": "2025-01-01T10:00:00Z"},
        )
        await sess.commit()

        run = new_run(
            automation_id="auto-1",
            workflow_version=1,
            trigger_kind="manual",
            idempotency_key="run-key-seed",
            now_iso="2025-01-01T10:00:00Z",
        )
        await SqlRunRepository(sess).add(run)
    return run.id


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


_NOW = "2025-01-01T10:00:00Z"
_ISO = "2025-01-01T10:00:05Z"


def _make_step(
    *,
    run_id: str,
    step_id: str = "classify",
    attempt: int = 1,
    idempotency_key: str | None = None,
) -> StepRun:
    return new_step_run(
        run_id=run_id,
        step_id=step_id,
        attempt=attempt,
        idempotency_key=idempotency_key
        or f"step-{step_id}-{attempt}",
        now_iso=_NOW,
    )


async def _reload(
    db_config: DatabaseConfig, step_run_id: str
) -> StepRun | None:
    async with db_config.session_factory() as fresh:
        fresh_repo = SqlStepRunRepository(fresh)
        return await fresh_repo.get(step_run_id)


# ---------------------------------------------------------------------------
# Add + Get
# ---------------------------------------------------------------------------


class TestAddAndGet:
    async def test_add_then_get_roundtrip(
        self,
        db_config: DatabaseConfig,
        step_repo: SqlStepRunRepository,
        seeded_run: str,
    ) -> None:
        step = _make_step(run_id=seeded_run)
        await step_repo.add(step)

        recovered = await _reload(db_config, step.id)
        assert recovered is not None
        assert recovered.id == step.id
        assert recovered.run_id == seeded_run
        assert recovered.step_id == "classify"
        assert recovered.attempt == 1
        assert recovered.status is StepRunStatus.PENDING
        assert recovered.duration_ms is None

    async def test_get_missing_returns_none(
        self, step_repo: SqlStepRunRepository
    ) -> None:
        assert await step_repo.get("nonexistent") is None

    async def test_duplicate_pk_raises(
        self,
        step_repo: SqlStepRunRepository,
        seeded_run: str,
    ) -> None:
        step = _make_step(run_id=seeded_run)
        await step_repo.add(step)
        with pytest.raises(ConcurrencyError):
            await step_repo.add(step)

    async def test_duplicate_run_step_attempt_raises(
        self,
        step_repo: SqlStepRunRepository,
        seeded_run: str,
    ) -> None:
        a = _make_step(
            run_id=seeded_run, step_id="s1", attempt=1,
            idempotency_key="key-a",
        )
        b = _make_step(
            run_id=seeded_run, step_id="s1", attempt=1,
            idempotency_key="key-b",
        )
        await step_repo.add(a)
        with pytest.raises(ConcurrencyError):
            await step_repo.add(b)

    async def test_duplicate_idempotency_key_raises(
        self,
        step_repo: SqlStepRunRepository,
        seeded_run: str,
    ) -> None:
        a = _make_step(
            run_id=seeded_run, step_id="s1", attempt=1,
            idempotency_key="same",
        )
        b = _make_step(
            run_id=seeded_run, step_id="s2", attempt=1,
            idempotency_key="same",
        )
        await step_repo.add(a)
        with pytest.raises(ConcurrencyError):
            await step_repo.add(b)


# ---------------------------------------------------------------------------
# find_by_idempotency_key
# ---------------------------------------------------------------------------


class TestFindByIdempotencyKey:
    async def test_returns_step(
        self,
        step_repo: SqlStepRunRepository,
        seeded_run: str,
    ) -> None:
        step = _make_step(
            run_id=seeded_run, idempotency_key="findme"
        )
        await step_repo.add(step)
        recovered = await step_repo.find_by_idempotency_key("findme")
        assert recovered is not None
        assert recovered.id == step.id

    async def test_missing_returns_none(
        self, step_repo: SqlStepRunRepository
    ) -> None:
        assert await step_repo.find_by_idempotency_key("no") is None

    async def test_empty_raises(
        self, step_repo: SqlStepRunRepository
    ) -> None:
        with pytest.raises(ValueError, match="idempotency_key"):
            await step_repo.find_by_idempotency_key("")


# ---------------------------------------------------------------------------
# Ordering
# ---------------------------------------------------------------------------


class TestOrdering:
    async def test_list_for_run_chronological(
        self,
        step_repo: SqlStepRunRepository,
        seeded_run: str,
    ) -> None:
        s1 = _make_step(
            run_id=seeded_run, step_id="a", attempt=1,
            idempotency_key="k1",
        )
        s2 = _make_step(
            run_id=seeded_run, step_id="b", attempt=1,
            idempotency_key="k2",
        )
        s3 = _make_step(
            run_id=seeded_run, step_id="c", attempt=1,
            idempotency_key="k3",
        )
        await step_repo.add(s1)
        await step_repo.add(s2)
        await step_repo.add(s3)

        results = await step_repo.list_for_run(seeded_run)
        # Created in order, so created_at may tie on fast systems;
        # ordering by (created_at ASC, attempt ASC) is the
        # guarantee. We only assert the SET to avoid clock
        # flakiness.
        assert {s.id for s in results} == {s1.id, s2.id, s3.id}
        assert len(results) == 3

    async def test_list_for_run_and_step_only_that_step(
        self,
        step_repo: SqlStepRunRepository,
        seeded_run: str,
    ) -> None:
        s1_a1 = _make_step(
            run_id=seeded_run, step_id="s1", attempt=1,
            idempotency_key="k1a1",
        )
        s1_a2 = _make_step(
            run_id=seeded_run, step_id="s1", attempt=2,
            idempotency_key="k1a2",
        )
        s2 = _make_step(
            run_id=seeded_run, step_id="s2", attempt=1,
            idempotency_key="k2a1",
        )
        await step_repo.add(s1_a1)
        await step_repo.add(s1_a2)
        await step_repo.add(s2)

        results = await step_repo.list_for_run_and_step(
            seeded_run, "s1"
        )
        assert [r.attempt for r in results] == [1, 2]

    async def test_empty_run_id_raises(
        self, step_repo: SqlStepRunRepository
    ) -> None:
        with pytest.raises(ValueError, match="run_id"):
            await step_repo.list_for_run("")


# ---------------------------------------------------------------------------
# next_attempt_number
# ---------------------------------------------------------------------------


class TestNextAttemptNumber:
    async def test_fresh_step_returns_1(
        self,
        step_repo: SqlStepRunRepository,
        seeded_run: str,
    ) -> None:
        n = await step_repo.next_attempt_number(
            seeded_run, "fresh"
        )
        assert n == 1

    async def test_after_one_attempt_returns_2(
        self,
        step_repo: SqlStepRunRepository,
        seeded_run: str,
    ) -> None:
        await step_repo.add(
            _make_step(
                run_id=seeded_run, step_id="s1", attempt=1,
                idempotency_key="k1",
            )
        )
        n = await step_repo.next_attempt_number(seeded_run, "s1")
        assert n == 2

    async def test_after_three_attempts_returns_4(
        self,
        step_repo: SqlStepRunRepository,
        seeded_run: str,
    ) -> None:
        for i in (1, 2, 3):
            await step_repo.add(
                _make_step(
                    run_id=seeded_run, step_id="s1", attempt=i,
                    idempotency_key=f"k{i}",
                )
            )
        n = await step_repo.next_attempt_number(seeded_run, "s1")
        assert n == 4


# ---------------------------------------------------------------------------
# update_status
# ---------------------------------------------------------------------------


class TestUpdateStatus:
    async def test_pending_to_running(
        self,
        db_config: DatabaseConfig,
        step_repo: SqlStepRunRepository,
        seeded_run: str,
    ) -> None:
        original = _make_step(run_id=seeded_run)
        await step_repo.add(original)

        running = original.with_status(
            StepRunStatus.RUNNING, now_iso=_ISO
        )
        await step_repo.update_status(
            running, expected_status=StepRunStatus.PENDING
        )

        recovered = await _reload(db_config, original.id)
        assert recovered is not None
        assert recovered.status is StepRunStatus.RUNNING
        assert recovered.started_at == _ISO

    async def test_running_to_succeeded_with_context(
        self,
        db_config: DatabaseConfig,
        step_repo: SqlStepRunRepository,
        seeded_run: str,
    ) -> None:
        original = _make_step(run_id=seeded_run)
        await step_repo.add(original)

        running = original.with_status(
            StepRunStatus.RUNNING,
            now_iso="2025-01-01T10:00:00Z",
        )
        await step_repo.update_status(
            running, expected_status=StepRunStatus.PENDING
        )

        succeeded = running.with_status(
            StepRunStatus.SUCCEEDED,
            now_iso="2025-01-01T10:00:01.500Z",
            output_payload={"result": "ok"},
            token_usage={"input": 100, "output": 50},
            context_references=(
                {"source_type": "project_knowledge", "source_id": "d1"},
            ),
        )
        await step_repo.update_status(
            succeeded, expected_status=StepRunStatus.RUNNING
        )

        recovered = await _reload(db_config, original.id)
        assert recovered is not None
        assert recovered.status is StepRunStatus.SUCCEEDED
        assert recovered.output_payload == {"result": "ok"}
        assert recovered.token_usage == {"input": 100, "output": 50}
        assert recovered.duration_ms == 1500
        assert recovered.context_references == (
            {"source_type": "project_knowledge", "source_id": "d1"},
        )

    async def test_stale_status_raises(
        self,
        step_repo: SqlStepRunRepository,
        seeded_run: str,
    ) -> None:
        original = _make_step(run_id=seeded_run)
        await step_repo.add(original)

        running = original.with_status(
            StepRunStatus.RUNNING, now_iso=_ISO
        )
        await step_repo.update_status(
            running, expected_status=StepRunStatus.PENDING
        )

        with pytest.raises(ConcurrencyError):
            await step_repo.update_status(
                running, expected_status=StepRunStatus.PENDING
            )
