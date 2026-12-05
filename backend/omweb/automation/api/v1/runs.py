# backend/omweb/automation/api/v1/runs.py

"""HTTP endpoints for run lifecycle.

Mounted under ``/api/automation/v1/runs`` by ``api/v1/router.py``:

    GET  /                        list runs (by automation or project)
    POST /                        trigger a manual run
    GET  /{run_id}                fetch one run
    POST /{run_id}/cancel         cooperative cancel

The manual-trigger endpoint is the ONLY way a user starts a run
outside of schedules/events. It performs the same three-step
sequence the trigger layer would:

    1. Load the automation (a missing row is a 404, not a 500).
    2. Compute an idempotency key. If the caller supplies one,
       use it; otherwise generate a UUIDv4 (each manual click is a
       distinct intent, which is exactly what a fresh UUID means).
    3. Call ``create_run`` -- which does its own deduplication
       against that key.

``/runs/{id}/steps`` is intentionally NOT here yet: it needs
``StepRunRepository.list_by_run`` to exist, and shipping a route
that 500s on every call is worse than not having the route.
Adding it in the StepRuns batch will keep the diff focused.

Concurrency contract
--------------------
Cancel requires no ``expected_revision`` -- ``RunRepository``
uses status-based concurrency (see the port docstring), so the
load-then-transition sequence inside ``cancel_run`` is already
race-safe. A concurrent transition by a worker surfaces as 409
with the current status in the payload.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    status,
)
from pydantic import BaseModel, ConfigDict, Field

from omweb.automation.adapters.persistence.repositories.automation_repo import (
    SqlAutomationRepository,
)
from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.adapters.queue.sqlite_queue import (
    SqliteDurableQueue,
)
from omweb.automation.api.v1.deps import get_db_config
from omweb.automation.application.runs.cancel import cancel_run
from omweb.automation.application.runs.create import create_run
from omweb.automation.domain.automation.status import RunStatus
from omweb.automation.domain.execution.run import Run
from omweb.automation.domain.execution.state import (
    ALLOWED_RUN_TRANSITIONS,
)
from omweb.automation.shared.clock import SystemClock, to_iso
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import (
    ConcurrencyError,
    NotFoundError,
    ValidationError,
)


router = APIRouter(tags=["runs"])


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class CreateRunRequest(BaseModel):
    """Body for ``POST /`` (manual trigger)."""

    model_config = ConfigDict(extra="forbid")

    automation_id: str = Field(..., min_length=1, max_length=36)
    input_payload: dict[str, Any] = Field(default_factory=dict)
    #: Optional caller-supplied idempotency key. Empty/missing ->
    #: a fresh UUID is generated, so a double-click becomes two
    #: distinct runs. Pass an explicit key for retries.
    idempotency_key: str | None = Field(
        default=None, max_length=200
    )


class CancelRunRequest(BaseModel):
    """Body for ``POST /{run_id}/cancel``."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(..., min_length=1, max_length=2000)
    actor: str = Field(default="operator", max_length=200)


class RunResponse(BaseModel):
    """Read-side view of a single ``runs`` row."""

    run_id: str
    automation_id: str
    project_id: str | None
    workflow_version: int
    status: str
    trigger_kind: str
    trigger_event_id: str | None
    scheduled_for: str | None
    idempotency_key: str
    input_payload: dict[str, Any]
    output_payload: dict[str, Any] | None
    error: dict[str, Any] | None
    created_at: str
    updated_at: str
    allowed_transitions: list[str] = Field(default_factory=list)


class RunListResponse(BaseModel):
    """Body for ``GET /``."""

    items: list[RunResponse]
    count: int


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _http_from_error(exc: Exception) -> HTTPException:
    if isinstance(exc, NotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "error": exc.code,
                "message": str(exc),
                "extra": exc.extra or {},
            },
        )
    if isinstance(exc, ValidationError):
        return HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": exc.code,
                "message": str(exc),
                "extra": exc.extra or {},
            },
        )
    if isinstance(exc, ConcurrencyError):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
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


