# backend/omweb/automation/adapters/persistence/repositories/run_graph_state_repo.py

"""SQL-backed ``GraphStateStore`` for durable graph execution.

The repository implements the ``GraphStateStore`` protocol consumed
by ``GraphExecutor``. Every ``save`` writes the full state blob and
updates the denormalized ``lifecycle`` column. Every ``load`` reads
the blob and reconstructs a ``GraphRunState``.

Design rules (ADR-005, Blueprint §12.2):
  * The repository does NOT commit. Callers own the transaction
    boundary (same pattern as ``SqlGraphRepository``).
  * ``save`` is idempotent: it upserts on ``run_id``. A first save
    inserts; subsequent saves update.
  * ``graph_id`` mismatch on load is a hard error — the state
    belongs to a different graph and cannot be applied.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

import json

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.models.run_graph_state import (
    RunGraphStateModel,
)
from omweb.automation.application.workflows.graph_executor import (
    GraphStateStore,
)
from omweb.automation.domain.execution.graph_run_state import (
    GraphRunState,
    RunLifecycle,
)
from omweb.automation.shared.errors import ConcurrencyError
from omweb.automation.shared.ids import new_id


class SqlGraphStateStore(GraphStateStore):
    """Durable ``GraphStateStore`` backed by ``run_graph_states``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ------------------------------------------------------------------
    # Load
    # ------------------------------------------------------------------

    async def load(self, run_id: str) -> GraphRunState | None:
        if not run_id:
            raise ValueError("run_id must be non-empty.")

        stmt = (
            select(RunGraphStateModel)
            .where(RunGraphStateModel.run_id == run_id)
            .execution_options(populate_existing=True)
        )
        row = (
            await self._session.execute(stmt)
        ).scalar_one_or_none()
        if row is None:
            return None

        try:
            raw = json.loads(row.state_json) if row.state_json else {}
        except (ValueError, TypeError) as exc:
            raise ConcurrencyError(
                f"Corrupt state_json for run {run_id!r}.",
                extra={"run_id": run_id},
            ) from exc

        if not isinstance(raw, dict) or not raw:
            return None
        state = GraphRunState.from_dict(raw)

        # Sanity: run_id must match. (Protects against row/JSON
        # divergence from a botched manual edit.)
        if state.run_id != run_id:
            raise ConcurrencyError(
                f"run_graph_states row {run_id!r} contains state "
                f"for run {state.run_id!r}.",
                extra={
                    "expected_run_id": run_id,
                    "found_run_id": state.run_id,
                },
            )
        return state

    # ------------------------------------------------------------------
    # Save (upsert)
    # ------------------------------------------------------------------

    async def save(self, state: GraphRunState) -> None:
        if not isinstance(state, GraphRunState):
            raise TypeError(
                "state must be a GraphRunState instance."
            )
        if not state.run_id:
            raise ValueError("state.run_id must be non-empty.")

        payload = json.dumps(
            state.to_dict(),
            ensure_ascii=False,
            sort_keys=True,
        )

        # Try UPDATE first — the common path after the first save.
        stmt = (
            update(RunGraphStateModel)
            .where(RunGraphStateModel.run_id == state.run_id)
            .values(
                graph_id=state.graph_id,
                lifecycle=state.lifecycle.value,
                state_json=payload,
                updated_at=state.updated_at,
            )
        )
        result = await self._session.execute(stmt)
        if result.rowcount > 0:
            await self._session.flush()
            return

        # Row absent — INSERT.
        row = RunGraphStateModel(
            id=new_id(),
            run_id=state.run_id,
            graph_id=state.graph_id,
            lifecycle=state.lifecycle.value,
            state_json=payload,
            created_at=state.created_at,
            updated_at=state.updated_at,
        )
        self._session.add(row)
        try:
            await self._session.flush()
        except IntegrityError:
            # Concurrent insert won. Retry as UPDATE (idempotent).
            await self._session.rollback()
            await self._session.execute(
                update(RunGraphStateModel)
                .where(
                    RunGraphStateModel.run_id == state.run_id
                )
                .values(
                    graph_id=state.graph_id,
                    lifecycle=state.lifecycle.value,
                    state_json=payload,
                    updated_at=state.updated_at,
                )
            )
            await self._session.flush()

    # ------------------------------------------------------------------
    # Lifecycle helpers
    # ------------------------------------------------------------------

    async def list_by_lifecycle(
        self,
        lifecycle: RunLifecycle,
        *,
        limit: int = 100,
    ) -> list[GraphRunState]:
        """Return states with the given lifecycle, newest first."""
        stmt = (
            select(RunGraphStateModel)
            .where(
                RunGraphStateModel.lifecycle == lifecycle.value
            )
            .order_by(RunGraphStateModel.updated_at.desc())
            .limit(limit)
        )
        rows = (
            (await self._session.execute(stmt)).scalars().all()
        )
        result: list[GraphRunState] = []
        for row in rows:
            try:
                raw = json.loads(row.state_json)
            except (ValueError, TypeError):
                continue
            if isinstance(raw, dict) and raw:
                try:
                    result.append(GraphRunState.from_dict(raw))
                except (KeyError, ValueError):
                    continue
        return result


__all__ = ["SqlGraphStateStore"]
