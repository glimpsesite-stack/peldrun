# backend/omweb/automation/tests/integration/test_budgeted_gateway.py

"""Integration tests for ``BudgetedModelGateway``.

Uses the real ``SqlBudgetRepository`` and a fake inner gateway.
Exercises: success path (settle + ledger), budget-exceeded path,
inner-failure path (release), and no-budget path.

Seeding uses ``create_run`` (see ``test_budget_repo.py`` for the
rationale) so this file too stays immune to ``runs`` schema drift.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.models.budgeted_model_gateway import (
    BudgetedModelGateway,
)
from omweb.automation.adapters.persistence.models.accounting import (
    BudgetReservationModel,
    UsageLedgerModel,
)
from omweb.automation.adapters.persistence.repositories.budget_repo import (
    SqlBudgetRepository,
)
from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.adapters.queue.sqlite_queue import (
    SqliteDurableQueue,
)
from omweb.automation.application.runs.create import create_run
from omweb.automation.domain.automation.entity import ModelSelection
from omweb.automation.ports.model_gateway import (
    StructuredGenerationRequest,
    StructuredGenerationResult,
)
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import ExecutionError


pytestmark = pytest.mark.asyncio

_NOW = "2025-01-01T10:00:00Z"


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _FakeInnerGateway:
    """Deterministic ModelGateway stand-in."""

    def __init__(
        self,
        *,
        input_tokens: int | None = 100,
        output_tokens: int | None = 50,
        raises: Exception | None = None,
    ) -> None:
        self._input = input_tokens
        self._output = output_tokens
        self._raises = raises
        self.calls = 0

    async def generate_structured(
        self, request: StructuredGenerationRequest
    ) -> StructuredGenerationResult:
        self.calls += 1
        if self._raises is not None:
            raise self._raises
        return StructuredGenerationResult(
            output={"ok": True},
            input_tokens=self._input,
            output_tokens=self._output,
            provider_request_id="fake-1",
        )


async def _seed_run(db_config: DatabaseConfig) -> str:
    """Seed automation + create one run. Returns the generated run id."""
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
                "'auto-bg','global','seed','enabled',1,'p','m',"
                "'[]','{}','{}','{}','{}','{}','{}',:now,:now,1)"
            ),
            {"now": _NOW},
        )
        await s.commit()

    async with db_config.session_factory() as s:
        run = await create_run(
            automation_id="auto-bg",
            workflow_version=1,
            trigger_kind="manual",
            idempotency_key="k-bg",
            now_iso=_NOW,
            run_repo=SqlRunRepository(s),
            queue=SqliteDurableQueue(s),
        )
        return run.id


def _request() -> StructuredGenerationRequest:
    return StructuredGenerationRequest(
        model=ModelSelection(
            provider_id="openai", model_id="gpt-4"
        ),
        system_prompt="You are a helper.",
        user_prompt="Say hello.",
        output_schema={"type": "object"},
        max_output_tokens=100,
    )


@pytest_asyncio.fixture
async def session(db_config: DatabaseConfig) -> AsyncIterator[AsyncSession]:
    async with db_config.session_factory() as sess:
        yield sess


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestBudgetedGateway:
    async def test_success_path_settles_and_records_ledger(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        run_id = await _seed_run(db_config)
        repo = SqlBudgetRepository(session)
        inner = _FakeInnerGateway(
            input_tokens=80, output_tokens=40
        )
        gateway = BudgetedModelGateway(
            inner, repo,
            run_id=run_id,
            automation_id="auto-bg",
            step_id="s1",
            budgets={"max_run_tokens": 5000},
            now_iso_fn=lambda: _NOW,
        )

        result = await gateway.generate_structured(_request())
        await session.commit()

        assert result.input_tokens == 80
        assert inner.calls == 1

        # Ledger row written.
        ledger = (
            await session.execute(
                select(UsageLedgerModel).where(
                    UsageLedgerModel.run_id == run_id
                )
            )
        ).scalars().all()
        assert len(ledger) == 1
        assert ledger[0].total_tokens == 120

        # Reservation is settled.
        resv = (
            await session.execute(
                select(BudgetReservationModel).where(
                    BudgetReservationModel.run_id == run_id
                )
            )
        ).scalars().all()
        assert len(resv) == 1
        assert resv[0].status == "settled"

    async def test_budget_exceeded_blocks_inner(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        run_id = await _seed_run(db_config)
        repo = SqlBudgetRepository(session)
        # Prior step already consumed most of the budget.
        await repo.reserve(
            run_id=run_id,
            automation_id="auto-bg",
            step_id="s0",
            reserved_tokens=90,
            max_run_tokens=None,
            now_iso=_NOW,
            expires_at_iso="2025-01-01T10:05:00Z",
        )
        await session.commit()

        inner = _FakeInnerGateway()
        gateway = BudgetedModelGateway(
            inner, repo,
            run_id=run_id,
            automation_id="auto-bg",
            step_id="s1",
            budgets={"max_run_tokens": 100},  # only 10 left
            now_iso_fn=lambda: _NOW,
        )

        with pytest.raises(ExecutionError) as exc_info:
            await gateway.generate_structured(_request())

        assert exc_info.value.extra["code"] == "budget_exceeded"
        assert inner.calls == 0  # inner NOT called

    async def test_inner_failure_releases_reservation(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        run_id = await _seed_run(db_config)
        repo = SqlBudgetRepository(session)
        inner = _FakeInnerGateway(
            raises=RuntimeError("provider exploded")
        )
        gateway = BudgetedModelGateway(
            inner, repo,
            run_id=run_id,
            automation_id="auto-bg",
            step_id="s1",
            budgets={"max_run_tokens": 5000},
            now_iso_fn=lambda: _NOW,
        )

        with pytest.raises(RuntimeError, match="provider exploded"):
            await gateway.generate_structured(_request())
        await session.commit()

        # Reservation is released, not settled.
        rows = (
            await session.execute(
                select(BudgetReservationModel).where(
                    BudgetReservationModel.run_id == run_id
                )
            )
        ).scalars().all()
        assert len(rows) == 1
        assert rows[0].status == "released"

        # No ledger row.
        ledger = (
            await session.execute(
                select(UsageLedgerModel).where(
                    UsageLedgerModel.run_id == run_id
                )
            )
        ).scalars().all()
        assert ledger == []

    async def test_no_budget_configured_still_reserves_and_settles(
        self,
        db_config: DatabaseConfig,
        session: AsyncSession,
    ) -> None:
        """Budgets empty -> unlimited, but audit trail still recorded."""
        run_id = await _seed_run(db_config)
        repo = SqlBudgetRepository(session)
        inner = _FakeInnerGateway()
        gateway = BudgetedModelGateway(
            inner, repo,
            run_id=run_id,
            automation_id="auto-bg",
            step_id="s1",
            budgets={},  # no limits
            now_iso_fn=lambda: _NOW,
        )

        result = await gateway.generate_structured(_request())
        await session.commit()

        assert result.output == {"ok": True}
        resv = (
            await session.execute(
                select(BudgetReservationModel).where(
                    BudgetReservationModel.run_id == run_id
                )
            )
        ).scalars().all()
        assert resv[0].status == "settled"