def _to_response(run: Run) -> RunResponse:
    allowed = ALLOWED_RUN_TRANSITIONS.get(
        run.status, frozenset()
    )
    return RunResponse(
        run_id=run.id,
        automation_id=run.automation_id,
        project_id=run.project_id,
        workflow_version=run.workflow_version,
        status=run.status.value,
        trigger_kind=run.trigger_kind,
        trigger_event_id=run.trigger_event_id,
        scheduled_for=run.scheduled_for,
        idempotency_key=run.idempotency_key,
        input_payload=dict(run.input_payload or {}),
        output_payload=(
            dict(run.output_payload)
            if run.output_payload is not None
            else None
        ),
        error=(
            dict(run.error)
            if run.error is not None
            else None
        ),
        created_at=run.created_at,
        updated_at=run.updated_at,
        allowed_transitions=sorted(
            s.value for s in allowed
        ),
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=RunListResponse,
    summary="List runs",
)
async def list_runs_endpoint(
    db: DatabaseConfig = Depends(get_db_config),
    automation_id: Annotated[str | None, Query()] = None,
    project_id: Annotated[str | None, Query()] = None,
    status_filter: Annotated[
        Literal[
            "pending",
            "running",
            "waiting_approval",
            "waiting_delay",
            "succeeded",
            "failed",
            "cancelled",
            "all",
        ],
        Query(alias="status"),
    ] = "all",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> RunListResponse:
    """Return runs, newest first.

    Supply exactly one of ``automation_id`` or ``project_id``.
    Supplying both is a 400 (ambiguous scope); supplying neither
    is also a 400 (unbounded query). This mirrors the port's
    design of keeping ``list_by_automation`` and
    ``list_by_project`` separate.
    """
    if (automation_id is None) == (project_id is None):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": "ambiguous_scope",
                "message": (
                    "Supply exactly one of automation_id or "
                    "project_id."
                ),
            },
        )

    usecase_status = (
        None
        if status_filter == "all"
        else RunStatus(status_filter)
    )

    async with db.session_factory() as sess:
        try:
            repo = SqlRunRepository(sess)
            if automation_id is not None:
                items = await repo.list_by_automation(
                    automation_id,
                    status=usecase_status,
                    limit=limit,
                )
            else:
                items = await repo.list_by_project(
                    project_id,
                    status=usecase_status,
                    limit=limit,
                )
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return RunListResponse(
        items=[_to_response(r) for r in items],
        count=len(items),
    )


@router.post(
    "",
    response_model=RunResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Trigger a run manually",
)
async def create_run_endpoint(
    payload: CreateRunRequest,
    db: DatabaseConfig = Depends(get_db_config),
) -> RunResponse:
    """Create a run for an automation (manual trigger).

    The automation must exist and be ENABLED or PAUSED -- a
    disabled automation is rejected (the operator's disable
    decision is authoritative). The workflow version comes from
    the current automation definition; editing the automation
    later does not affect this run because it references the
    version captured at creation time.
    """
    now_iso = to_iso(SystemClock().now())

    async with db.session_factory() as sess:
        try:
            auto_repo = SqlAutomationRepository(sess)
            automation = await auto_repo.get(payload.automation_id)
            if automation is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={
                        "error": "not_found",
                        "message": (
                            f"Automation "
                            f"{payload.automation_id!r} "
                            f"not found."
                        ),
                    },
                )
            from omweb.automation.domain.automation.status import (
                AutomationStatus,
            )
            if automation.status is AutomationStatus.DISABLED:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={
                        "error": "automation_disabled",
                        "message": (
                            "Cannot run a disabled automation. "
                            "Enable it first."
                        ),
                    },
                )

            idempotency_key = (
                payload.idempotency_key
                or f"manual:{uuid.uuid4()}"
            )

            run_repo = SqlRunRepository(sess)
            queue = SqliteDurableQueue(sess)
            run = await create_run(
                automation_id=automation.id,
                workflow_version=automation.workflow_version,
                trigger_kind="manual",
                idempotency_key=idempotency_key,
                now_iso=now_iso,
                run_repo=run_repo,
                queue=queue,
                project_id=automation.project_id,
                input_payload=payload.input_payload or {},
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return _to_response(run)


@router.get(
    "/{run_id}",
    response_model=RunResponse,
    summary="Get a run",
)
async def get_run_endpoint(
    run_id: str,
    db: DatabaseConfig = Depends(get_db_config),
) -> RunResponse:
    """Fetch one run by ID."""
    async with db.session_factory() as sess:
        try:
            repo = SqlRunRepository(sess)
            run = await repo.get(run_id)
        except Exception as exc:
            raise _http_from_error(exc) from exc

    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "error": "not_found",
                "message": f"Run {run_id!r} not found.",
            },
        )
    return _to_response(run)


@router.post(
    "/{run_id}/cancel",
    response_model=RunResponse,
    summary="Cancel a run",
)
async def cancel_run_endpoint(
    run_id: str,
    payload: CancelRunRequest,
    db: DatabaseConfig = Depends(get_db_config),
) -> RunResponse:
    """Cancel a non-terminal run.

    The response carries the cancelled run so the caller can
    render the new status immediately. Cancellation is
    cooperative -- a step that is currently executing completes
    first, and the CANCELLED status is observed before the next
    step.
    """
    now_iso = to_iso(SystemClock().now())

    async with db.session_factory() as sess:
        try:
            run = await cancel_run(
                session=sess,
                run_id=run_id,
                reason=payload.reason,
                actor=payload.actor,
                now_iso=now_iso,
            )
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return _to_response(run)


__all__ = ["router"]
