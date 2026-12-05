# backend/omweb/automation/tests/integration/test_support_process_message.py

"""End-to-end tests for ``process_inbound_message``.

Covers the full inbound pipeline: resolve contact -> match case
-> append message. Verifies idempotency (same sender reuses the
contact and open case), thread-key matching precedence, and
project scoping.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.support_repo import (
    SqlSupportRepository,
)
from omweb.automation.application.support.process_message import (
    process_inbound_message,
)
from omweb.automation.domain.automation.status import CaseStatus
from omweb.automation.ports.channel import (
    Attachment,
    InboundMessage,
)
from omweb.automation.shared.db.session import DatabaseConfig


pytestmark = pytest.mark.asyncio


_NOW = "2025-01-01T10:00:00Z"
_LATER = "2025-01-01T11:00:00Z"


@pytest_asyncio.fixture
async def session(
    db_config: DatabaseConfig,
) -> AsyncIterator[AsyncSession]:
    async with db_config.session_factory() as sess:
        yield sess


async def _seed_connection(
    db_config: DatabaseConfig,
    *,
    connection_id: str = "conn-1",
    package_id: str = "pkg-1",
    project_id: str = "proj-1",
) -> str:
    async with db_config.session_factory() as sess:
        # ``package_key`` is derived from ``package_id`` so that a
        # test seeding two connections (with distinct package_ids)
        # produces two distinct connector_packages rows. Using a
        # fixed key like 'telegram' would collide on the
        # UNIQUE(package_key, version) constraint and the second
        # INSERT OR IGNORE would silently skip -- leaving the
        # connection's FK dangling.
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
            {
                "pid": package_id,
                "pkey": f"key-{package_id}",
                "now": _NOW,
            },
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


def _inbound(
    *,
    connection_id: str,
    external_message_id: str,
    sender_external_id: str = "user-1",
    sender_display_name: str | None = "Alice",
    content: str = "Hello",
    thread_key: str | None = None,
    attachments: tuple[Attachment, ...] = (),
) -> InboundMessage:
    return InboundMessage(
        external_message_id=external_message_id,
        connection_id=connection_id,
        channel_kind="telegram",
        sender_external_id=sender_external_id,
        sender_display_name=sender_display_name,
        content=content,
        received_at=_NOW,
        attachments=attachments,
        thread_key=thread_key,
    )


# ===========================================================================
# Happy path
# ===========================================================================


class TestHappyPath:
    async def test_first_message_creates_everything(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        conn_id = await _seed_connection(db_config)
        result = await process_inbound_message(
            session=session,
            project_id="proj-1",
            connection_id=conn_id,
            inbound=_inbound(
                connection_id=conn_id,
                external_message_id="ext-1",
            ),
            now_iso=_NOW,
        )
        await session.commit()

        assert result.is_new_contact is True
        assert result.is_new_case is True
        assert result.contact.display_name == "Alice"
        assert result.case.status is CaseStatus.OPEN
        assert result.case.external_thread_key == "ext-1"
        assert result.message.content_text == "Hello"

    async def test_second_message_reuses_contact_and_case(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        conn_id = await _seed_connection(db_config)
        r1 = await process_inbound_message(
            session=session,
            project_id="proj-1",
            connection_id=conn_id,
            inbound=_inbound(
                connection_id=conn_id,
                external_message_id="ext-1",
                content="first",
            ),
            now_iso=_NOW,
        )
        await session.commit()

        r2 = await process_inbound_message(
            session=session,
            project_id="proj-1",
            connection_id=conn_id,
            inbound=_inbound(
                connection_id=conn_id,
                external_message_id="ext-2",
                content="second",
            ),
            now_iso=_LATER,
        )
        await session.commit()

        assert r2.is_new_contact is False
        assert r2.is_new_case is False
        assert r2.contact.id == r1.contact.id
        assert r2.case.id == r1.case.id
        assert r2.message.content_text == "second"

    async def test_attachments_persisted(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        conn_id = await _seed_connection(db_config)
        att = Attachment(
            filename="report.pdf",
            mime_type="application/pdf",
            size_bytes=1024,
            storage_ref="att-storage-1",
        )
        result = await process_inbound_message(
            session=session,
            project_id="proj-1",
            connection_id=conn_id,
            inbound=_inbound(
                connection_id=conn_id,
                external_message_id="ext-1",
                attachments=(att,),
            ),
            now_iso=_NOW,
        )
        await session.commit()

        assert len(result.message.attachments) == 1
        stored = result.message.attachments[0]
        assert stored["filename"] == "report.pdf"
        assert stored["storage_ref"] == "att-storage-1"


# ===========================================================================
# Case matching
# ===========================================================================


class TestCaseMatching:
    async def test_thread_key_matches_across_contacts(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        """Different senders, same thread_key -> same case.

        Thread key wins over contact identity. In practice this
        is a Telegram group chat or a shared email thread.
        """
        conn_id = await _seed_connection(db_config)
        r1 = await process_inbound_message(
            session=session,
            project_id="proj-1",
            connection_id=conn_id,
            inbound=_inbound(
                connection_id=conn_id,
                external_message_id="ext-1",
                sender_external_id="user-A",
                thread_key="group-1",
            ),
            now_iso=_NOW,
        )
        await session.commit()

        r2 = await process_inbound_message(
            session=session,
            project_id="proj-1",
            connection_id=conn_id,
            inbound=_inbound(
                connection_id=conn_id,
                external_message_id="ext-2",
                sender_external_id="user-B",
                thread_key="group-1",
            ),
            now_iso=_LATER,
        )
        await session.commit()

        assert r2.is_new_contact is True  # different identity
        assert r2.case.id == r1.case.id  # same thread key
        assert r2.is_new_case is False

    async def test_resolved_case_leads_to_new_case(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        """A follow-up after resolution opens a fresh case."""
        conn_id = await _seed_connection(db_config)
        r1 = await process_inbound_message(
            session=session,
            project_id="proj-1",
            connection_id=conn_id,
            inbound=_inbound(
                connection_id=conn_id,
                external_message_id="ext-1",
            ),
            now_iso=_NOW,
        )
        await session.commit()

        # Resolve the first case.
        repo = SqlSupportRepository(session)
        resolved = r1.case.with_status(
            CaseStatus.RESOLVED, now_iso=_LATER
        )
        await repo.update_case(resolved)
        await session.commit()

        r2 = await process_inbound_message(
            session=session,
            project_id="proj-1",
            connection_id=conn_id,
            inbound=_inbound(
                connection_id=conn_id,
                external_message_id="ext-2",
            ),
            now_iso="2025-01-01T12:00:00Z",
        )
        await session.commit()

        assert r2.contact.id == r1.contact.id
        assert r2.case.id != r1.case.id
        assert r2.is_new_case is True


# ===========================================================================
# Global identity semantics
# ===========================================================================


class TestGlobalIdentity:
    async def test_identity_reused_across_projects(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        """A contact found by identity is reused across projects.

        ``find_contact_by_identity`` does NOT filter by project_id
        (see domain ``ContactIdentity`` docstring: the pair is
        globally unique). Cases ARE project-scoped, so the
        follow-up creates a case in the new project while reusing
        the contact from the original project.
        """
        conn_id = await _seed_connection(
            db_config, connection_id="conn-A",
            package_id="pkg-A", project_id="proj-A",
        )
        await _seed_connection(
            db_config, connection_id="conn-B",
            package_id="pkg-B", project_id="proj-B",
        )

        r1 = await process_inbound_message(
            session=session,
            project_id="proj-A",
            connection_id=conn_id,
            inbound=_inbound(
                connection_id=conn_id,
                external_message_id="ext-1",
                sender_external_id="user-X",
            ),
            now_iso=_NOW,
        )
        await session.commit()

        r2 = await process_inbound_message(
            session=session,
            project_id="proj-B",
            connection_id="conn-B",
            inbound=_inbound(
                connection_id="conn-B",
                external_message_id="ext-2",
                sender_external_id="user-X",
            ),
            now_iso=_LATER,
        )
        await session.commit()

        assert r2.is_new_contact is False
        assert r2.contact.id == r1.contact.id
        assert r2.is_new_case is True  # different project
        assert r2.case.project_id == "proj-B"


__all__: list[str] = []
