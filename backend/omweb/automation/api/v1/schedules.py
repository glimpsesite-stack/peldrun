# backend/omweb/automation/api/v1/schedules.py

"""HTTP endpoints for the schedule lifecycle.

Mounted under ``/api/automation/v1/schedules``:

    GET    /                       list schedules for an automation
    POST   /                       create a schedule
    GET    /{schedule_id}          fetch one schedule
    PATCH  /{schedule_id}          patch a schedule's config
    POST   /{schedule_id}/pause    pause
    POST   /{schedule_id}/resume   resume
    DELETE /{schedule_id}          hard delete
    POST   /{schedule_id}/preview  preview next N fire times

The ``preview`` endpoint is the "cron playground" the operator
needs before saving: it accepts a stored schedule's ID and
returns the next N times it would fire, in UTC.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    status,
)
from pydantic import BaseModel, ConfigDict, Field

from omweb.automation.adapters.persistence.repositories.schedule_repo import (
    Schedule,
    SqlScheduleRepository,
)
from omweb.automation.adapters.scheduler.sqlite_scheduler import (
    SqliteScheduler,
)
from omweb.automation.api.v1.deps import get_db_config
from omweb.automation.application.schedules.create import (
    create_schedule,
    pause_schedule,
    resume_schedule,
)
from omweb.automation.shared.clock import SystemClock, to_iso
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import (
    ConcurrencyError,
    NotFoundError,
    ValidationError,
)


router = APIRouter(tags=["schedules"])


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class TriggerPayload(BaseModel):
    """Body shape for ``POST /`` -- one trigger dict."""

    model_config = ConfigDict(extra="allow")

    type: Literal["schedule"] = "schedule"
    kind: Literal["cron", "interval", "one_time"] = "cron"
    expression: str | None = None
    timezone: str = "UTC"
    interval_seconds: int | None = Field(default=None, ge=1)
    one_shot_at: str | None = None
    misfire_policy: Literal["skip", "run_once", "catch_up"] = "skip"
    max_catch_up: int = Field(default=10, ge=1, le=100)


class CreateScheduleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    automation_id: str = Field(..., min_length=1, max_length=36)
    trigger: TriggerPayload


class PatchScheduleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expression: str | None = None
    timezone: str | None = None
    interval_seconds: int | None = Field(default=None, ge=1)
    one_shot_at: str | None = None
    misfire_policy: (
        Literal["skip", "run_once", "catch_up"] | None
    ) = None
    max_catch_up: int | None = Field(default=None, ge=1, le=100)


class ScheduleResponse(BaseModel):
    schedule_id: str
    automation_id: str
    kind: str
    timezone: str
    misfire_policy: str
    max_catch_up: int
    state: str
    next_fire_at: str | None
    last_fire_at: str | None
    claimed_at: str | None
    claimed_by: str | None
    cron_expression: str | None = None
    interval_seconds: int | None = None
    one_shot_at: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ScheduleListResponse(BaseModel):
    items: list[ScheduleResponse]
    count: int


class PreviewResponse(BaseModel):
    schedule_id: str
    next_fires: list[str]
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


def _to_response(s: Schedule) -> ScheduleResponse:
    return ScheduleResponse(
        schedule_id=s.schedule_id,
        automation_id=s.automation_id,
        kind=s.kind,
        timezone=s.timezone,
        misfire_policy=s.misfire_policy,
        max_catch_up=s.max_catch_up,
        state=s.state,
        next_fire_at=s.next_fire_at,
        last_fire_at=s.last_fire_at,
        claimed_at=s.claimed_at,
        claimed_by=s.claimed_by,
        cron_expression=s.cron_expression,
        interval_seconds=s.interval_seconds,
        one_shot_at=s.one_shot_at,
        metadata=dict(s.metadata or {}),
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=ScheduleListResponse,
    summary="List schedules",
)
async def list_schedules_endpoint(
    automation_id: Annotated[str, Query(min_length=1)],
    db: DatabaseConfig = Depends(get_db_config),
    state_filter: Annotated[
        Literal[
            "pending", "paused", "claimed", "completed", "all"
        ],
        Query(alias="state"),
    ] = "all",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> ScheduleListResponse:
    """Return schedules for one automation, newest first."""
    usecase_state = (
        None if state_filter == "all" else state_filter
    )
    async with db.session_factory() as sess:
        try:
            repo = SqlScheduleRepository(sess)
            items = await repo.list_by_automation(
                automation_id,
                state=usecase_state,
                limit=limit,
            )
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return ScheduleListResponse(
        items=[_to_response(s) for s in items],
        count=len(items),
    )


@router.post(
    "",
    response_model=ScheduleResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a schedule",
)
async def create_schedule_endpoint(
    payload: CreateScheduleRequest,
    db: DatabaseConfig = Depends(get_db_config),
) -> ScheduleResponse:
    """Create a new schedule and compute its first ``next_fire_at``.

    A malformed cron expression or unknown timezone surfaces as
    400 with the scheduler's error message -- the half-created
    row is deleted before the error is returned, so the operator
    can retry without orphaned data.
    """
    now_iso = to_iso(SystemClock().now())
    trigger_dict = payload.trigger.model_dump(exclude_none=True)
    async with db.session_factory() as sess:
        try:
            schedule = await create_schedule(
                session=sess,
                automation_id=payload.automation_id,
                trigger=trigger_dict,
                now_iso=now_iso,
            )
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return _to_response(schedule)


@router.get(
    "/{schedule_id}",
    response_model=ScheduleResponse,
    summary="Get a schedule",
)
async def get_schedule_endpoint(
    schedule_id: str,
    db: DatabaseConfig = Depends(get_db_config),
) -> ScheduleResponse:
    """Fetch one schedule by ID."""
    async with db.session_factory() as sess:
        try:
            repo = SqlScheduleRepository(sess)
            schedule = await repo.get(schedule_id)
        except Exception as exc:
            raise _http_from_error(exc) from exc

    if schedule is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "error": "not_found",
                "message": f"Schedule {schedule_id!r} not found.",
            },
        )
    return _to_response(schedule)


@router.patch(
    "/{schedule_id}",
    response_model=ScheduleResponse,
    summary="Patch a schedule",
)
async def patch_schedule_endpoint(
    schedule_id: str,
    payload: PatchScheduleRequest,
    db: DatabaseConfig = Depends(get_db_config),
) -> ScheduleResponse:
    """Patch a subset of a schedule's config and recompute next_fire_at.

    Any change to the fire schedule itself (expression,
    interval, one-shot time, timezone) triggers a
    recompute -- leaving the old ``next_fire_at`` in place after
    changing the cron would fire at the wrong time.
    """
    now_iso = to_iso(SystemClock().now())
    async with db.session_factory() as sess:
        try:
            repo = SqlScheduleRepository(sess)
            existing = await repo.get(schedule_id)
            if existing is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={
                        "error": "not_found",
                        "message": (
                            f"Schedule {schedule_id!r} not found."
                        ),
                    },
                )

            needs_recompute = any(
                v is not None
                for v in (
                    payload.expression,
                    payload.timezone,
                    payload.interval_seconds,
                    payload.one_shot_at,
                )
            )

            updated = await repo.update_config(
                schedule_id,
                misfire_policy=payload.misfire_policy,
                max_catch_up=payload.max_catch_up,
                cron_expression=payload.expression,
                interval_seconds=payload.interval_seconds,
                one_shot_at=payload.one_shot_at,
                timezone_name=payload.timezone,
                now_iso=now_iso,
            )

            if needs_recompute:
                scheduler = SqliteScheduler(sess)
                next_fire = await scheduler.compute_next_fire(
                    schedule_id, after_iso=now_iso
                )
                await repo.set_next_fire_at(
                    schedule_id,
                    next_fire_at=next_fire,
                    now_iso=now_iso,
                )
                refreshed = await repo.get(schedule_id)
                if refreshed is not None:
                    updated = refreshed
        except HTTPException:
            raise
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return _to_response(updated)


@router.post(
    "/{schedule_id}/pause",
    response_model=ScheduleResponse,
    summary="Pause a schedule",
)
async def pause_schedule_endpoint(
    schedule_id: str,
    db: DatabaseConfig = Depends(get_db_config),
) -> ScheduleResponse:
    """Transition ``pending -> paused``."""
    now_iso = to_iso(SystemClock().now())
    async with db.session_factory() as sess:
        try:
            schedule = await pause_schedule(
                session=sess,
                schedule_id=schedule_id,
                now_iso=now_iso,
            )
        except Exception as exc:
            raise _http_from_error(exc) from exc
    return _to_response(schedule)


@router.post(
    "/{schedule_id}/resume",
    response_model=ScheduleResponse,
    summary="Resume a paused schedule",
)
async def resume_schedule_endpoint(
    schedule_id: str,
    db: DatabaseConfig = Depends(get_db_config),
) -> ScheduleResponse:
    """Transition ``paused -> pending``, recomputing next_fire_at."""
    now_iso = to_iso(SystemClock().now())
    async with db.session_factory() as sess:
        try:
            schedule = await resume_schedule(
                session=sess,
                schedule_id=schedule_id,
                now_iso=now_iso,
            )
        except Exception as exc:
            raise _http_from_error(exc) from exc
    return _to_response(schedule)


@router.delete(
    "/{schedule_id}",
    status_code=status.HTTP_200_OK,
    summary="Delete a schedule",
)
async def delete_schedule_endpoint(
    schedule_id: str,
    db: DatabaseConfig = Depends(get_db_config),
) -> dict[str, Any]:
    """Hard-delete a schedule row (idempotent)."""
    async with db.session_factory() as sess:
        try:
            repo = SqlScheduleRepository(sess)
            removed = await repo.delete(schedule_id)
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return {
        "schedule_id": schedule_id,
        "deleted": removed,
    }


@router.post(
    "/{schedule_id}/preview",
    response_model=PreviewResponse,
    summary="Preview next fires",
)
async def preview_schedule_endpoint(
    schedule_id: str,
    db: DatabaseConfig = Depends(get_db_config),
    count: Annotated[int, Query(ge=1, le=20)] = 5,
) -> PreviewResponse:
    """Return the next N fire times (UTC, ascending)."""
    async with db.session_factory() as sess:
        try:
            repo = SqlScheduleRepository(sess)
            schedule = await repo.get(schedule_id)
            if schedule is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={
                        "error": "not_found",
                        "message": (
                            f"Schedule {schedule_id!r} not found."
                        ),
                    },
                )
            scheduler = SqliteScheduler(sess)
            fires = await scheduler.preview_next_fires(
                schedule_id, count=count
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return PreviewResponse(
        schedule_id=schedule_id,
        next_fires=fires,
        count=len(fires),
    )


__all__ = ["router"]
