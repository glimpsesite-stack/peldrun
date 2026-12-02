# backend/omweb/automation/tests/integration/test_approval_repo.py

"""Integration tests for ``SqlApprovalRepository``.

Covers:
  * ``create_pending`` + ``decide_approval`` transitions the row
    to ``approved`` and preserves ``action_ref`` through the
    payload round-trip.
  * ``find_approved`` matches on the exact
    ``(run_id, action_type, action_ref)`` triple.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.approval_repo import (
    SqlApprovalRepository,
)
from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.adapters.queue.sqlite_queue import (
    SqliteDurableQueue,
)
from omweb.automation.application.runs.create import create_run
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import ValidationError


pytestmark = pytest.mark.asyncio

_NOW = "2025-01-01T10:00:00Z"
_EXPIRES = "2025-01-01T11:00:00Z"


@pytest_asyncio.fixture
async def session(db_config: DatabaseConfig) -> AsyncIterator[AsyncSession]:
    async with db_config.session_factory() as sess:
        yield sess


async def _seed_run(
    db_config: DatabaseConfig,
    *,
    idempotency_key: str,
) -> str:
    """Seed automation + run. Returns the run id."""
    async with db_config.session_factory() as s:
        await s.execute(
            text(
                "INSERT INTO automations ("
                "id, scope_type, name, status, workflow_version, "
                "model_provider_id, model_model_id, "
                "triggers_json, context_json, policies_json, "
                "budgets_json, concurrency_json, "
                "failure_policy_json, retention_policy_json, "
                "created_at, updated_at, revision"
                ") VALUES ("
                "'auto-ap','global','seed','enabled',1,'p','m',"
                "'[]','{}','{}','{}','{}','{}','{}',:now,:now,1)"
            ),
            {"now": _NOW},
        )
        await s.commit()

    async with db_config.session_factory() as s:
        run = await create_run(
            automation_id="auto-ap",
            workflow_version=1,
            trigger_kind="manual",
            idempotency_key=idempotency_key,
            now_iso=_NOW,
            run_repo=SqlRunRepository(s),
            queue=SqliteDurableQueue(s),
        )
        return run.id


async def _seed_decision(
    db_config: DatabaseConfig,
    *,
    decision_id: str,
    run_id: str,
) -> None:
    """Insert a decisions row so the FK on approvals can resolve."""
    async with db_config.session_factory() as s:
        await s.execute(
            text(
                "INSERT INTO decisions ("
                "id, run_id, automation_id, action_type, action_ref, "
                "decision, reason_code, reason_detail_json, "
                "policy_id, created_at"
                ") VALUES ("
                ":id, :run, 'auto-ap', 'send_email', NULL, "
                "'require_approval', 'test', '{}', NULL, :now)"
            ),
            {"id": decision_id, "run": run_id, "now": _NOW},
        )
        await s.commit()


class TestApprovalRepo:
    async def test_create_then_decide(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        run_id = await _seed_run(
            db_config, idempotency_key="ap-k1"
        )
        await _seed_decision(
            db_config,
            decision_id="dec-1",
            run_id=run_id,
        )
        repo = SqlApprovalRepository(session)

        approval = await repo.create_pending(
            decision_id="dec-1",
            run_id=run_id,
            automation_id="auto-ap",
            action_type="send_email",
            action_ref="alice@example.com",
            payload={"subject": "hi"},
            requested_at=_NOW,
            expires_at=_EXPIRES,
        )
        await session.commit()

        # ``action_ref`` survived the JSON round-trip.
        assert approval.action_ref == "alice@example.com"
        assert approval.status == "pending"

        decided = await repo.decide_approval(
            approval.approval_id,
            approved=True,
            decided_by="admin",
            reason="looks fine",
            now_iso=_NOW,
        )
        await session.commit()

        assert decided.status == "approved"
        assert decided.decided_by == "admin"

        # Double-decide raises.
        with pytest.raises(
            ValidationError, match="not pending"
        ):
            await repo.decide_approval(
                approval.approval_id,
                approved=False,
                decided_by="someone-else",
                reason="too late",
                now_iso=_NOW,
            )

    async def test_find_approved_matches_action_ref(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        """Find returns the approved row only for the matching ref."""
        run_id = await _seed_run(
            db_config, idempotency_key="ap-k2"
        )
        await _seed_decision(
            db_config,
            decision_id="dec-2",
            run_id=run_id,
        )
        repo = SqlApprovalRepository(session)

        approval = await repo.create_pending(
            decision_id="dec-2",
            run_id=run_id,
            automation_id="auto-ap",
            action_type="send_email",
            action_ref="bob@example.com",
            payload={},
            requested_at=_NOW,
            expires_at=_EXPIRES,
        )
        await repo.decide_approval(
            approval.approval_id,
            approved=True,
            decided_by="admin",
            reason=None,
            now_iso=_NOW,
        )
        await session.commit()

        # Matching triple -> returned.
        found = await repo.find_approved(
            run_id=run_id,
            action_type="send_email",
            action_ref="bob@example.com",
        )
        assert found is not None
        assert found.approval_id == approval.approval_id

        # Different action_ref -> None.
        missing = await repo.find_approved(
            run_id=run_id,
            action_type="send_email",
            action_ref="carol@example.com",
        )
        assert missing is None


__all__: list[str] = []
