# backend/omweb/automation/tests/integration/test_support_api.py

"""Integration tests for the Phase 13 support API and reply pipeline.

Covers:

  * ``application/support/draft.py``      -- draft creation + case
                                             status transition.
  * ``application/support/reply.py``      -- draft promotion, inline
                                             reply, outbox enqueue.
  * ``api/v1/cases.py``                   -- list / detail / timeline
                                             / draft / reply / status.
  * ``api/v1/contacts.py``                -- list / detail.

The reply path is the important one: it is the only place where an
operator message can reach a customer, and it must never call a
channel directly. Every test therefore asserts on the OUTBOX row
rather than on a channel double.
"""

from __future__ import annotations

import json

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text

from omweb.automation.adapters.persistence.models.delivery import (
    OutboxModel,
)
from omweb.automation.adapters.persistence.repositories.support_repo import (
    SqlSupportRepository,
)
from omweb.automation.application.support.draft import (
    create_draft_reply,
)
from omweb.automation.application.support.reply import (
    send_case_reply,
)
from omweb.automation.domain.automation.status import (
    CaseStatus,
    MessageDirection,
)
from omweb.automation.domain.support.case import new_case
from omweb.automation.domain.support.contact import (
    ContactIdentity,
    new_contact,
)
from omweb.automation.domain.support.message import (
    new_inbound_message,
)
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import (
    NotFoundError,
    ValidationError,
)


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
    project_id: str = "proj-1",
) -> str:
    async with db_config.session_factory() as sess:
        await sess.execute(
            text(
                "INSERT OR IGNORE INTO connector_packages ("
                "id, package_key, version, name, manifest_json, "
                "source, source_hash, status, created_at, updated_at"
                ") VALUES ("
                ":pid, 'telegram', '1.0.0', 'Telegram', '{}', "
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
                ":cid, :pid, 'project', :proj, 'Test', 'active', "
                "'unknown', '{}', '{}', :now, :now, 1"
                ")"
            ),
            {
                "cid": connection_id,
                "pid": package_id,
                "proj": project_id,
                "now": _NOW,
            },
        )
        await sess.commit()
    return connection_id


async def _seed_case(
    db_config: DatabaseConfig,
    *,
    channel: str = "telegram",
    identity_value: str = "user-1",
    inbound_text: str = "Where is my order?",
) -> tuple[str, str]:
    """Seed a contact, a case and one inbound message.

    Returns ``(contact_id, case_id)``. The inbound message matters:
    the reply path derives the channel from the newest message, so a
    case with no messages has no channel.
    """
    async with db_config.session_factory() as sess:
        repo = SqlSupportRepository(sess)

        contact = new_contact(
            project_id="proj-1",
            now_iso=_NOW,
            display_name="Alice",
            identities=(
                ContactIdentity(kind=channel, value=identity_value),
            ),
        )
        await repo.add_contact(contact)

        case = new_case(
            project_id="proj-1",
            contact_id=contact.id,
            connection_id="conn-1",
            external_thread_key="thread-1",
            now_iso=_NOW,
            subject="Order status",
        )
        await repo.add_case(case)

        await repo.add_message(
            new_inbound_message(
                case_id=case.id,
                channel=channel,
                sender=identity_value,
                content_text=inbound_text,
                external_message_id="ext-1",
                now_iso=_NOW,
            )
        )
        await sess.commit()

    return contact.id, case.id


