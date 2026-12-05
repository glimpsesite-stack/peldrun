# backend/omweb/automation/tests/integration/test_support_repo.py

"""Integration tests for ``SqlSupportRepository``.

Covers CRUD, the partial UNIQUE constraint on active identities,
and the two case-matching queries that
``application/support/match_case.py`` depends on.

Design notes:

* **Two-session pattern for UNIQUE tests.** The `session` fixture
  is one open transaction; observing a constraint violation
  requires committing the first insert and attempting the
  conflicting insert from a fresh session. Tests that do not
  cross transactions use the `session` fixture directly.

* **No HTTP layer.** The repo is exercised through its public
  methods, matching the pattern of ``test_connector_repo.py`` and
  ``test_approval_repo.py``.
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
from omweb.automation.domain.automation.status import (
    CaseStatus,
    MessageDirection,
)
from omweb.automation.domain.support.case import Case, new_case
from omweb.automation.domain.support.contact import (
    Contact,
    ContactIdentity,
    new_contact,
)
from omweb.automation.domain.support.message import (
    CaseMessage,
    new_inbound_message,
)
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import ValidationError


pytestmark = pytest.mark.asyncio


_NOW = "2025-01-01T10:00:00Z"
_LATER = "2025-01-01T11:00:00Z"


# ---------------------------------------------------------------------------
# Fixtures + seed helpers
# ---------------------------------------------------------------------------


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
    """Seed a connector_packages + connections pair via direct SQL.

    The support schema has ``cases.connection_id NOT NULL FK
    RESTRICT`` -- every case must reference a real connection.
    This helper produces the minimal FK target without needing
    the full manifest machinery from the connections API tests.
    """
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


def _make_contact(
    *,
    project_id: str | None = "proj-1",
    kind: str = "telegram",
    value: str = "user-1",
    display_name: str | None = "Test User",
    now_iso: str = _NOW,
) -> Contact:
    return new_contact(
        project_id=project_id,
        now_iso=now_iso,
        display_name=display_name,
        identities=(
            ContactIdentity(kind=kind, value=value),
        ),
    )


def _make_case(
    *,
    contact_id: str,
    connection_id: str,
    project_id: str = "proj-1",
    thread_key: str = "thread-1",
    status: CaseStatus = CaseStatus.OPEN,
    now_iso: str = _NOW,
) -> Case:
    case = new_case(
        project_id=project_id,
        contact_id=contact_id,
        connection_id=connection_id,
        external_thread_key=thread_key,
        now_iso=now_iso,
    )
    if status is not CaseStatus.OPEN:
        case = case.with_status(status, now_iso=now_iso)
    return case


# ===========================================================================
# Contacts
# ===========================================================================


class TestContacts:
    async def test_add_and_get_roundtrip(
        self, session: AsyncSession
    ) -> None:
        repo = SqlSupportRepository(session)
        contact = _make_contact()
        await repo.add_contact(contact)
        await session.commit()

        loaded = await repo.get_contact(contact.id)
        assert loaded is not None
        assert loaded.id == contact.id
        assert loaded.project_id == "proj-1"
        assert loaded.display_name == "Test User"
        assert loaded.merged_into is None
        assert loaded.consent_state is None
        assert len(loaded.identities) == 1
        identity = loaded.identities[0]
        assert identity.kind == "telegram"
        assert identity.value == "user-1"
        assert identity.verified is False
        assert identity.disabled is False

    async def test_add_contact_with_multiple_identities(
        self, session: AsyncSession
    ) -> None:
        repo = SqlSupportRepository(session)
        contact = new_contact(
            project_id="proj-1",
            now_iso=_NOW,
            display_name="Multi",
            identities=(
                ContactIdentity(kind="telegram", value="tg-1"),
                ContactIdentity(kind="email", value="a@b.com"),
            ),
        )
        await repo.add_contact(contact)
        await session.commit()

        loaded = await repo.get_contact(contact.id)
        assert loaded is not None
        assert len(loaded.identities) == 2

    async def test_find_by_identity_happy(
        self, session: AsyncSession
    ) -> None:
        repo = SqlSupportRepository(session)
        contact = _make_contact(
            kind="telegram", value="user-42"
        )
        await repo.add_contact(contact)
        await session.commit()

        found = await repo.find_contact_by_identity(
            kind="telegram", value="user-42"
        )
        assert found is not None
        assert found.id == contact.id

    async def test_find_by_identity_missing_returns_none(
        self, session: AsyncSession
    ) -> None:
        repo = SqlSupportRepository(session)
        found = await repo.find_contact_by_identity(
            kind="telegram", value="nobody"
        )
        assert found is None

    async def test_find_by_identity_ignores_disabled(
        self,
        db_config: DatabaseConfig,
    ) -> None:
        async with db_config.session_factory() as sess:
            repo = SqlSupportRepository(sess)
            contact = _make_contact(
                kind="telegram", value="user-dis"
            )
            await repo.add_contact(contact)
            await sess.commit()
            contact_id = contact.id

        # Disable the identity via direct SQL (no domain method
        # for this in Phase 11.3; Phase 15 adds the merge UI).
        async with db_config.session_factory() as sess:
            await sess.execute(
                text(
                    "UPDATE contact_identities SET disabled = 1 "
                    "WHERE contact_id = :cid"
                ),
                {"cid": contact_id},
            )
            await sess.commit()

        async with db_config.session_factory() as sess:
            repo = SqlSupportRepository(sess)
            found = await repo.find_contact_by_identity(
                kind="telegram", value="user-dis"
            )
            assert found is None

    async def test_duplicate_active_identity_rejected(
        self, db_config: DatabaseConfig
    ) -> None:
        # First contact — succeeds.
        async with db_config.session_factory() as s1:
            repo = SqlSupportRepository(s1)
            await repo.add_contact(
                _make_contact(kind="telegram", value="dup-1")
            )
            await s1.commit()

        # Second contact with the SAME (kind, value) — the
        # partial UNIQUE index fires on flush.
        async with db_config.session_factory() as s2:
            repo = SqlSupportRepository(s2)
            with pytest.raises(Exception):
                await repo.add_contact(
                    _make_contact(
                        kind="telegram", value="dup-1"
                    )
                )
            await s2.rollback()

    async def test_duplicate_disabled_identity_allowed(
        self, db_config: DatabaseConfig
    ) -> None:
        async with db_config.session_factory() as s1:
            repo = SqlSupportRepository(s1)
            c1 = _make_contact(
                kind="telegram", value="reuse-1"
            )
            await repo.add_contact(c1)
            await s1.commit()
            c1_id = c1.id

        async with db_config.session_factory() as sess:
            await sess.execute(
                text(
                    "UPDATE contact_identities SET disabled = 1 "
                    "WHERE contact_id = :cid"
                ),
                {"cid": c1_id},
            )
            await sess.commit()

        # A new contact may re-claim the (kind, value) because
        # the partial UNIQUE excludes disabled rows.
        async with db_config.session_factory() as s2:
            repo = SqlSupportRepository(s2)
            c2 = _make_contact(
                kind="telegram", value="reuse-1"
            )
            await repo.add_contact(c2)
            await s2.commit()
            assert c2.id != c1_id


# ===========================================================================
# Cases
# ===========================================================================


class TestCases:
    async def test_add_and_get_roundtrip(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        conn_id = await _seed_connection(db_config)
        repo = SqlSupportRepository(session)
        contact = _make_contact()
        await repo.add_contact(contact)
        await session.commit()

        case = _make_case(
            contact_id=contact.id,
            connection_id=conn_id,
            thread_key="thread-x",
        )
        await repo.add_case(case)
        await session.commit()

        loaded = await repo.get_case(case.id)
        assert loaded is not None
        assert loaded.project_id == "proj-1"
        assert loaded.contact_id == contact.id
        assert loaded.connection_id == conn_id
        assert loaded.external_thread_key == "thread-x"
        assert loaded.status is CaseStatus.OPEN
        assert loaded.priority == "normal"

    async def test_find_open_case_for_contact(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        conn_id = await _seed_connection(db_config)
        repo = SqlSupportRepository(session)
        contact = _make_contact()
        await repo.add_contact(contact)
        await session.commit()

        case = _make_case(
            contact_id=contact.id,
            connection_id=conn_id,
        )
        await repo.add_case(case)
        await session.commit()

        found = await repo.find_open_case_for_contact(
            contact_id=contact.id, project_id="proj-1"
        )
        assert found is not None
        assert found.id == case.id

    async def test_find_open_case_ignores_resolved(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        conn_id = await _seed_connection(db_config)
        repo = SqlSupportRepository(session)
        contact = _make_contact()
        await repo.add_contact(contact)
        await session.commit()

        case = _make_case(
            contact_id=contact.id,
            connection_id=conn_id,
            status=CaseStatus.RESOLVED,
        )
        await repo.add_case(case)
        await session.commit()

        found = await repo.find_open_case_for_contact(
            contact_id=contact.id, project_id="proj-1"
        )
        assert found is None

    async def test_find_case_by_thread_key_scoped_to_project(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        conn_id = await _seed_connection(db_config)
        repo = SqlSupportRepository(session)
        contact = _make_contact()
        await repo.add_contact(contact)
        await session.commit()

        case_a = _make_case(
            contact_id=contact.id,
            connection_id=conn_id,
            project_id="proj-A",
            thread_key="thread-shared",
        )
        case_b = _make_case(
            contact_id=contact.id,
            connection_id=conn_id,
            project_id="proj-B",
            thread_key="thread-shared",
        )
        await repo.add_case(case_a)
        await repo.add_case(case_b)
        await session.commit()

        a = await repo.find_case_by_thread_key(
            project_id="proj-A",
            external_thread_key="thread-shared",
        )
        b = await repo.find_case_by_thread_key(
            project_id="proj-B",
            external_thread_key="thread-shared",
        )
        assert a is not None and a.id == case_a.id
        assert b is not None and b.id == case_b.id

    async def test_update_case_persists(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        conn_id = await _seed_connection(db_config)
        repo = SqlSupportRepository(session)
        contact = _make_contact()
        await repo.add_contact(contact)
        await session.commit()

        case = _make_case(
            contact_id=contact.id,
            connection_id=conn_id,
        )
        await repo.add_case(case)
        await session.commit()

        waiting = case.with_status(
            CaseStatus.WAITING_CUSTOMER, now_iso=_LATER
        )
        await repo.update_case(waiting)
        await session.commit()

        reloaded = await repo.get_case(case.id)
        assert reloaded is not None
        assert reloaded.status is CaseStatus.WAITING_CUSTOMER
        assert reloaded.updated_at == _LATER


# ===========================================================================
# Case messages
# ===========================================================================


class TestMessages:
    async def test_add_and_list_ordered(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        conn_id = await _seed_connection(db_config)
        repo = SqlSupportRepository(session)
        contact = _make_contact()
        await repo.add_contact(contact)
        await session.commit()
        case = _make_case(
            contact_id=contact.id,
            connection_id=conn_id,
        )
        await repo.add_case(case)
        await session.commit()

        msg1 = new_inbound_message(
            case_id=case.id,
            channel="telegram",
            sender="user-1",
            content_text="first",
            external_message_id="ext-1",
            now_iso=_NOW,
        )
        msg2 = new_inbound_message(
            case_id=case.id,
            channel="telegram",
            sender="user-1",
            content_text="second",
            external_message_id="ext-2",
            now_iso=_LATER,
        )
        await repo.add_message(msg1)
        await repo.add_message(msg2)
        await session.commit()

        listed = await repo.list_messages_for_case(case.id)
        assert len(listed) == 2
        assert listed[0].content_text == "first"
        assert listed[1].content_text == "second"
        assert listed[0].direction is MessageDirection.INBOUND

    async def test_get_message_roundtrip(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        conn_id = await _seed_connection(db_config)
        repo = SqlSupportRepository(session)
        contact = _make_contact()
        await repo.add_contact(contact)
        await session.commit()
        case = _make_case(
            contact_id=contact.id,
            connection_id=conn_id,
        )
        await repo.add_case(case)
        await session.commit()

        msg = new_inbound_message(
            case_id=case.id,
            channel="telegram",
            sender="user-1",
            content_text="hello",
            external_message_id="ext-1",
            now_iso=_NOW,
            attachments=(
                {
                    "filename": "a.txt",
                    "mime_type": "text/plain",
                    "size_bytes": 12,
                    "storage_ref": "att-1",
                },
            ),
        )
        await repo.add_message(msg)
        await session.commit()

        loaded = await repo.get_message(msg.id)
        assert loaded is not None
        assert loaded.content_text == "hello"
        assert len(loaded.attachments) == 1
        assert loaded.attachments[0]["filename"] == "a.txt"


__all__: list[str] = []
