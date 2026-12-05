# backend/omweb/automation/tests/integration/test_subscription_sync.py

"""Integration tests for event-subscription reconciliation.

Covers:

  * Creating an automation with one event trigger creates one
    subscription row.
  * Updating to add a second trigger adds a second subscription.
  * Updating to remove a trigger deletes the matching subscription.
  * Idempotent re-save leaves the row count unchanged.
  * Two triggers with the same ``(event_type, connection_id)``
    collapse to one subscription.
  * Malformed triggers are skipped without failing the sync.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select, text

from omweb.automation.adapters.persistence.models.event import (
    EventSubscriptionModel,
)
from omweb.automation.application.automations.create import (
    create_automation,
)
from omweb.automation.application.automations.update import (
    update_automation,
)
from omweb.automation.connectors.subscriptions import (
    SubscriptionManager,
)
from omweb.automation.shared.db.session import DatabaseConfig


pytestmark = pytest.mark.asyncio


_NOW = "2025-06-15T12:00:00Z"


async def _count_subs(
    db_config: DatabaseConfig, automation_id: str
) -> list[EventSubscriptionModel]:
    async with db_config.session_factory() as sess:
        stmt = select(EventSubscriptionModel).where(
            EventSubscriptionModel.automation_id == automation_id
        )
        return list(
            (await sess.execute(stmt)).scalars().all()
        )


async def _seed_connection(
    db_config: DatabaseConfig,
    *,
    connection_id: str = "conn-42",
    package_id: str = "pkg-email-1",
) -> str:
    """Seed a real ``connections`` row so FK-constrained inserts
    (like ``event_subscriptions.connection_id``) succeed."""
    async with db_config.session_factory() as sess:
        await sess.execute(
            text(
                "INSERT OR IGNORE INTO connector_packages ("
                "id, package_key, version, name, manifest_json, "
                "source, source_hash, status, created_at, updated_at"
                ") VALUES ("
                ":pid, 'email-imap', '1.0.0', 'Email', '{}', "
                "'bundled', 'aaaaaaaaaaaaaaaa', 'active', :now, :now"
                ")"
            ),
            {"pid": package_id, "now": _NOW},
        )
        await sess.execute(
            text(
                "INSERT OR IGNORE INTO connections ("
                "id, package_id, scope_type, project_id, name, "
                "status, health, config_json, rate_limit_json, "
                "created_at, updated_at, revision"
                ") VALUES ("
                ":cid, :pid, 'global', NULL, 'Email', 'active', "
                "'unknown', '{}', '{}', :now, :now, 1"
                ")"
            ),
            {
                "cid": connection_id,
                "pid": package_id,
                "now": _NOW,
            },
        )
        await sess.commit()
    return connection_id


async def _create(
    db_config: DatabaseConfig,
    *,
    triggers: list[dict],
) -> str:
    async with db_config.session_factory() as sess:
        auto = await create_automation(
            session=sess,
            name="Auto",
            scope_type="global",
            project_id=None,
            workflow_version=1,
            provider_id="p",
            model_id="m",
            connection_id=None,
            triggers=tuple(triggers),
            description=None,
            context_config=None,
            policies=None,
            budgets=None,
            concurrency=None,
            failure_policy=None,
            retention_policy=None,
            now_iso=_NOW,
        )
        return auto.id


class TestSubscriptionSync:
    async def test_create_with_one_event_trigger(
        self, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _create(
            db_config,
            triggers=[
                {
                    "type": "event",
                    "event_type": "telegram.message.received",
                }
            ],
        )
        rows = await _count_subs(db_config, automation_id)
        assert len(rows) == 1
        assert rows[0].event_type == "telegram.message.received"
        assert rows[0].connection_id is None
        assert rows[0].enabled == 1

    async def test_create_with_connection_scoped_trigger(
        self, db_config: DatabaseConfig
    ) -> None:
        # ``event_subscriptions.connection_id`` has a FK to
        # ``connections.id`` -- seed a real connection before
        # the sync runs.
        await _seed_connection(db_config, connection_id="conn-42")
        automation_id = await _create(
            db_config,
            triggers=[
                {
                    "type": "event",
                    "event_type": "email.message.received",
                    "connection_id": "conn-42",
                }
            ],
        )
        rows = await _count_subs(db_config, automation_id)
        assert len(rows) == 1
        assert rows[0].connection_id == "conn-42"

    async def test_create_with_missing_connection_skips_silently(
        self, db_config: DatabaseConfig
    ) -> None:
        """Trigger pointing at a non-existent connection:
        automation is created, subscription is skipped, no crash.
        """
        automation_id = await _create(
            db_config,
            triggers=[
                {
                    "type": "event",
                    "event_type": "email.message.received",
                    "connection_id": "conn-not-seeded",
                }
            ],
        )
        # Automation exists.
        async with db_config.session_factory() as sess:
            count = (
                await sess.execute(
                    text(
                        "SELECT COUNT(*) FROM automations "
                        "WHERE id = :id"
                    ),
                    {"id": automation_id},
                )
            ).scalar_one()
        assert count == 1
        # Subscription skipped -- not created, not an error.
        rows = await _count_subs(db_config, automation_id)
        assert rows == []

    async def test_create_with_no_event_triggers(
        self, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _create(
            db_config,
            triggers=[
                {"type": "manual"},
                {
                    "type": "schedule",
                    "kind": "cron",
                    "expression": "0 9 * * *",
                    "timezone": "UTC",
                },
            ],
        )
        rows = await _count_subs(db_config, automation_id)
        assert rows == []

    async def test_create_dedupes_identical_triggers(
        self, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _create(
            db_config,
            triggers=[
                {
                    "type": "event",
                    "event_type": "telegram.message.received",
                },
                {
                    "type": "event",
                    "event_type": "telegram.message.received",
                },
            ],
        )
        rows = await _count_subs(db_config, automation_id)
        assert len(rows) == 1

    async def test_update_adds_new_trigger(
        self, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _create(
            db_config,
            triggers=[
                {
                    "type": "event",
                    "event_type": "telegram.message.received",
                }
            ],
        )
        async with db_config.session_factory() as sess:
            await update_automation(
                session=sess,
                automation_id=automation_id,
                expected_revision=1,
                triggers=(
                    {
                        "type": "event",
                        "event_type": "telegram.message.received",
                    },
                    {
                        "type": "event",
                        "event_type": "email.message.received",
                    },
                ),
                now_iso=_NOW,
            )
        rows = await _count_subs(db_config, automation_id)
        events = {r.event_type for r in rows}
        assert events == {
            "telegram.message.received",
            "email.message.received",
        }

    async def test_update_removes_stale_trigger(
        self, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _create(
            db_config,
            triggers=[
                {
                    "type": "event",
                    "event_type": "telegram.message.received",
                },
                {
                    "type": "event",
                    "event_type": "email.message.received",
                },
            ],
        )
        async with db_config.session_factory() as sess:
            await update_automation(
                session=sess,
                automation_id=automation_id,
                expected_revision=1,
                triggers=(
                    {
                        "type": "event",
                        "event_type": "telegram.message.received",
                    },
                ),
                now_iso=_NOW,
            )
        rows = await _count_subs(db_config, automation_id)
        assert len(rows) == 1
        assert rows[0].event_type == "telegram.message.received"

    async def test_idempotent_resave(
        self, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _create(
            db_config,
            triggers=[
                {
                    "type": "event",
                    "event_type": "telegram.message.received",
                }
            ],
        )
        async with db_config.session_factory() as sess:
            await update_automation(
                session=sess,
                automation_id=automation_id,
                expected_revision=1,
                description="just a description change",
                now_iso=_NOW,
            )
        rows = await _count_subs(db_config, automation_id)
        assert len(rows) == 1

    async def test_manual_sync_is_idempotent(
        self, db_config: DatabaseConfig
    ) -> None:
        automation_id = await _create(
            db_config,
            triggers=[
                {
                    "type": "event",
                    "event_type": "telegram.message.received",
                }
            ],
        )
        from omweb.automation.adapters.persistence.repositories.automation_repo import (
            SqlAutomationRepository,
        )
        async with db_config.session_factory() as sess:
            auto = await SqlAutomationRepository(sess).get(
                automation_id
            )
            manager = SubscriptionManager(sess)
            r1 = await manager.sync_for_automation(
                auto, now_iso=_NOW
            )
            r2 = await manager.sync_for_automation(
                auto, now_iso=_NOW
            )
        assert r1.created == 0 and r1.removed == 0
        assert r2.created == 0 and r2.removed == 0


__all__: list[str] = []
