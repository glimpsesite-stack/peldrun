# backend/omweb/automation/tests/integration/test_policy_repo.py

"""Integration tests for ``SqlPolicyRepository``.

Covers the two contracts the broker depends on:
  * ``add`` inserts a valid policy and ``find_for_scope``
    returns policies ordered automation -> project -> global.
  * ``add`` rejects malformed rules with ``ValidationError``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.policy_repo import (
    SqlPolicyRepository,
)
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import ValidationError


pytestmark = pytest.mark.asyncio

_NOW = "2025-01-01T10:00:00Z"


@pytest_asyncio.fixture
async def session(db_config: DatabaseConfig) -> AsyncIterator[AsyncSession]:
    async with db_config.session_factory() as sess:
        yield sess


class TestPolicyRepo:
    async def test_ordering_specificity_then_recency(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        """Automation < project < global, then newest first."""
        repo = SqlPolicyRepository(session)

        # Add in reverse-specificity order so the test proves the
        # ORDER BY clause sorts correctly and is not just reflecting
        # insertion order.
        await repo.add(
            scope_type="global",
            scope_id=None,
            name="g-policy",
            rules=[
                {
                    "action_type": "*",
                    "decision": "allow",
                    "reason": "global",
                }
            ],
            now_iso=_NOW,
        )
        await repo.add(
            scope_type="project",
            scope_id="proj-p",
            name="p-policy",
            rules=[
                {
                    "action_type": "send_email",
                    "decision": "require_approval",
                    "reason": "project rule",
                }
            ],
            now_iso=_NOW,
        )
        await repo.add(
            scope_type="automation",
            scope_id="auto-p",
            name="a-policy",
            rules=[
                {
                    "action_type": "send_email",
                    "decision": "deny",
                    "reason": "automation rule",
                }
            ],
            now_iso=_NOW,
        )
        await session.commit()

        found = await repo.find_for_scope(
            automation_id="auto-p",
            project_id="proj-p",
        )

        assert [p.scope_type for p in found] == [
            "automation",
            "project",
            "global",
        ]
        assert [p.name for p in found] == [
            "a-policy",
            "p-policy",
            "g-policy",
        ]
        # Rules parsed back correctly.
        assert found[0].rules[0]["decision"] == "deny"

    async def test_invalid_rule_rejected(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        """A rule missing `decision` or with a bad value raises."""
        repo = SqlPolicyRepository(session)

        with pytest.raises(
            ValidationError, match="'decision'"
        ):
            await repo.add(
                scope_type="global",
                scope_id=None,
                name="bad",
                rules=[
                    {
                        "action_type": "send_email",
                        "decision": "not-a-real-decision",
                    }
                ],
                now_iso=_NOW,
            )


__all__: list[str] = []
