# backend/omweb/automation/tests/integration/test_delivery_reconcile.py

"""Integration tests for outbox reconciliation (Phase 12 close-out).

Two layers are exercised:

  * ``SqlOutboxRepository.find_uncertain`` / ``resolve_uncertain``
    -- the SQL state machine.
  * ``application/delivery/reconcile.py`` -- validation and the
    audit string it writes.
  * ``api/v1/deliveries.py`` -- the HTTP surface.

The three verdicts are covered individually because they touch
different columns: ``sent`` writes the receipt + ``sent_at``,
``retry`` rewinds ``available_at`` (and optionally ``attempts``),
``dead`` only moves the status. A regression in any one of them is
invisible to the other two.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from omweb.automation.adapters.persistence.models.delivery import (
    OutboxModel,
)
from omweb.automation.adapters.persistence.repositories.outbox_repo import (
    SqlOutboxRepository,
)
from omweb.automation.application.delivery.reconcile import (
    list_uncertain_deliveries,
    resolve_uncertain_delivery,
)
from omweb.automation.ports.delivery import (
    OutboxItem,
    OutboxLeaseLostError,
    OutboxNotFoundError,
)
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import ValidationError
from omweb.automation.shared.ids import new_id


pytestmark = pytest.mark.asyncio


_NOW = "2025-01-01T10:00:00Z"


# ---------------------------------------------------------------------------
# Seeds
# ---------------------------------------------------------------------------


async def _seed_connection(
    db_config: DatabaseConfig,
    *,
    connection_id: str = "conn-1",
    package_id: str = "pkg-1",
) -> str:
    async with db_config.session_factory() as sess:
        await sess.execute(
            text(
                "INSERT OR IGNORE INTO connector_packages ("
                "id, package_key, version, name, manifest_json, "
                "source, source_hash, status, created_at, updated_at"
                ") VALUES ("
                ":pid, :pkey, '1.0.0', 'Telegram', '{}', "
                "'bundled', 'aaaaaaaaaaaaaaaa', 'active', :now, :now"
                ")"
            ),
            {"pid": package_id, "pkey": f"key-{package_id}", "now": _NOW},
        )
        await sess.execute(
            text(
                "INSERT OR IGNORE INTO connections ("
                "id, package_id, scope_type, project_id, name, "
                "status, health, config_json, rate_limit_json, "
                "created_at, updated_at, revision"
                ") VALUES ("
                ":cid, :pid, 'project', 'proj-1', 'Test', 'active', "
                "'unknown', '{}', '{}', :now, :now, 1"
                ")"
            ),
            {"cid": connection_id, "pid": package_id, "now": _NOW},
        )
        await sess.commit()
    return connection_id


async def _seed_run(
    db_config: DatabaseConfig,
    *,
    run_id: str = "run-1",
    automation_id: str = "auto-1",
) -> str:
    """Insert the automation + run rows an outbox row must reference."""
    async with db_config.session_factory() as sess:
        await sess.execute(
            text(
                "INSERT OR REPLACE INTO automations ("
                "id, scope_type, project_id, name, status, workflow_version, "
                "model_provider_id, model_model_id, "
                "triggers_json, context_json, policies_json, "
                "budgets_json, concurrency_json, "
                "failure_policy_json, retention_policy_json, "
                "created_at, updated_at, revision"
                ") VALUES ("
                ":aid, 'project', 'proj-1', 'seed', 'enabled', 1, "
                "'p', 'm', '[]', '{}', '{}', '{}', '{}', '{}', '{}', "
                ":now, :now, 1"
                ")"
            ),
            {"aid": automation_id, "now": _NOW},
        )
        await sess.execute(
            text(
                "INSERT OR REPLACE INTO runs ("
                "id, automation_id, project_id, workflow_version, "
                "status, trigger_kind, idempotency_key, "
                "input_payload_json, output_payload_json, error_json, "
                "created_at, updated_at"
                ") VALUES ("
                ":rid, :aid, 'proj-1', 1, 'running', 'manual', :idem, "
                "'{}', NULL, NULL, :now, :now"
                ")"
            ),
            {
                "rid": run_id,
                "aid": automation_id,
                "idem": f"idem-{run_id}",
                "now": _NOW,
            },
        )
        await sess.commit()
    return run_id


def _uncertain_item(
    *,
    run_id: str = "run-1",
    connection_id: str = "conn-1",
    key: str | None = None,
) -> OutboxItem:
    return OutboxItem(
        id=new_id(),
        run_id=run_id,
        connection_id=connection_id,
        channel_kind="telegram",
        payload_json=json.dumps({"chat_id": "42", "text": "hi"}),
        idempotency_key=key or new_id(),
        status="uncertain",
        available_at=_NOW,
        attempts=1,
        max_attempts=3,
        created_at=_NOW,
        updated_at=_NOW,
        last_error_json=json.dumps({"code": "timeout"}),
    )


async def _insert(db_config: DatabaseConfig, item: OutboxItem) -> OutboxItem:
    """Persist ``item`` verbatim, including its status.

    ``SqlOutboxRepository.add`` is the *enqueue* entry point: it
    always writes ``status="pending"`` with zero attempts, because a
    brand-new outbox row is born pending. The reconciliation tests
    need rows that are already ``uncertain`` (a state only the worker
    can produce), so the seed writes the ORM row directly instead of
    going through the enqueue contract.
    """
    async with db_config.session_factory() as sess:
        sess.add(
            OutboxModel(
                id=item.id,
                run_id=item.run_id,
                case_id=item.case_id,
                connection_id=item.connection_id,
                channel_kind=item.channel_kind,
                payload_json=item.payload_json,
                idempotency_key=item.idempotency_key,
                status=item.status,
                available_at=item.available_at,
                attempts=item.attempts,
                max_attempts=item.max_attempts,
                created_at=item.created_at,
                updated_at=item.updated_at,
                lease_owner=item.lease_owner,
                lease_expires_at=item.lease_expires_at,
                last_error_json=item.last_error_json,
                external_message_id=item.external_message_id,
                sent_at=item.sent_at,
            )
        )
        await sess.commit()
    return item


# ===========================================================================
# Repository
# ===========================================================================


class TestFindUncertain:
    async def test_returns_only_uncertain(
        self, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        await _seed_run(db_config)
        uncertain = await _insert(
            db_config, _uncertain_item(key="k1")
        )
        await _insert(
            db_config,
            replace(_uncertain_item(key="k2"), status="pending"),
        )

        async with db_config.session_factory() as sess:
            items = await SqlOutboxRepository(sess).find_uncertain(
                limit=10
            )

        assert [i.id for i in items] == [uncertain.id]

    async def test_rejects_bad_limit(
        self, db_config: DatabaseConfig
    ) -> None:
        async with db_config.session_factory() as sess:
            with pytest.raises(ValidationError):
                await SqlOutboxRepository(sess).find_uncertain(limit=0)


class TestResolveUncertain:
    async def test_sent_records_receipt(
        self, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        await _seed_run(db_config)
        item = await _insert(db_config, _uncertain_item())

        async with db_config.session_factory() as sess:
            resolved = await SqlOutboxRepository(
                sess
            ).resolve_uncertain(
                item_id=item.id,
                resolution="sent",
                now_iso="2025-01-01T12:00:00Z",
                receipt_id="telegram-999",
                reason="confirmed in channel",
            )
            await sess.commit()

        assert resolved.status == "sent"
        assert resolved.external_message_id == "telegram-999"
        assert resolved.sent_at == "2025-01-01T12:00:00Z"
        audit = json.loads(resolved.last_error_json or "{}")
        assert audit["reconcile_resolution"] == "sent"
        assert audit["previous_error"] == {"code": "timeout"}

    async def test_sent_requires_receipt(
        self, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        await _seed_run(db_config)
        item = await _insert(db_config, _uncertain_item())

        async with db_config.session_factory() as sess:
            with pytest.raises(ValidationError):
                await SqlOutboxRepository(sess).resolve_uncertain(
                    item_id=item.id,
                    resolution="sent",
                    now_iso=_NOW,
                )

    async def test_retry_rewinds_attempts(
        self, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        await _seed_run(db_config)
        item = await _insert(db_config, _uncertain_item())

        async with db_config.session_factory() as sess:
            resolved = await SqlOutboxRepository(
                sess
            ).resolve_uncertain(
                item_id=item.id,
                resolution="retry",
                now_iso="2025-01-01T12:00:00Z",
                available_at="2025-01-01T12:00:00Z",
            )
            await sess.commit()

        assert resolved.status == "pending"
        assert resolved.attempts == 0
        assert resolved.available_at == "2025-01-01T12:00:00Z"

    async def test_dead_requires_reason(
        self, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        await _seed_run(db_config)
        item = await _insert(db_config, _uncertain_item())

        async with db_config.session_factory() as sess:
            with pytest.raises(ValidationError):
                await SqlOutboxRepository(sess).resolve_uncertain(
                    item_id=item.id,
                    resolution="dead",
                    now_iso=_NOW,
                )

    async def test_dead_keeps_status(
        self, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        await _seed_run(db_config)
        item = await _insert(db_config, _uncertain_item())

        async with db_config.session_factory() as sess:
            resolved = await SqlOutboxRepository(
                sess
            ).resolve_uncertain(
                item_id=item.id,
                resolution="dead",
                now_iso=_NOW,
                reason="blocked the bot",
            )
            await sess.commit()

        assert resolved.status == "dead"
        audit = json.loads(resolved.last_error_json or "{}")
        assert audit["reconcile_reason"] == "blocked the bot"

    async def test_unknown_resolution_rejected(
        self, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        await _seed_run(db_config)
        item = await _insert(db_config, _uncertain_item())

        async with db_config.session_factory() as sess:
            with pytest.raises(ValidationError):
                await SqlOutboxRepository(sess).resolve_uncertain(
                    item_id=item.id,
                    resolution="maybe",
                    now_iso=_NOW,
                )

    async def test_missing_item_raises_not_found(
        self, db_config: DatabaseConfig
    ) -> None:
        async with db_config.session_factory() as sess:
            with pytest.raises(OutboxNotFoundError):
                await SqlOutboxRepository(sess).resolve_uncertain(
                    item_id="nope",
                    resolution="dead",
                    now_iso=_NOW,
                    reason="gone",
                )

    async def test_pending_item_is_not_reconcilable(
        self, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        await _seed_run(db_config)
        item = replace(_uncertain_item(), status="pending")
        await _insert(db_config, item)

        async with db_config.session_factory() as sess:
            with pytest.raises(OutboxLeaseLostError):
                await SqlOutboxRepository(sess).resolve_uncertain(
                    item_id=item.id,
                    resolution="dead",
                    now_iso=_NOW,
                    reason="n/a",
                )


# ===========================================================================
# Use case
# ===========================================================================


class TestReconcileUseCase:
    async def test_actor_is_folded_into_reason(
        self, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        await _seed_run(db_config)
        item = await _insert(db_config, _uncertain_item())

        async with db_config.session_factory() as sess:
            result = await resolve_uncertain_delivery(
                item_id=item.id,
                resolution="dead",
                actor="operator:alice",
                reason="address bounced",
                now_iso=_NOW,
                delivery_port=SqlOutboxRepository(sess),
            )
            await sess.commit()

        audit = json.loads(result.item.last_error_json or "{}")
        assert "operator:alice" in audit["reconcile_reason"]
        assert "address bounced" in audit["reconcile_reason"]
        assert result.requeued is False

    async def test_empty_actor_rejected(
        self, db_config: DatabaseConfig
    ) -> None:
        async with db_config.session_factory() as sess:
            with pytest.raises(ValidationError):
                await resolve_uncertain_delivery(
                    item_id="whatever",
                    resolution="dead",
                    actor="  ",
                    now_iso=_NOW,
                    delivery_port=SqlOutboxRepository(sess),
                )

    async def test_retry_reports_requeued(
        self, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        await _seed_run(db_config)
        item = await _insert(db_config, _uncertain_item())

        async with db_config.session_factory() as sess:
            result = await resolve_uncertain_delivery(
                item_id=item.id,
                resolution="retry",
                actor="operator:bob",
                now_iso=_NOW,
                delivery_port=SqlOutboxRepository(sess),
                available_at=_NOW,
            )
            await sess.commit()

        assert result.requeued is True
        assert result.item.status == "pending"

    async def test_list_rejects_out_of_range_limit(
        self, db_config: DatabaseConfig
    ) -> None:
        async with db_config.session_factory() as sess:
            with pytest.raises(ValidationError):
                await list_uncertain_deliveries(
                    delivery_port=SqlOutboxRepository(sess),
                    limit=500,
                )


# ===========================================================================
# HTTP
# ===========================================================================


class TestDeliveriesApi:
    async def test_list_and_reconcile(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        await _seed_run(db_config)
        item = await _insert(db_config, _uncertain_item())

        listed = await client.get("/api/automation/v1/deliveries")
        assert listed.status_code == 200
        body = listed.json()
        assert body["count"] == 1
        assert body["items"][0]["item_id"] == item.id
        assert body["items"][0]["last_error"] == {"code": "timeout"}

        decided = await client.post(
            f"/api/automation/v1/deliveries/{item.id}/reconcile",
            json={
                "resolution": "sent",
                "actor": "operator:alice",
                "receipt_id": "tg-1",
            },
        )
        assert decided.status_code == 200
        assert decided.json()["item"]["status"] == "sent"
        assert decided.json()["requeued"] is False

        empty = await client.get("/api/automation/v1/deliveries")
        assert empty.json()["count"] == 0

    async def test_missing_item_returns_404(
        self, client: AsyncClient
    ) -> None:
        response = await client.post(
            "/api/automation/v1/deliveries/nope/reconcile",
            json={
                "resolution": "dead",
                "actor": "operator:alice",
                "reason": "gone",
            },
        )
        assert response.status_code == 404

    async def test_missing_reason_returns_400(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        await _seed_run(db_config)
        item = await _insert(db_config, _uncertain_item())

        response = await client.post(
            f"/api/automation/v1/deliveries/{item.id}/reconcile",
            json={"resolution": "dead", "actor": "operator:alice"},
        )

        assert response.status_code == 400
        assert response.json()["detail"]["error"] == "validation_error"
