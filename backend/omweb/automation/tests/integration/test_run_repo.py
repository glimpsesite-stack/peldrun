# backend/omweb/automation/tests/integration/test_run_repo.py

"""Integration tests for SqlRunRepository.

Full-stack exercise of the Run persistence path: real SQLite +
Alembic-migrated schema + mappers + domain entities. Every write
is verified by reloading from a FRESH session -- the same
reload-check pattern that caught the missing-column bugs in Phase
2E (see docs/incidents/phase2e.md).

Coverage:
  * Add + Get round-trip
  * Duplicate PK / idempotency_key -> ConcurrencyError
  * find_by_idempotency_key
  * list_by_automation (filter, limit)
  * list_by_project (filter)
  * update_status success (PENDING -> RUNNING -> SUCCEEDED)
  * update_status with stale expected_status -> ConcurrencyError
  * Immutable columns are not overwritten by update_status
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.domain.automation.status import RunStatus
from omweb.automation.domain.execution.run import Run, new_run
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
async def repo(session: AsyncSession) -> SqlRunRepository:
    return SqlRunRepository(session)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


_NOW = "2025-01-01T10:00:00Z"
_ISO = "2025-01-01T10:00:05Z"


def _make_run(
    *,
    automation_id: str = "auto-1",
    project_id: str | None = None,
    idempotency_key: str = "run-key-1",
    trigger_kind: str = "manual",
) -> Run:
    return new_run(
        automation_id=automation_id,
        workflow_version=1,
        trigger_kind=trigger_kind,
        idempotency_key=idempotency_key,
        now_iso=_NOW,
        project_id=project_id,
    )


async def _seed_automation(
    db_config: DatabaseConfig, automation_id: str = "auto-1"
) -> None:
    """Insert a bare automation row so the FK constraint is satisfied."""
    from sqlalchemy import text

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
                "'deepseek', 'deepseek-chat', "
                "'[]', '{}', '{}', '{}', '{}', '{}', '{}', "
                ":now, :now, 1"
                ")"
            ),
            {"id": automation_id, "now": _NOW},
        )
        await sess.commit()


async def _reload(db_config: DatabaseConfig, run_id: str) -> Run | None:
    async with db_config.session_factory() as fresh:
        fresh_repo = SqlRunRepository(fresh)
        return await fresh_repo.get(run_id)


# ---------------------------------------------------------------------------
# Add + Get
# ---------------------------------------------------------------------------


class TestAddAndGet:
    async def test_add_then_get_roundtrip(
        self,
        db_config: DatabaseConfig,
        repo: SqlRunRepository,
    ) -> None:
        await _seed_automation(db_config)
        run = _make_run()

        await repo.add(run)

        recovered = await _reload(db_config, run.id)
        assert recovered is not None
        assert recovered.id == run.id
        assert recovered.automation_id == run.automation_id
        assert recovered.workflow_version == run.workflow_version
        assert recovered.status is RunStatus.PENDING
        assert recovered.trigger_kind == "manual"
        assert recovered.idempotency_key == run.idempotency_key
        assert recovered.started_at is None
        assert recovered.finished_at is None

    async def test_get_missing_returns_none(
        self, repo: SqlRunRepository
    ) -> None:
        assert await repo.get("nonexistent") is None

    async def test_get_empty_id_raises(
        self, repo: SqlRunRepository
    ) -> None:
        with pytest.raises(ValueError, match="run_id"):
            await repo.get("")

    async def test_add_duplicate_id_raises(
        self,
        db_config: DatabaseConfig,
        repo: SqlRunRepository,
    ) -> None:
        await _seed_automation(db_config)
        run = _make_run()
        await repo.add(run)
        with pytest.raises(ConcurrencyError):
            await repo.add(run)

    async def test_add_duplicate_idempotency_key_raises(
        self,
        db_config: DatabaseConfig,
        repo: SqlRunRepository,
    ) -> None:
        await _seed_automation(db_config)
        a = _make_run(idempotency_key="same-key")
        b = _make_run(idempotency_key="same-key")
        await repo.add(a)
        with pytest.raises(ConcurrencyError):
            await repo.add(b)


# ---------------------------------------------------------------------------
# find_by_idempotency_key
# ---------------------------------------------------------------------------


class TestFindByIdempotencyKey:
    async def test_returns_run(
        self,
        db_config: DatabaseConfig,
        repo: SqlRunRepository,
    ) -> None:
        await _seed_automation(db_config)
        run = _make_run(idempotency_key="findme")
        await repo.add(run)

        recovered = await repo.find_by_idempotency_key("findme")
        assert recovered is not None
        assert recovered.id == run.id

    async def test_missing_returns_none(
        self, repo: SqlRunRepository
    ) -> None:
        assert await repo.find_by_idempotency_key("no-such-key") is None

    async def test_empty_key_raises(
        self, repo: SqlRunRepository
    ) -> None:
        with pytest.raises(ValueError, match="idempotency_key"):
            await repo.find_by_idempotency_key("")


# ---------------------------------------------------------------------------
# update_status
# ---------------------------------------------------------------------------


class TestUpdateStatus:
    async def test_transition_pending_to_running_persists(
        self,
        db_config: DatabaseConfig,
        repo: SqlRunRepository,
    ) -> None:
        await _seed_automation(db_config)
        original = _make_run()
        await repo.add(original)

        running = original.with_status(
            RunStatus.RUNNING, now_iso=_ISO
        )
        await repo.update_status(
            running, expected_status=RunStatus.PENDING
        )

        recovered = await _reload(db_config, original.id)
        assert recovered is not None
        assert recovered.status is RunStatus.RUNNING
        assert recovered.started_at == _ISO

    async def test_full_lifecycle_pending_running_succeeded(
        self,
        db_config: DatabaseConfig,
        repo: SqlRunRepository,
    ) -> None:
        await _seed_automation(db_config)
        run = _make_run()
        await repo.add(run)

        running = run.with_status(
            RunStatus.RUNNING, now_iso="2025-01-01T10:00:05Z"
        )
        await repo.update_status(
            running, expected_status=RunStatus.PENDING
        )

        succeeded = running.with_status(
            RunStatus.SUCCEEDED,
            now_iso="2025-01-01T10:00:10Z",
            output_payload={"answer": 42},
        )
        await repo.update_status(
            succeeded, expected_status=RunStatus.RUNNING
        )

        recovered = await _reload(db_config, run.id)
        assert recovered is not None
        assert recovered.status is RunStatus.SUCCEEDED
        assert recovered.output_payload == {"answer": 42}
        assert recovered.finished_at == "2025-01-01T10:00:10Z"

    async def test_stale_expected_status_raises(
        self,
        db_config: DatabaseConfig,
        repo: SqlRunRepository,
    ) -> None:
        await _seed_automation(db_config)
        original = _make_run()
        await repo.add(original)

        # Advance the DB from PENDING -> RUNNING.
        running = original.with_status(
            RunStatus.RUNNING, now_iso=_ISO
        )
        await repo.update_status(
            running, expected_status=RunStatus.PENDING
        )

        # Now attempt a PENDING -> RUNNING transition with a stale
        # expected_status. Must fail.
        duplicate = original.with_status(
            RunStatus.RUNNING, now_iso=_ISO
        )
        with pytest.raises(ConcurrencyError):
            await repo.update_status(
                duplicate, expected_status=RunStatus.PENDING
            )

    async def test_immutable_columns_not_overwritten(
        self,
        db_config: DatabaseConfig,
        repo: SqlRunRepository,
    ) -> None:
        """update_status must not touch identity columns."""
        await _seed_automation(db_config)
        original = _make_run(idempotency_key="immutable-test")
        await repo.add(original)

        running = original.with_status(
            RunStatus.RUNNING, now_iso=_ISO
        )
        await repo.update_status(
            running, expected_status=RunStatus.PENDING
        )

        recovered = await _reload(db_config, original.id)
        assert recovered is not None
        # Identity columns unchanged.
        assert recovered.idempotency_key == "immutable-test"
        assert recovered.automation_id == original.automation_id
        assert recovered.created_at == original.created_at


# ---------------------------------------------------------------------------
# list_by_automation
# ---------------------------------------------------------------------------


class TestListByAutomation:
    async def test_returns_only_matching_automation(
        self,
        db_config: DatabaseConfig,
        repo: SqlRunRepository,
    ) -> None:
        await _seed_automation(db_config, "auto-1")
        await _seed_automation(db_config, "auto-2")

        r1 = _make_run(
            automation_id="auto-1", idempotency_key="k1"
        )
        r2 = _make_run(
            automation_id="auto-2", idempotency_key="k2"
        )
        await repo.add(r1)
        await repo.add(r2)

        results = await repo.list_by_automation("auto-1")
        assert [r.id for r in results] == [r1.id]

    async def test_filters_by_status(
        self,
        db_config: DatabaseConfig,
        repo: SqlRunRepository,
    ) -> None:
        await _seed_automation(db_config)
        r1 = _make_run(idempotency_key="k1")
        r2 = _make_run(idempotency_key="k2")
        await repo.add(r1)
        await repo.add(r2)

        running = r2.with_status(RunStatus.RUNNING, now_iso=_ISO)
        await repo.update_status(
            running, expected_status=RunStatus.PENDING
        )

        results = await repo.list_by_automation(
            "auto-1", status=RunStatus.RUNNING
        )
        assert [r.id for r in results] == [r2.id]

    async def test_empty_automation_id_raises(
        self, repo: SqlRunRepository
    ) -> None:
        with pytest.raises(ValueError, match="automation_id"):
            await repo.list_by_automation("")


# ---------------------------------------------------------------------------
# list_by_project
# ---------------------------------------------------------------------------


class TestListByProject:
    async def test_returns_only_matching_project(
        self,
        db_config: DatabaseConfig,
        repo: SqlRunRepository,
    ) -> None:
        await _seed_automation(db_config, "auto-1")
        await _seed_automation(db_config, "auto-2")

        r1 = _make_run(
            automation_id="auto-1",
            project_id="proj-A",
            idempotency_key="k1",
        )
        r2 = _make_run(
            automation_id="auto-2",
            project_id="proj-B",
            idempotency_key="k2",
        )
        await repo.add(r1)
        await repo.add(r2)

        results = await repo.list_by_project("proj-A")
        assert [r.id for r in results] == [r1.id]

    async def test_empty_project_id_raises(
        self, repo: SqlRunRepository
    ) -> None:
        with pytest.raises(ValueError, match="project_id"):
            await repo.list_by_project("")
