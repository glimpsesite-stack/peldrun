# backend/omweb/automation/tests/integration/test_broker.py

"""Integration tests for ``PolicyBroker``.

Covers the four decisions the broker must support:
  * ``allow``      -- policy rule says allow
  * ``deny``       -- policy rule says deny
  * ``require_approval`` -- creates a pending approval row
  * re-authorization -- a previously approved approval
                        short-circuits the next call
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.models.policy import (
    ApprovalModel,
)
from omweb.automation.adapters.persistence.repositories.approval_repo import (
    SqlApprovalRepository,
)
from omweb.automation.adapters.persistence.repositories.automation_repo import (
    SqlAutomationRepository,
)
from omweb.automation.adapters.persistence.repositories.budget_repo import (
    SqlBudgetRepository,
)
from omweb.automation.adapters.persistence.repositories.policy_repo import (
    SqlPolicyRepository,
)
from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.adapters.queue.sqlite_queue import (
    SqliteDurableQueue,
)
from omweb.automation.application.actions.broker import PolicyBroker
from omweb.automation.application.approvals.decide import (
    decide_approval,
)
from omweb.automation.application.runs.create import create_run
from omweb.automation.ports.policy import ActionRequest
from omweb.automation.shared.db.session import DatabaseConfig


pytestmark = pytest.mark.asyncio

_NOW = "2025-01-01T10:00:00Z"


@pytest_asyncio.fixture
async def session(db_config: DatabaseConfig) -> AsyncIterator[AsyncSession]:
    async with db_config.session_factory() as sess:
        yield sess


async def _seed_run(
    db_config: DatabaseConfig,
    *,
    idempotency_key: str,
) -> str:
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
                "'auto-bk','global','seed','enabled',1,'p','m',"
                "'[]','{}','{}','{}','{}','{}','{}',:now,:now,1)"
            ),
            {"now": _NOW},
        )
        await s.commit()

    async with db_config.session_factory() as s:
        run = await create_run(
            automation_id="auto-bk",
            workflow_version=1,
            trigger_kind="manual",
            idempotency_key=idempotency_key,
            now_iso=_NOW,
            run_repo=SqlRunRepository(s),
            queue=SqliteDurableQueue(s),
        )
        return run.id


def _make_broker(session: AsyncSession) -> PolicyBroker:
    return PolicyBroker(
        approval_port=SqlApprovalRepository(session),
        policy_repo=SqlPolicyRepository(session),
        automation_repo=SqlAutomationRepository(session),
        budget_port=SqlBudgetRepository(session),
    )


def _make_request(
    run_id: str,
    *,
    action_type: str = "send_email",
    action_ref: str | None = "alice@example.com",
) -> ActionRequest:
    return ActionRequest(
        run_id=run_id,
        automation_id="auto-bk",
        project_id=None,
        action_type=action_type,
        action_ref=action_ref,
        payload={"subject": "hi"},
    )


class TestBroker:
    async def test_allow_via_policy(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        run_id = await _seed_run(
            db_config, idempotency_key="bk-k1"
        )
        await SqlPolicyRepository(session).add(
            scope_type="automation",
            scope_id="auto-bk",
            name="allow-email",
            rules=[
                {
                    "action_type": "send_email",
                    "decision": "allow",
                    "reason": "email is fine",
                }
            ],
            now_iso=_NOW,
        )
        await session.commit()

        decision = await _make_broker(session).authorize_action(
            _make_request(run_id), now_iso=_NOW
        )
        await session.commit()

        assert decision.is_allow
        assert decision.reason_code == "policy_matched_allow"
        assert decision.decision_id  # audit row written

    async def test_deny_via_policy(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        run_id = await _seed_run(
            db_config, idempotency_key="bk-k2"
        )
        await SqlPolicyRepository(session).add(
            scope_type="automation",
            scope_id="auto-bk",
            name="deny-email",
            rules=[
                {
                    "action_type": "send_email",
                    "decision": "deny",
                    "reason": "no outbound email",
                }
            ],
            now_iso=_NOW,
        )
        await session.commit()

        decision = await _make_broker(session).authorize_action(
            _make_request(run_id), now_iso=_NOW
        )
        await session.commit()

        assert decision.is_deny
        assert decision.reason_code == "policy_matched_deny"

    async def test_require_approval_creates_pending_row(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        run_id = await _seed_run(
            db_config, idempotency_key="bk-k3"
        )
        await SqlPolicyRepository(session).add(
            scope_type="automation",
            scope_id="auto-bk",
            name="approve-email",
            rules=[
                {
                    "action_type": "send_email",
                    "decision": "require_approval",
                    "reason": "email needs a human",
                }
            ],
            now_iso=_NOW,
        )
        await session.commit()

        decision = await _make_broker(session).authorize_action(
            _make_request(run_id), now_iso=_NOW
        )
        await session.commit()

        assert decision.requires_approval
        assert decision.approval_id is not None

        # Verify the approval row exists with status="pending".
        stmt = select(ApprovalModel).where(
            ApprovalModel.id == decision.approval_id
        )
        row = (await session.execute(stmt)).scalar_one()
        assert row.status == "pending"
        assert row.run_id == run_id

    async def test_re_authorization_after_approval(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        """A previously approved request short-circuits the broker."""
        run_id = await _seed_run(
            db_config, idempotency_key="bk-k4"
        )
        await SqlPolicyRepository(session).add(
            scope_type="automation",
            scope_id="auto-bk",
            name="approve-email",
            rules=[
                {
                    "action_type": "send_email",
                    "decision": "require_approval",
                    "reason": "needs human",
                }
            ],
            now_iso=_NOW,
        )
        await session.commit()

        broker = _make_broker(session)
        request = _make_request(run_id)

        # First call: require_approval.
        d1 = await broker.authorize_action(
            request, now_iso=_NOW
        )
        await session.commit()
        assert d1.requires_approval
        assert d1.approval_id is not None

        # A human approves it.
        await decide_approval(
            approval_port=SqlApprovalRepository(session),
            approval_id=d1.approval_id,
            approved=True,
            decided_by="admin",
            reason="looks good",
            now_iso=_NOW,
        )
        await session.commit()

        # Second call: same triple -> allow via approval_granted.
        d2 = await broker.authorize_action(
            request, now_iso=_NOW
        )
        await session.commit()

        assert d2.is_allow
        assert d2.reason_code == "approval_granted"
        # No new approval requested.
        assert d2.approval_id is None


__all__: list[str] = []