async def _seed_run(
    db_config: DatabaseConfig,
    *,
    run_id: str = "run-1",
    automation_id: str = "auto-1",
) -> str:
    """Seed the automation + run row a draft can reference.

    ``case_messages.related_run_id`` is a real FK to ``runs.id``
    (ON DELETE SET NULL), so a draft that records which run produced
    it cannot point at a run that does not exist. The tests seed the
    pair explicitly rather than dropping the link, because the link
    is what lets the case timeline explain an AI-authored reply.
    """
    async with db_config.session_factory() as sess:
        await sess.execute(
            text(
                "INSERT OR REPLACE INTO automations ("
                "id, scope_type, project_id, name, status, "
                "workflow_version, model_provider_id, model_model_id, "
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
                ":rid, :aid, 'proj-1', 1, 'succeeded', 'event', :idem, "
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


# ===========================================================================
# Use cases
# ===========================================================================


class TestCreateDraft:
    async def test_draft_is_recorded_and_case_waits_for_approval(
        self, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        await _seed_run(db_config)
        _, case_id = await _seed_case(db_config)

        async with db_config.session_factory() as sess:
            result = await create_draft_reply(
                session=sess,
                case_id=case_id,
                content_text="Your order ships today.",
                sender="automation:auto-1",
                channel="telegram",
                now_iso=_NOW,
                related_run_id="run-1",
                context_references=({"source_id": "doc-1"},),
            )
            await sess.commit()

            repo = SqlSupportRepository(sess)
            messages = await repo.list_messages_for_case(case_id)

        assert result.message.direction is MessageDirection.DRAFT
        assert result.case_waiting_approval is True
        assert result.case.status is CaseStatus.WAITING_APPROVAL
        assert len(messages) == 2
        draft = messages[-1]
        assert draft.related_run_id == "run-1"
        assert draft.context_references == ({"source_id": "doc-1"},)

    async def test_empty_content_rejected(
        self, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        _, case_id = await _seed_case(db_config)

        async with db_config.session_factory() as sess:
            with pytest.raises(ValidationError):
                await create_draft_reply(
                    session=sess,
                    case_id=case_id,
                    content_text="   ",
                    sender="automation:auto-1",
                    channel="telegram",
                    now_iso=_NOW,
                )

    async def test_missing_case_raises_not_found(
        self, db_config: DatabaseConfig
    ) -> None:
        async with db_config.session_factory() as sess:
            with pytest.raises(NotFoundError):
                await create_draft_reply(
                    session=sess,
                    case_id="nope",
                    content_text="hi",
                    sender="operator:alice",
                    channel="telegram",
                    now_iso=_NOW,
                )


class TestSendReply:
    async def test_promotes_draft_and_enqueues_delivery(
        self, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        _, case_id = await _seed_case(db_config)

        async with db_config.session_factory() as sess:
            draft = await create_draft_reply(
                session=sess,
                case_id=case_id,
                content_text="It ships today.",
                sender="automation:auto-1",
                channel="telegram",
                now_iso=_NOW,
            )
            await sess.commit()

            result = await send_case_reply(
                session=sess,
                case_id=case_id,
                sender="operator:alice",
                now_iso=_NOW,
                reply_key="req-1",
                draft_message_id=draft.message.id,
            )
            await sess.commit()

            outbox = (
                await sess.execute(select(OutboxModel))
            ).scalar_one()

        assert result.message_was_draft is True
        assert result.message.direction is MessageDirection.OUTBOUND
        assert result.message.delivery_status == "queued"
        assert result.case.status is CaseStatus.WAITING_CUSTOMER
        # The delivery is case-scoped: no run_id, case_id set.
        assert outbox.case_id == case_id
        assert outbox.run_id is None
        assert outbox.status == "pending"
        payload = json.loads(outbox.payload_json)
        assert payload == {"chat_id": "user-1", "text": "It ships today."}

    async def test_inline_reply_creates_outbound_message(
        self, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        _, case_id = await _seed_case(db_config)

        async with db_config.session_factory() as sess:
            result = await send_case_reply(
                session=sess,
                case_id=case_id,
                sender="operator:alice",
                now_iso=_NOW,
                reply_key="req-2",
                content_text="Checking with the warehouse.",
            )
            await sess.commit()

        assert result.message_was_draft is False
        assert result.message.direction is MessageDirection.OUTBOUND
        assert result.outbox_item.case_id == case_id

    async def test_reply_key_makes_delivery_idempotent(
        self, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        _, case_id = await _seed_case(db_config)

        async with db_config.session_factory() as sess:
            first = await send_case_reply(
                session=sess,
                case_id=case_id,
                sender="operator:alice",
                now_iso=_NOW,
                reply_key="same",
                content_text="One message only.",
            )
            await sess.commit()

            second = await send_case_reply(
                session=sess,
                case_id=case_id,
                sender="operator:alice",
                now_iso=_NOW,
                reply_key="same",
                content_text="One message only.",
            )
            await sess.commit()

            rows = (
                await sess.execute(select(OutboxModel))
            ).scalars().all()

        assert first.outbox_item.id == second.outbox_item.id
        assert len(rows) == 1

    async def test_draft_from_other_case_rejected(
        self, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        _, case_a = await _seed_case(db_config)
        _, case_b = await _seed_case(
            db_config, identity_value="user-2", inbound_text="Other"
        )

        async with db_config.session_factory() as sess:
            draft = await create_draft_reply(
                session=sess,
                case_id=case_a,
                content_text="Answer",
                sender="automation:auto-1",
                channel="telegram",
                now_iso=_NOW,
            )
            await sess.commit()

            with pytest.raises(ValidationError):
                await send_case_reply(
                    session=sess,
                    case_id=case_b,
                    sender="operator:alice",
                    now_iso=_NOW,
                    reply_key="r",
                    draft_message_id=draft.message.id,
                )

    async def test_both_inputs_rejected(
        self, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        _, case_id = await _seed_case(db_config)

        async with db_config.session_factory() as sess:
            with pytest.raises(ValidationError):
                await send_case_reply(
                    session=sess,
                    case_id=case_id,
                    sender="operator:alice",
                    now_iso=_NOW,
                    reply_key="r",
                    draft_message_id="draft-1",
                    content_text="both",
                )

    async def test_contact_without_channel_identity_rejected(
        self, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        # Contact is reachable on email, but the case's only message
        # arrived on email -- so we make the mismatch explicit by
        # giving the contact an email identity only, then asking for
        # a reply on a case whose channel is telegram.
        async with db_config.session_factory() as sess:
            repo = SqlSupportRepository(sess)
            contact = new_contact(
                project_id="proj-1",
                now_iso=_NOW,
                display_name="Bob",
                identities=(
                    ContactIdentity(kind="email", value="b@example.com"),
                ),
            )
            await repo.add_contact(contact)
            case = new_case(
                project_id="proj-1",
                contact_id=contact.id,
                connection_id="conn-1",
                external_thread_key="thread-b",
                now_iso=_NOW,
            )
            await repo.add_case(case)
            await repo.add_message(
                new_inbound_message(
                    case_id=case.id,
                    channel="telegram",
                    sender="user-9",
                    content_text="hi",
                    external_message_id="ext-9",
                    now_iso=_NOW,
                )
            )
            await sess.commit()
            case_id = case.id

        async with db_config.session_factory() as sess:
            with pytest.raises(ValidationError):
                await send_case_reply(
                    session=sess,
                    case_id=case_id,
                    sender="operator:alice",
                    now_iso=_NOW,
                    reply_key="r",
                    content_text="reply",
                )


# ===========================================================================
# HTTP
# ===========================================================================


class TestCasesApi:
    async def test_list_and_detail(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        _, case_id = await _seed_case(db_config)

        listed = await client.get(
            "/api/automation/v1/cases",
            params={"project_id": "proj-1"},
        )
        assert listed.status_code == 200
        body = listed.json()
        assert body["count"] == 1
        assert body["items"][0]["case_id"] == case_id
        # The UI renders legal buttons from this list.
        assert "waiting_customer" in body["items"][0][
            "allowed_transitions"
        ]

        detail = await client.get(
            f"/api/automation/v1/cases/{case_id}"
        )
        assert detail.status_code == 200
        assert len(detail.json()["messages"]) == 1
        assert (
            detail.json()["messages"][0]["direction"] == "inbound"
        )

    async def test_missing_case_returns_404(
        self, client: AsyncClient
    ) -> None:
        response = await client.get(
            "/api/automation/v1/cases/nope"
        )
        assert response.status_code == 404

    async def test_timeline_projects_messages(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        _, case_id = await _seed_case(db_config)

        response = await client.get(
            f"/api/automation/v1/cases/{case_id}/timeline"
        )

        assert response.status_code == 200
        body = response.json()
        assert body["count"] == 1
        entry = body["entries"][0]
        assert entry["kind"] == "inbound"
        assert entry["text"] == "Where is my order?"

    async def test_draft_then_reply_flow(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        _, case_id = await _seed_case(db_config)

        drafted = await client.post(
            f"/api/automation/v1/cases/{case_id}/drafts",
            json={
                "content_text": "Here is your status.",
                "sender": "automation:auto-1",
            },
        )
        assert drafted.status_code == 200
        draft_id = drafted.json()["message"]["message_id"]
        assert drafted.json()["message"]["direction"] == "draft"

        replied = await client.post(
            f"/api/automation/v1/cases/{case_id}/reply",
            json={
                "sender": "operator:alice",
                "draft_message_id": draft_id,
            },
            headers={"Idempotency-Key": "click-1"},
        )
        assert replied.status_code == 200
        body = replied.json()
        assert body["promoted_draft"] is True
        assert body["message"]["direction"] == "outbound"
        assert body["case"]["status"] == "waiting_customer"

        # Replaying the same click must not queue a second delivery.
        again = await client.post(
            f"/api/automation/v1/cases/{case_id}/reply",
            json={
                "sender": "operator:alice",
                "draft_message_id": draft_id,
            },
            headers={"Idempotency-Key": "click-1"},
        )
        assert again.status_code == 400  # draft no longer a DRAFT

    async def test_reply_without_case_returns_404(
        self, client: AsyncClient
    ) -> None:
        response = await client.post(
            "/api/automation/v1/cases/nope/reply",
            json={"sender": "operator:alice", "content_text": "hi"},
        )
        assert response.status_code == 404

    async def test_status_transition_is_validated(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        _, case_id = await _seed_case(db_config)

        ok = await client.post(
            f"/api/automation/v1/cases/{case_id}/status",
            json={
                "target_status": "resolved",
                "actor": "operator:alice",
                "reason": "answered on the phone",
            },
        )
        assert ok.status_code == 200
        assert ok.json()["status"] == "resolved"

        # resolved -> open is not a legal transition.
        bad = await client.post(
            f"/api/automation/v1/cases/{case_id}/status",
            json={"target_status": "open", "actor": "operator:alice"},
        )
        assert bad.status_code == 400
        assert bad.json()["detail"]["error"] == "invalid_transition"

    async def test_escalate_moves_to_waiting_human(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        _, case_id = await _seed_case(db_config)

        response = await client.post(
            f"/api/automation/v1/cases/{case_id}/escalate",
            json={
                "reason": "legal threat",
                "actor": "automation:auto-1",
            },
        )

        assert response.status_code == 200
        assert response.json()["status"] == "waiting_human"
        assert response.json()["allowed_transitions"]


class TestContactsApi:
    async def test_list_and_detail(
        self, client: AsyncClient, db_config: DatabaseConfig
    ) -> None:
        await _seed_connection(db_config)
        contact_id, _ = await _seed_case(db_config)

        listed = await client.get("/api/automation/v1/contacts")
        assert listed.status_code == 200
        body = listed.json()
        assert body["count"] == 1
        assert body["items"][0]["contact_id"] == contact_id
        assert body["items"][0]["identities"][0]["kind"] == "telegram"

        detail = await client.get(
            f"/api/automation/v1/contacts/{contact_id}"
        )
        assert detail.status_code == 200
        assert detail.json()["display_name"] == "Alice"

    async def test_missing_contact_returns_404(
        self, client: AsyncClient
    ) -> None:
        response = await client.get(
            "/api/automation/v1/contacts/nope"
        )
        assert response.status_code == 404
