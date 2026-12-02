# backend/omweb/automation/tests/integration/test_automation_repo.py

"""Integration tests for SqlAutomationRepository.

These tests exercise the FULL stack -- SQLAlchemy + real SQLite +
Alembic-migrated schema + mappers + domain entities -- against the
throwaway database provided by the `db_config` fixture (which runs
migrations on a fresh temp file per test).

Coverage:
  * Insert + read round-trip
  * Missing-row handling (None vs ValueError)
  * Soft-delete filtering
  * Optimistic concurrency (update with stale revision)
  * UPDATE actually persists (fresh session reload)
  * `deleted_at` untouched by `update` (see repo docstring point 4)
  * Scope isolation (list_global vs list_for_project)
  * Status filtering
  * Hard limit cap

Every test that writes uses a FRESH session for the verification
step to prove the data actually landed in SQLite, not just in the
session's identity map. This is the "reload check" pattern from the
Phase 2E incidents -- it is what would have caught the missing-column
bugs before they reached production.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.automation_repo import (
    SqlAutomationRepository,
)
from omweb.automation.domain.automation.entity import (
    Automation,
    AutomationScope,
    ModelSelection,
    new_automation,
)
from omweb.automation.domain.automation.status import (
    AutomationStatus,
    ScopeType,
)
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import ConcurrencyError


pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def session(db_config: DatabaseConfig) -> AsyncIterator[AsyncSession]:
    """A single AsyncSession scoped to one test."""
    async with db_config.session_factory() as sess:
        yield sess


@pytest_asyncio.fixture
async def repo(session: AsyncSession) -> SqlAutomationRepository:
    return SqlAutomationRepository(session)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


_NOW = "2025-01-01T10:00:00Z"


def _make_global(name: str = "global-auto") -> Automation:
    return new_automation(
        name=name,
        scope=AutomationScope(type=ScopeType.GLOBAL),
        workflow_version=1,
        model=ModelSelection(provider_id="deepseek", model_id="deepseek-chat"),
        now_iso=_NOW,
    )


def _make_project(
    project_id: str, name: str = "project-auto"
) -> Automation:
    return new_automation(
        name=name,
        scope=AutomationScope(
            type=ScopeType.PROJECT, project_id=project_id
        ),
        workflow_version=1,
        model=ModelSelection(provider_id="deepseek", model_id="deepseek-chat"),
        now_iso=_NOW,
    )


async def _reload(
    db_config: DatabaseConfig, automation_id: str
) -> Automation | None:
    """Reload from a FRESH session to verify the DB (not the cache)."""
    async with db_config.session_factory() as fresh:
        fresh_repo = SqlAutomationRepository(fresh)
        return await fresh_repo.get(automation_id, include_deleted=True)


# ---------------------------------------------------------------------------
# Add + Get
# ---------------------------------------------------------------------------


class TestAddAndGet:
    async def test_add_then_get_roundtrip(
        self,
        repo: SqlAutomationRepository,
        db_config: DatabaseConfig,
    ) -> None:
        automation = _make_global()
        await repo.add(automation)

        recovered = await _reload(db_config, automation.id)
        assert recovered is not None
        assert recovered.id == automation.id
        assert recovered.name == automation.name
        assert recovered.status is AutomationStatus.ENABLED
        assert recovered.revision == 1
        assert recovered.scope.type is ScopeType.GLOBAL

    async def test_get_missing_returns_none(
        self, repo: SqlAutomationRepository
    ) -> None:
        assert await repo.get("nonexistent-id") is None

    async def test_get_empty_id_raises(
        self, repo: SqlAutomationRepository
    ) -> None:
        with pytest.raises(ValueError, match="automation_id"):
            await repo.get("")

    async def test_add_duplicate_id_raises_concurrency_error(
        self, repo: SqlAutomationRepository
    ) -> None:
        automation = _make_global()
        await repo.add(automation)
        with pytest.raises(ConcurrencyError):
            await repo.add(automation)


# ---------------------------------------------------------------------------
# Update
# ---------------------------------------------------------------------------


class TestUpdate:
    async def test_update_persists_change(
        self,
        repo: SqlAutomationRepository,
        db_config: DatabaseConfig,
    ) -> None:
        original = _make_global()
        await repo.add(original)

        paused = original.with_status(
            AutomationStatus.PAUSED, now_iso="2025-01-02T00:00:00Z"
        )
        await repo.update(paused, expected_revision=original.revision)

        recovered = await _reload(db_config, original.id)
        assert recovered is not None
        assert recovered.status is AutomationStatus.PAUSED
        assert recovered.revision == 2

    async def test_update_with_stale_revision_raises(
        self,
        repo: SqlAutomationRepository,
    ) -> None:
        original = _make_global()
        await repo.add(original)

        # Bump the DB row revision directly.
        paused = original.with_status(
            AutomationStatus.PAUSED, now_iso="2025-01-02T00:00:00Z"
        )
        await repo.update(paused, expected_revision=1)

        # Now attempt another update with the ORIGINAL revision.
        disabled = original.with_status(
            AutomationStatus.DISABLED, now_iso="2025-01-03T00:00:00Z"
        )
        with pytest.raises(ConcurrencyError):
            await repo.update(disabled, expected_revision=1)

    async def test_update_does_not_touch_deleted_at(
        self,
        repo: SqlAutomationRepository,
        db_config: DatabaseConfig,
    ) -> None:
        """update() must never resurrect a soft-deleted row."""
        original = _make_global()
        await repo.add(original)

        # Soft-delete the row.
        await repo.soft_delete(
            original.id,
            expected_revision=1,
            now_iso="2025-01-02T00:00:00Z",
        )

        # Load with include_deleted=True, transition status, and
        # update with the CURRENT revision (2).
        async with db_config.session_factory() as fresh:
            fresh_repo = SqlAutomationRepository(fresh)
            deleted = await fresh_repo.get(
                original.id, include_deleted=True
            )
            assert deleted is not None
            assert deleted.deleted_at is not None

            re_paused = deleted.with_status(
                AutomationStatus.PAUSED,
                now_iso="2025-01-03T00:00:00Z",
            )
            await fresh_repo.update(
                re_paused, expected_revision=deleted.revision
            )

        recovered = await _reload(db_config, original.id)
        assert recovered is not None
        # deleted_at must still be set -- update() does NOT touch it.
        assert recovered.deleted_at == "2025-01-02T00:00:00Z"
        assert recovered.status is AutomationStatus.PAUSED


# ---------------------------------------------------------------------------
# Soft delete
# ---------------------------------------------------------------------------


class TestSoftDelete:
    async def test_soft_delete_sets_deleted_at(
        self,
        repo: SqlAutomationRepository,
        db_config: DatabaseConfig,
    ) -> None:
        original = _make_global()
        await repo.add(original)

        await repo.soft_delete(
            original.id,
            expected_revision=1,
            now_iso="2025-01-02T00:00:00Z",
        )

        recovered = await _reload(db_config, original.id)
        assert recovered is not None
        assert recovered.deleted_at == "2025-01-02T00:00:00Z"
        assert recovered.revision == 2

    async def test_get_hides_soft_deleted_by_default(
        self, repo: SqlAutomationRepository
    ) -> None:
        original = _make_global()
        await repo.add(original)
        await repo.soft_delete(
            original.id,
            expected_revision=1,
            now_iso="2025-01-02T00:00:00Z",
        )

        assert await repo.get(original.id) is None
        # But the row is still there with include_deleted=True.
        recovered = await repo.get(original.id, include_deleted=True)
        assert recovered is not None
        assert recovered.deleted_at is not None

    async def test_soft_delete_on_already_deleted_raises(
        self, repo: SqlAutomationRepository
    ) -> None:
        original = _make_global()
        await repo.add(original)
        await repo.soft_delete(
            original.id, expected_revision=1, now_iso="2025-01-02T00:00:00Z"
        )
        with pytest.raises(ConcurrencyError):
            await repo.soft_delete(
                original.id,
                expected_revision=2,
                now_iso="2025-01-03T00:00:00Z",
            )

    async def test_soft_delete_with_stale_revision_raises(
        self, repo: SqlAutomationRepository
    ) -> None:
        original = _make_global()
        await repo.add(original)
        with pytest.raises(ConcurrencyError):
            await repo.soft_delete(
                original.id,
                expected_revision=99,
                now_iso="2025-01-02T00:00:00Z",
            )


# ---------------------------------------------------------------------------
# List global
# ---------------------------------------------------------------------------


class TestListGlobal:
    async def test_returns_only_global_scope(
        self, repo: SqlAutomationRepository
    ) -> None:
        g1 = _make_global("g1")
        g2 = _make_global("g2")
        p1 = _make_project("proj-1", "p1")
        await repo.add(g1)
        await repo.add(g2)
        await repo.add(p1)

        results = await repo.list_global()
        names = {a.name for a in results}
        assert names == {"g1", "g2"}

    async def test_filters_by_status(
        self, repo: SqlAutomationRepository
    ) -> None:
        g1 = _make_global("g1")
        g2 = _make_global("g2")
        await repo.add(g1)
        await repo.add(g2)
        # Pause g2.
        paused = g2.with_status(
            AutomationStatus.PAUSED, now_iso="2025-01-02T00:00:00Z"
        )
        await repo.update(paused, expected_revision=1)

        results = await repo.list_global(status=AutomationStatus.PAUSED)
        assert [a.name for a in results] == ["g2"]

    async def test_excludes_deleted_by_default(
        self, repo: SqlAutomationRepository
    ) -> None:
        g1 = _make_global("g1")
        g2 = _make_global("g2")
        await repo.add(g1)
        await repo.add(g2)
        await repo.soft_delete(
            g1.id, expected_revision=1, now_iso="2025-01-02T00:00:00Z"
        )

        results = await repo.list_global()
        assert [a.name for a in results] == ["g2"]

        results_with_deleted = await repo.list_global(include_deleted=True)
        assert {a.name for a in results_with_deleted} == {"g1", "g2"}

    async def test_limit_is_capped(
        self, repo: SqlAutomationRepository
    ) -> None:
        # Not testing 200 rows here (slow); instead assert the cap
        # exists at the module level so a future regression is
        # caught by code review even without a heavy test.
        from omweb.automation.adapters.persistence.repositories import (
            automation_repo as module,
        )

        assert module._HARD_LIMIT_CAP == 200

    async def test_empty_when_no_globals(
        self, repo: SqlAutomationRepository
    ) -> None:
        await repo.add(_make_project("proj-1"))
        assert await repo.list_global() == []


# ---------------------------------------------------------------------------
# List for project
# ---------------------------------------------------------------------------


class TestListForProject:
    async def test_returns_only_matching_project(
        self, repo: SqlAutomationRepository
    ) -> None:
        p1_a = _make_project("proj-1", "p1-a")
        p1_b = _make_project("proj-1", "p1-b")
        p2 = _make_project("proj-2", "p2")
        g = _make_global()
        await repo.add(p1_a)
        await repo.add(p1_b)
        await repo.add(p2)
        await repo.add(g)

        results = await repo.list_for_project("proj-1")
        names = {a.name for a in results}
        assert names == {"p1-a", "p1-b"}

    async def test_excludes_global_scope(
        self, repo: SqlAutomationRepository
    ) -> None:
        await repo.add(_make_global())
        await repo.add(_make_project("proj-1"))
        results = await repo.list_for_project("proj-1")
        assert len(results) == 1
        assert results[0].scope.type is ScopeType.PROJECT

    async def test_empty_project_id_raises(
        self, repo: SqlAutomationRepository
    ) -> None:
        with pytest.raises(ValueError, match="project_id"):
            await repo.list_for_project("")

    async def test_filters_by_status(
        self, repo: SqlAutomationRepository
    ) -> None:
        p1 = _make_project("proj-1", "p1")
        p2 = _make_project("proj-1", "p2")
        await repo.add(p1)
        await repo.add(p2)
        paused = p2.with_status(
            AutomationStatus.PAUSED, now_iso="2025-01-02T00:00:00Z"
        )
        await repo.update(paused, expected_revision=1)

        results = await repo.list_for_project(
            "proj-1", status=AutomationStatus.PAUSED
        )
        assert [a.name for a in results] == ["p2"]
