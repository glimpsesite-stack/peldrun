# backend/omweb/automation/api/v1/execution_events.py

"""HTTP endpoints for run execution state and live events (V2 API).

Mounted under ``/api/automation/v2/runs`` by ``api/v2/router.py``:

    GET   /{run_id}/state       one-shot state snapshot
    GET   /{run_id}/events      SSE live-update stream
    POST  /{run_id}/cancel      mark a run CANCELLED

The SSE endpoint uses POLLING internally (500ms) rather than a
LISTEN/NOTIFY-style push. On SQLite there is no notify channel; on
Postgres a future adapter can swap the transport without changing
the client contract. The event names and payload shapes stay the
same — the frontend does not care how the events are produced.
"""

from __future__ import annotations

import asyncio
import json
from typing import AsyncIterator

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    status,
)
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from omweb.automation.adapters.persistence.repositories.run_graph_state_repo import (
    SqlGraphStateStore,
)
from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.api.v1.deps import get_db_config
from omweb.automation.domain.automation.status import RunStatus
from omweb.automation.domain.execution.graph_run_state import (
    GraphRunState,
)
from omweb.automation.shared.clock import SystemClock, to_iso
from omweb.automation.shared.db.session import DatabaseConfig


router = APIRouter(tags=["automation-runs-v2"])


#: How often the SSE generator polls the state table.
_SSE_POLL_INTERVAL_SECONDS = 0.5


# ---------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------


class NodeStateSnapshot(BaseModel):
    status: str
    attempt: int
    output: dict | None = None
    selected_outputs: list[str] = Field(default_factory=list)
    error: dict | None = None


class RunStateResponse(BaseModel):
    run_id: str
    graph_id: str
    lifecycle: str
    failure_reason: dict | None = None
    node_states: dict[str, NodeStateSnapshot]
    edge_status: dict[str, str]
    created_at: str
    updated_at: str


class CancelResponse(BaseModel):
    run_id: str
    previous_status: str
    new_status: str
    message: str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _state_to_response(state: GraphRunState) -> RunStateResponse:
    return RunStateResponse(
        run_id=state.run_id,
        graph_id=state.graph_id,
        lifecycle=state.lifecycle.value,
        failure_reason=state.failure_reason,
        node_states={
            nid: NodeStateSnapshot(
                status=ns.status.value,
                attempt=ns.attempt,
                output=ns.output,
                selected_outputs=list(ns.selected_outputs),
                error=ns.error,
            )
            for nid, ns in state.node_states.items()
        },
        edge_status={
            eid: s.value for eid, s in state.edge_status.items()
        },
        created_at=state.created_at,
        updated_at=state.updated_at,
    )


async def _load_state(
    db: DatabaseConfig, run_id: str
) -> GraphRunState | None:
    async with db.session_factory() as sess:
        store = SqlGraphStateStore(sess)
        return await store.load(run_id)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get(
    "/{run_id}/state",
    response_model=RunStateResponse,
    summary="Snapshot of a run's current graph state",
)
async def get_run_state_endpoint(
    run_id: str,
    db: DatabaseConfig = Depends(get_db_config),
) -> RunStateResponse:
    state = await _load_state(db, run_id)
    if state is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "error": "not_found",
                "message": (
                    f"No graph state for run {run_id!r}. "
                    f"Either the run has not started or it was "
                    f"executed on the legacy V1 runtime."
                ),
            },
        )
    return _state_to_response(state)


