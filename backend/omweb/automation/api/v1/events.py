# backend/omweb/automation/api/v1/events.py

"""HTTP endpoints for the inbox / event runtime (Phase 11 close-out).

Three endpoints, auto-registered by ``api/v1/router.py`` under
``/api/automation/v1/events``:

    GET    /                        list inbox events
    GET    /{event_id}              fetch one event
    POST   /{event_id}/replay       requeue or rerun the event

Design invariants
-----------------

* **Reads are side-effect free.** ``GET /`` and ``GET /{id}`` never
  mutate the inbox; the payload is returned verbatim (it is already
  JSON-safe, normalized at ingest time).

* **Replay is explicit about its cost.** ``mode=requeue`` (default)
  re-dispatches through the inbox worker and is idempotent on the
  run side. ``mode=rerun`` creates genuinely new runs and therefore
  requires a ``replay_key``; the endpoint refuses the request
  without one (422 from the use case's ValidationError -> 400).

* **No secrets, no cross-project leakage.** ``inbox_events`` has no
  ``project_id`` column; the project is reached through
  ``connections.project_id``. Filtering by project is therefore a
  frontend concern (it lists connections first), and this endpoint
  intentionally exposes only ``connection_id``. An operator who can
  see a connection can see its events -- that is the authorization
  boundary the rest of the API already uses.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field

from omweb.automation.adapters.persistence.repositories.automation_repo import (
    SqlAutomationRepository,
)
from omweb.automation.adapters.persistence.repositories.event_repo import (
    SqlEventRepository,
)
from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.adapters.queue.sqlite_queue import (
    SqliteDurableQueue,
)
from omweb.automation.api.v1.deps import get_db_config
from omweb.automation.application.triggers.replay import (
    ReplayMode,
    replay_event,
)
from omweb.automation.ports.event_intake import InboxEvent
from omweb.automation.shared.clock import SystemClock, to_iso
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import AutomationError


router = APIRouter(tags=["events"])


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class InboxEventResponse(BaseModel):
    """Read-side view of an ``inbox_events`` row."""

    event_id: str
    connection_id: str
    external_event_id: str
    event_type: str
    status: str
    attempt: int
    max_attempts: int
    available_at: str
    lease_owner: str | None
    lease_expires_at: str | None
    processed_at: str | None
    error: dict[str, Any] | None
    payload: dict[str, Any]
    created_at: str
    updated_at: str


class InboxEventListResponse(BaseModel):
    """Body for ``GET /``."""

    items: list[InboxEventResponse]
    count: int


class ReplayRequest(BaseModel):
    """Body for ``POST /{event_id}/replay``."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["requeue", "rerun"] = "requeue"
    #: Required for ``rerun``; scopes the new idempotency keys so a
    #: retried HTTP request does not create a second batch of runs.
    replay_key: str | None = Field(default=None, max_length=200)
    #: Requeue mode only -- give the event a fresh retry budget.
    reset_attempts: bool = True


class ReplayResponse(BaseModel):
    """Body for ``POST /{event_id}/replay``."""

    event_id: str
    mode: str
    correlation_id: str
    requeued: bool
    run_ids: list[str]
    skipped_automation_ids: list[str]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _http_from_error(exc: Exception) -> HTTPException:
    """Translate an ``AutomationError`` into an HTTP error."""
    if isinstance(exc, AutomationError):
        return HTTPException(
            status_code=exc.status_code,
            detail={
                "error": exc.code,
                "message": str(exc),
                "extra": exc.extra or {},
            },
        )
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail={"error": "internal_error", "message": str(exc)},
    )


def _to_event_response(event: InboxEvent) -> InboxEventResponse:
    return InboxEventResponse(
        event_id=event.id,
        connection_id=event.connection_id,
        external_event_id=event.external_event_id,
        event_type=event.event_type,
        status=event.status,
        attempt=event.attempt,
        max_attempts=event.max_attempts,
        available_at=event.available_at,
        lease_owner=event.lease_owner,
        lease_expires_at=event.lease_expires_at,
        processed_at=event.processed_at,
        error=dict(event.error) if event.error else None,
        payload=dict(event.payload or {}),
        created_at=event.created_at,
        updated_at=event.updated_at,
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=InboxEventListResponse,
    summary="List inbox events",
)
async def list_events_endpoint(
    db: DatabaseConfig = Depends(get_db_config),
    status_filter: Annotated[
        Literal["pending", "processing", "done", "dead", "all"],
        Query(alias="status"),
    ] = "all",
    connection_id: Annotated[str | None, Query()] = None,
    event_type: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> InboxEventListResponse:
    """Return inbox events, newest first.

    ``status=dead`` is the operator's failure queue: those events
    exhausted their retry budget and need either a fix + replay or
    an explicit dismissal. ``status=all`` is the default because the
    UI opens on the full inbox.
    """
    usecase_status = (
        None if status_filter == "all" else status_filter
    )
    async with db.session_factory() as sess:
        try:
            repo = SqlEventRepository(sess)
            items = await repo.list_events(
                status=usecase_status,
                connection_id=connection_id,
                event_type=event_type,
                limit=limit,
            )
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return InboxEventListResponse(
        items=[_to_event_response(e) for e in items],
        count=len(items),
    )


@router.get(
    "/{event_id}",
    response_model=InboxEventResponse,
    summary="Get an inbox event",
)
async def get_event_endpoint(
    event_id: str,
    db: DatabaseConfig = Depends(get_db_config),
) -> InboxEventResponse:
    """Fetch one event by ID. Returns 404 when it does not exist."""
    async with db.session_factory() as sess:
        repo = SqlEventRepository(sess)
        event = await repo.get_event(event_id)

    if event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "error": "not_found",
                "message": f"Event {event_id!r} not found.",
            },
        )
    return _to_event_response(event)


@router.post(
    "/{event_id}/replay",
    response_model=ReplayResponse,
    summary="Replay an inbox event",
)
async def replay_event_endpoint(
    event_id: str,
    payload: ReplayRequest,
    db: DatabaseConfig = Depends(get_db_config),
) -> ReplayResponse:
    """Requeue or rerun one event.

    ``mode=requeue`` (default) puts the event back in the inbox
    queue; the worker re-dispatches it and run creation is
    idempotent, so no duplicate run appears.

    ``mode=rerun`` requires ``replay_key`` and creates a new run per
    matching subscription. Use it only when the original run
    completed and the work must be redone.

    Errors:

      * 400 -- event currently ``processing``, unknown mode, or
        ``rerun`` without ``replay_key``.
      * 404 -- no such event.
      * 409 -- the event lease moved concurrently.
    """
    mode: ReplayMode = payload.mode
    now_iso = to_iso(SystemClock().now())

    async with db.session_factory() as sess:
        try:
            event_repo = SqlEventRepository(sess)
            automation_repo = SqlAutomationRepository(sess)
            run_repo = SqlRunRepository(sess)
            queue = SqliteDurableQueue(sess)

            result = await replay_event(
                event_id=event_id,
                mode=mode,
                replay_key=payload.replay_key,
                reset_attempts=payload.reset_attempts,
                event_port=event_repo,
                automation_repo=automation_repo,
                run_repo=run_repo,
                queue=queue,
                now_iso=now_iso,
            )
            await sess.commit()
        except HTTPException:
            raise
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return ReplayResponse(
        event_id=result.event_id,
        mode=result.mode,
        correlation_id=result.correlation_id,
        requeued=result.requeued,
        run_ids=list(result.run_ids),
        skipped_automation_ids=list(result.skipped_automation_ids),
    )


__all__ = ["router"]
