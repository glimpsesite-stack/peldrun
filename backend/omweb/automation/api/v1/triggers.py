# backend/omweb/automation/api/v1/triggers.py

"""HTTP endpoints for reading and validating automation triggers.

Mounted under ``/api/automation/v1/triggers``:

    GET  /by-automation/{automation_id}   list parsed triggers
    POST /validate                        validate a raw trigger

The "triggers" concept is stored as JSON inside the
``automations.triggers_json`` column -- there is no separate
table. This module parses that JSON into typed entities via
``domain/triggers/parser`` and exposes them to the UI as a
uniform list.

Validation is a first-class endpoint because the frontend needs
to show errors inline while the operator is editing a trigger
dict. ``parse_trigger`` is the SAME function ``create_schedule``
uses, so "the API accepted the trigger but the schedule failed"
cannot happen for shape errors.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from omweb.automation.adapters.persistence.repositories.automation_repo import (
    SqlAutomationRepository,
)
from omweb.automation.api.v1.deps import get_db_config
from omweb.automation.domain.triggers.base import BaseTrigger
from omweb.automation.domain.triggers.parser import (
    parse_trigger,
    parse_triggers,
)
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import ValidationError


router = APIRouter(tags=["triggers"])


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class TriggerResponse(BaseModel):
    """One parsed trigger as returned by the API."""

    type: str
    raw: dict[str, Any]


class TriggerListResponse(BaseModel):
    automation_id: str
    items: list[TriggerResponse]
    count: int


class ValidateTriggerRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: str = Field(..., min_length=1, max_length=30)


class ValidateTriggerResponse(BaseModel):
    valid: bool
    parsed: dict[str, Any] | None = None
    error: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _to_trigger_response(t: BaseTrigger) -> TriggerResponse:
    return TriggerResponse(type=t.type, raw=t.to_dict())


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get(
    "/by-automation/{automation_id}",
    response_model=TriggerListResponse,
    summary="List parsed triggers for an automation",
)
async def list_triggers_endpoint(
    automation_id: str,
    db: DatabaseConfig = Depends(get_db_config),
) -> TriggerListResponse:
    """Return every trigger on the automation as a parsed entity.

    Uses the SAME parser as ``create_schedule`` so a trigger
    that shows here is guaranteed valid input for the schedule
    pipeline. A malformed trigger stored in the DB (e.g. from an
    old version of the schema) surfaces here as a 500 with the
    exact failure -- the operator sees which trigger needs to be
    fixed.
    """
    async with db.session_factory() as sess:
        try:
            repo = SqlAutomationRepository(sess)
            automation = await repo.get(automation_id)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail={
                    "error": "internal_error",
                    "message": str(exc),
                },
            ) from exc

    if automation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "error": "not_found",
                "message": f"Automation {automation_id!r} not found.",
            },
        )

    try:
        parsed = parse_triggers(list(automation.triggers))
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "error": "invalid_stored_trigger",
                "message": (
                    "A trigger stored on this automation is "
                    f"invalid: {exc}"
                ),
                "extra": exc.extra or {},
            },
        ) from exc

    return TriggerListResponse(
        automation_id=automation_id,
        items=[_to_trigger_response(t) for t in parsed],
        count=len(parsed),
    )


@router.post(
    "/validate",
    response_model=ValidateTriggerResponse,
    summary="Validate a trigger payload",
)
async def validate_trigger_endpoint(
    payload: ValidateTriggerRequest,
) -> ValidateTriggerResponse:
    """Parse a raw trigger dict and report success or the failure.

    Always returns 200. ``valid=False`` carries the ``error``
    payload the UI shows inline; no round-trip through
    ``ValidationError`` to HTTP 400 is needed because the caller
    is a form, not a persisted resource.
    """
    raw = payload.model_dump()
    try:
        parsed = parse_trigger(raw)
    except ValidationError as exc:
        return ValidateTriggerResponse(
            valid=False,
            parsed=None,
            error={
                "code": exc.code,
                "message": str(exc),
                "extra": exc.extra or {},
            },
        )
    except TypeError as exc:
        return ValidateTriggerResponse(
            valid=False,
            parsed=None,
            error={
                "code": "type_error",
                "message": str(exc),
            },
        )
    return ValidateTriggerResponse(
        valid=True,
        parsed=parsed.to_dict(),
        error=None,
    )


__all__ = ["router"]