@router.post(
    "/{run_id}/cancel",
    response_model=CancelResponse,
    summary="Cancel an in-flight run",
)
async def cancel_run_endpoint(
    run_id: str,
    db: DatabaseConfig = Depends(get_db_config),
) -> CancelResponse:
    """Mark a run as FAILED with a ``cancelled_by_user`` code.

    This is a best-effort signal — a node that is currently
    executing will finish before the run observes the cancellation.
    True mid-node cancellation requires cooperative checking inside
    the node executor and is deferred to a later phase.

    Not idempotent: cancelling an already-terminal run returns 400.
    """
    async with db.session_factory() as sess:
        run_repo = SqlRunRepository(sess)
        run = await run_repo.get(run_id)
        if run is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "error": "not_found",
                    "message": f"Run {run_id!r} not found.",
                },
            )

        previous_status = run.status.value
        if run.status in {
            RunStatus.SUCCEEDED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
        }:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "error": "already_terminal",
                    "message": (
                        f"Run {run_id!r} is already in terminal "
                        f"state {previous_status!r}."
                    ),
                },
            )

        now_iso = to_iso(SystemClock().now())
        try:
            failed = run.with_status(
                RunStatus.FAILED,
                now_iso=now_iso,
                error={
                    "code": "cancelled_by_user",
                    "message": (
                        "Run cancelled by an explicit API call."
                    ),
                    "previous_status": previous_status,
                },
            )
            await run_repo.update_status(
                failed, expected_status=run.status
            )
            await sess.commit()
        except Exception as exc:
            await sess.rollback()
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail={
                    "error": "cancel_failed",
                    "message": str(exc),
                },
            ) from exc

    return CancelResponse(
        run_id=run_id,
        previous_status=previous_status,
        new_status=RunStatus.FAILED.value,
        message=(
            "Run marked FAILED (cancelled). An in-flight node may "
            "still complete; true mid-node cancellation is a "
            "future phase."
        ),
    )


@router.get(
    "/{run_id}/events",
    summary="SSE stream of run execution events",
)
async def stream_run_events_endpoint(
    run_id: str,
    request: Request,
    db: DatabaseConfig = Depends(get_db_config),
) -> StreamingResponse:
    """Server-Sent Events stream of a run's execution progress.

    Emitted events (all ``data:`` payloads are JSON):

    * ``snapshot`` — first event; the full current state. Frontend
      uses this to initialize its view without a separate GET.
    * ``node_status`` — a node's status changed. Payload:
      ``{node_id, status, attempt, timestamp}``.
    * ``run_lifecycle`` — the overall run lifecycle changed.
      Payload: ``{lifecycle, failure_reason, timestamp}``.
    * ``end`` — the run reached a terminal state; the stream will
      close after this event. Payload: empty object.
    * ``not_found`` — no state row for this run; stream closes.

    Reconnection: the client SHOULD re-open the stream with a fresh
    ``GET`` on the events endpoint. Because the stream is
    snapshot-then-delta (not sequence-numbered), a reconnecting
    client loses nothing — the new ``snapshot`` event carries the
    full current state.
    """

    async def event_generator() -> AsyncIterator[bytes]:
        seen_nodes: dict[str, str] = {}
        seen_lifecycle: str | None = None
        first_emit = True

        while True:
            # Cooperative cancellation on client disconnect.
            if await request.is_disconnected():
                return

            state = await _load_state(db, run_id)
            if state is None:
                payload = json.dumps({"run_id": run_id})
                yield f"event: not_found\ndata: {payload}\n\n".encode()
                return

            if first_emit:
                first_emit = False
                snap = _state_to_response(state).model_dump()
                yield (
                    f"event: snapshot\n"
                    f"data: {json.dumps(snap)}\n\n"
                ).encode()

            # Per-node status deltas.
            for nid, ns in state.node_states.items():
                current = ns.status.value
                if seen_nodes.get(nid) != current:
                    seen_nodes[nid] = current
                    delta = {
                        "node_id": nid,
                        "status": current,
                        "attempt": ns.attempt,
                        "timestamp": state.updated_at,
                    }
                    yield (
                        f"event: node_status\n"
                        f"data: {json.dumps(delta)}\n\n"
                    ).encode()

            # Run lifecycle delta.
            if seen_lifecycle != state.lifecycle.value:
                seen_lifecycle = state.lifecycle.value
                delta = {
                    "lifecycle": state.lifecycle.value,
                    "failure_reason": state.failure_reason,
                    "timestamp": state.updated_at,
                }
                yield (
                    f"event: run_lifecycle\n"
                    f"data: {json.dumps(delta)}\n\n"
                ).encode()

            if state.is_terminal:
                yield b"event: end\ndata: {}\n\n"
                return

            await asyncio.sleep(_SSE_POLL_INTERVAL_SECONDS)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


__all__ = ["router"]
