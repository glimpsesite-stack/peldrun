# backend/omweb/automation/tests/integration/test_outbox_repo.py

"""Integration tests for ``SqlOutboxRepository`` (state machine)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.outbox_repo import (
    SqlOutboxRepository,
)
from omweb.automation.ports.delivery import (
    OutboxDuplicateError,
    OutboxItem,
    OutboxLeaseLostError,
)
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.ids import new_id


pytestmark = pytest.mark.asyncio

_NOW = "2025-01-01T10:00:00Z"
_LATER = "2025-01-01T10:01:00Z"
_LEASE_EXPIRED = "2025-01-01T10:00:30Z"


@pytest_asyncio.fixture
async def session(
    db_config: DatabaseConfig,
) -> AsyncIterator[AsyncSession]:
    async with db_config.session_factory() as sess:
        yield sess


async def _seed_prereqs(db_config: DatabaseConfig) -> None:
    """Seed the FK dependencies: package, connection, automation, run."""
    async with db_config.session_factory() as sess:
        await sess.execute(
            text(
                "INSERT INTO connector_packages ("
                "id, package_key, version, name, manifest_json, "
                "source, source_hash, status, created_at, updated_at"
                ") VALUES ("
                "'pkg-1','telegram','1.0.0','Telegram','{}',"
                "'bundled','0123456789abcdef','active',:n,:n"
                ")"
            ),
            {"n": _NOW},
        )
        await sess.execute(
            text(
                "INSERT INTO connections ("
                "id, package_id, scope_type, project_id, name, "
                "status, health, config_json, rate_limit_json, "
                "created_at, updated_at, revision"
                ") VALUES ("
                "'conn-1','pkg-1','global',NULL,'test',"
                "'active','unknown','{}','{}',:n,:n,1"
                ")"
            ),
            {"n": _NOW},
        )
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
                "'auto-1','global','seed','enabled',1,"
                "'p','m','[]','{}','{}','{}','{}','{}','{}',:n,:n,1"
                ")"
            ),
            {"n": _NOW},
        )
        await sess.execute(
            text(
                "INSERT INTO runs ("
                "id, automation_id, project_id, workflow_version, "
                "status, trigger_kind, trigger_event_id, "
                "scheduled_for, idempotency_key, input_payload_json, "
                "output_payload_json, error_json, "
                "started_at, finished_at, created_at, updated_at"
                ") VALUES ("
                "'run-1','auto-1',NULL,1,'running','manual',NULL,"
                "NULL,'run-key-1','{}',NULL,NULL,NULL,NULL,:n,:n"
                ")"
            ),
            {"n": _NOW},
        )
        await sess.commit()


def _make_item(
    *,
    idempotency_key: str = "outbox-key-1",
    max_attempts: int = 3,
    available_at: str = _NOW,
) -> OutboxItem:
    return OutboxItem(
        id=new_id(),
        run_id="run-1",
        connection_id="conn-1",
        channel_kind="telegram",
        payload_json='{"chat_id":"1","text":"hi"}',
        idempotency_key=idempotency_key,
        status="pending",
        available_at=available_at,
        attempts=0,
        max_attempts=max_attempts,
        created_at=_NOW,
        updated_at=_NOW,
    )


class TestAddAndFind:
    async def test_add_then_find_by_id(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_prereqs(db_config)
        repo = SqlOutboxRepository(session)
        item = _make_item()
        await repo.add(item)

        found = await repo.find_by_id(item.id)
        assert found is not None
        assert found.id == item.id
        assert found.status == "pending"

    async def test_add_duplicate_raises(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_prereqs(db_config)
        repo = SqlOutboxRepository(session)
        first = _make_item(idempotency_key="dup-key")
        await repo.add(first)

        second = _make_item(idempotency_key="dup-key")
        with pytest.raises(OutboxDuplicateError):
            await repo.add(second)

    async def test_find_by_idempotency_key(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_prereqs(db_config)
        repo = SqlOutboxRepository(session)
        item = _make_item(idempotency_key="idem-abc")
        await repo.add(item)

        found = await repo.find_by_idempotency_key("idem-abc")
        assert found is not None
        assert found.id == item.id

    async def test_find_missing_returns_none(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_prereqs(db_config)
        repo = SqlOutboxRepository(session)
        assert await repo.find_by_id("nope") is None
        assert (
            await repo.find_by_idempotency_key("nope") is None
        )


class TestClaimAndComplete:
    async def test_claim_next_transitions_to_sending(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_prereqs(db_config)
        repo = SqlOutboxRepository(session)
        item = _make_item()
        await repo.add(item)

        claimed = await repo.claim_next(
            worker_id="w-1", lease_seconds=60, now_iso=_NOW
        )
        assert claimed is not None
        assert claimed.id == item.id
        assert claimed.status == "sending"
        assert claimed.lease_owner == "w-1"

    async def test_claim_empty_returns_none(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_prereqs(db_config)
        repo = SqlOutboxRepository(session)
        claimed = await repo.claim_next(
            worker_id="w-1", now_iso=_NOW
        )
        assert claimed is None

    async def test_claim_skips_future_available_at(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_prereqs(db_config)
        repo = SqlOutboxRepository(session)
        await repo.add(
            _make_item(
                idempotency_key="future",
                available_at="2030-01-01T00:00:00Z",
            )
        )
        claimed = await repo.claim_next(
            worker_id="w-1", now_iso=_NOW
        )
        assert claimed is None

    async def test_complete_marks_sent(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_prereqs(db_config)
        repo = SqlOutboxRepository(session)
        item = _make_item()
        await repo.add(item)
        await repo.claim_next(
            worker_id="w-1", now_iso=_NOW
        )

        await repo.complete(
            item_id=item.id,
            worker_id="w-1",
            external_message_id="ext-1",
            sent_at=_NOW,
        )
        found = await repo.find_by_id(item.id)
        assert found is not None
        assert found.status == "sent"
        assert found.external_message_id == "ext-1"
        assert found.sent_at == _NOW

    async def test_complete_wrong_worker_raises(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_prereqs(db_config)
        repo = SqlOutboxRepository(session)
        item = _make_item()
        await repo.add(item)
        await repo.claim_next(
            worker_id="w-1", now_iso=_NOW
        )

        with pytest.raises(OutboxLeaseLostError):
            await repo.complete(
                item_id=item.id,
                worker_id="OTHER",
                external_message_id="ext-1",
                sent_at=_NOW,
            )


class TestFail:
    async def test_fail_with_retry_at_returns_to_pending(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_prereqs(db_config)
        repo = SqlOutboxRepository(session)
        item = _make_item(max_attempts=3)
        await repo.add(item)
        await repo.claim_next(
            worker_id="w-1", now_iso=_NOW
        )

        await repo.fail(
            item_id=item.id,
            worker_id="w-1",
            error_json='{"code":"x"}',
            retry_at=_LATER,
            now_iso=_NOW,
        )
        found = await repo.find_by_id(item.id)
        assert found is not None
        assert found.status == "pending"
        assert found.attempts == 1
        assert found.available_at == _LATER

    async def test_fail_without_retry_marks_dead(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_prereqs(db_config)
        repo = SqlOutboxRepository(session)
        item = _make_item()
        await repo.add(item)
        await repo.claim_next(
            worker_id="w-1", now_iso=_NOW
        )

        await repo.fail(
            item_id=item.id,
            worker_id="w-1",
            error_json='{"code":"permanent"}',
            retry_at=None,
            now_iso=_NOW,
        )
        found = await repo.find_by_id(item.id)
        assert found is not None
        assert found.status == "dead"
        assert found.attempts == 1

    async def test_fail_exhausted_marks_dead(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_prereqs(db_config)
        repo = SqlOutboxRepository(session)
        item = _make_item(max_attempts=1)
        await repo.add(item)
        await repo.claim_next(
            worker_id="w-1", now_iso=_NOW
        )

        await repo.fail(
            item_id=item.id,
            worker_id="w-1",
            error_json='{"code":"x"}',
            retry_at=_LATER,
            now_iso=_NOW,
        )
        found = await repo.find_by_id(item.id)
        assert found is not None
        assert found.status == "dead"


class TestRecoverExpired:
    async def test_recover_requeues_expired(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_prereqs(db_config)
        repo = SqlOutboxRepository(session)
        item = _make_item()
        await repo.add(item)
        await repo.claim_next(
            worker_id="w-1", lease_seconds=10, now_iso=_NOW
        )

        recovered = await repo.recover_expired(
            now_iso=_LEASE_EXPIRED
        )
        assert recovered == 1
        found = await repo.find_by_id(item.id)
        assert found is not None
        assert found.status == "pending"
        assert found.attempts == 1

    async def test_recover_dead_letters_exhausted(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_prereqs(db_config)
        repo = SqlOutboxRepository(session)
        item = _make_item(max_attempts=1)
        await repo.add(item)
        await repo.claim_next(
            worker_id="w-1", lease_seconds=10, now_iso=_NOW
        )

        await repo.recover_expired(now_iso=_LEASE_EXPIRED)
        found = await repo.find_by_id(item.id)
        assert found is not None
        assert found.status == "dead"
        assert found.attempts == 1

    async def test_recover_none_returns_zero(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        await _seed_prereqs(db_config)
        repo = SqlOutboxRepository(session)
        assert await repo.recover_expired(now_iso=_NOW) == 0
