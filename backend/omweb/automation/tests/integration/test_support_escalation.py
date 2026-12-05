# backend/omweb/automation/tests/integration/test_support_escalation.py

"""Tests for ``escalate_case``.

Covers the three non-guard paths (happy path, explicit assignee,
transition from a non-OPEN state) and the guard rails (missing
case, terminal case, empty reason).

The state transition itself (WAITING_HUMAN is reachable from any
non-terminal status) is enforced by ``lifecycle.py`` and tested
in the domain unit tests -- this file tests only the use case
wiring.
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
from omweb.automation.application.support.escalation import (
    escalate_case,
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
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import (
    NotFoundError,
    ValidationError,
)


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
                ":cid, :pid, 'project', 'proj-1', 'Test', "
                "'active', 'unknown', '{}', '{}', :now, :now, 1"
                ")"
            ),
            {"cid": connection_id, "pid": package_id, "now": _NOW},
        )
        await sess.commit()
    return connection_id


async def _seed_case(
    db_config: DatabaseConfig,
    *,
    connection_id: str,
    status: CaseStatus = CaseStatus.OPEN,
) -> tuple[Contact, Case]:
    """Seed one contact + one case at ``status``."""
    async with db_config.session_factory() as sess:
        repo = SqlSupportRepository(sess)
        contact = new_contact(
            project_id="proj-1",
            now_iso=_NOW,
            display_name="Test",
            identities=(
                ContactIdentity(
                    kind="telegram", value="user-1"
                ),
            ),
        )
        await repo.add_contact(contact)
        await sess.flush()

        case = new_case(
            project_id="proj-1",
            contact_id=contact.id,
            connection_id=connection_id,
            external_thread_key="thread-1",
            now_iso=_NOW,
        )
        if status is not CaseStatus.OPEN:
            case = case.with_status(status, now_iso=_NOW)
        await repo.add_case(case)
        await sess.commit()
    return contact, case


# ===========================================================================
# Happy paths
# ===========================================================================


class TestHappyPath:
    async def test_escalate_moves_to_waiting_human(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        conn_id = await _seed_connection(db_config)
        _, case = await _seed_case(
            db_config, connection_id=conn_id
        )

        result = await escalate_case(
            session=session,
            case_id=case.id,
            reason="Customer is angry",
            actor="automation:auto-1",
            now_iso=_LATER,
        )
        await session.commit()

        assert result.status is CaseStatus.WAITING_HUMAN
        assert result.resolved_at is None
        assert result.closed_at is None

        # Reload to verify persistence.
        repo = SqlSupportRepository(session)
        reloaded = await repo.get_case(case.id)
        assert reloaded is not None
        assert reloaded.status is CaseStatus.WAITING_HUMAN

        # System event message appended.
        messages = await repo.list_messages_for_case(case.id)
        assert len(messages) == 1
        event = messages[0]
        assert event.direction is MessageDirection.SYSTEM_EVENT
        assert event.sender == "automation:auto-1"
        assert "Customer is angry" in event.content_text

    async def test_assign_to_persisted(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        conn_id = await _seed_connection(db_config)
        _, case = await _seed_case(
            db_config, connection_id=conn_id
        )

        result = await escalate_case(
            session=session,
            case_id=case.id,
            reason="High priority",
            actor="operator:u-1",
            now_iso=_LATER,
            assign_to="operator-7",
        )
        await session.commit()

        assert result.assigned_to == "operator-7"

        repo = SqlSupportRepository(session)
        reloaded = await repo.get_case(case.id)
        assert reloaded is not None
        assert reloaded.assigned_to == "operator-7"

    async def test_from_waiting_customer_works(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        conn_id = await _seed_connection(db_config)
        _, case = await _seed_case(
            db_config,
            connection_id=conn_id,
            status=CaseStatus.WAITING_CUSTOMER,
        )

        result = await escalate_case(
            session=session,
            case_id=case.id,
            reason="Customer stopped replying, operator needed",
            actor="operator:u-1",
            now_iso=_LATER,
        )
        await session.commit()

        assert result.status is CaseStatus.WAITING_HUMAN


# ===========================================================================
# Guards
# ===========================================================================


class TestGuards:
    async def test_terminal_case_raises(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        conn_id = await _seed_connection(db_config)
        _, case = await _seed_case(
            db_config,
            connection_id=conn_id,
            status=CaseStatus.CLOSED,
        )

        with pytest.raises(ValidationError) as exc_info:
            await escalate_case(
                session=session,
                case_id=case.id,
                reason="x",
                actor="op",
                now_iso=_LATER,
            )
        assert "terminal" in str(exc_info.value)

    async def test_missing_case_raises_not_found(
        self, session: AsyncSession
    ) -> None:
        with pytest.raises(NotFoundError):
            await escalate_case(
                session=session,
                case_id="does-not-exist",
                reason="x",
                actor="op",
                now_iso=_LATER,
            )

    async def test_empty_reason_raises(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        conn_id = await _seed_connection(db_config)
        _, case = await _seed_case(
            db_config, connection_id=conn_id
        )

        with pytest.raises(ValidationError):
            await escalate_case(
                session=session,
                case_id=case.id,
                reason="   ",
                actor="op",
                now_iso=_LATER,
            )

    async def test_empty_actor_raises(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        conn_id = await _seed_connection(db_config)
        _, case = await _seed_case(
            db_config, connection_id=conn_id
        )

        with pytest.raises(ValidationError):
            await escalate_case(
                session=session,
                case_id=case.id,
                reason="valid",
                actor="",
                now_iso=_LATER,
            )


__all__: list[str] = []
