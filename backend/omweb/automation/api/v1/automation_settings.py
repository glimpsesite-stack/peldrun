# backend/omweb/automation/api/v1/automation_settings.py

"""REST endpoints for the automation settings page.

Mounted at ``/api/automation/v1/automation-settings``.
Two endpoints:

  * ``GET    /`` — return the current effective settings.
  * ``PATCH  /`` — merge partial updates and persist.

Settings are re-read by workers on the NEXT restart. A running
worker keeps its construction-time values; changing
``run_lease_duration_seconds`` at runtime would corrupt lease
invariants mid-flight.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from omweb.automation.application.settings.automation_settings import (
    AutomationSettings,
    get_automation_settings_store,
)


router = APIRouter()


class AutomationSettingsResponse(BaseModel):
    inbox_batch_size: int
    inbox_worker_idle_sleep_seconds: float
    inbox_retry_after_seconds: int
    run_lease_duration_seconds: int
    run_recover_interval_seconds: int
    run_idle_sleep_seconds: float
    outbox_lease_duration_seconds: int
    connector_poll_interval_seconds: float
    case_human_sla_hours: int
    case_default_status: str
    case_auto_archive_enabled: bool
    case_auto_archive_after_hours: int


class AutomationSettingsPatch(BaseModel):
    inbox_batch_size: int | None = Field(None, ge=1, le=100)
    inbox_worker_idle_sleep_seconds: float | None = Field(
        None, ge=0.1, le=10.0
    )
    inbox_retry_after_seconds: int | None = Field(
        None, ge=1, le=600
    )
    run_lease_duration_seconds: int | None = Field(
        None, ge=30, le=3600
    )
    run_recover_interval_seconds: int | None = Field(
        None, ge=5, le=600
    )
    run_idle_sleep_seconds: float | None = Field(
        None, ge=0.1, le=10.0
    )
    outbox_lease_duration_seconds: int | None = Field(
        None, ge=30, le=3600
    )
    connector_poll_interval_seconds: float | None = Field(
        None, ge=1.0, le=60.0
    )
    case_human_sla_hours: int | None = Field(
        None, ge=1, le=168
    )
    case_default_status: str | None = Field(
        None, pattern="^(open|waiting_customer)$"
    )
    case_auto_archive_enabled: bool | None = None
    case_auto_archive_after_hours: int | None = Field(
        None, ge=1, le=720
    )


def _to_response(s: AutomationSettings) -> AutomationSettingsResponse:
    return AutomationSettingsResponse(
        inbox_batch_size=s.inbox_batch_size,
        inbox_worker_idle_sleep_seconds=(
            s.inbox_worker_idle_sleep_seconds
        ),
        inbox_retry_after_seconds=s.inbox_retry_after_seconds,
        run_lease_duration_seconds=s.run_lease_duration_seconds,
        run_recover_interval_seconds=(
            s.run_recover_interval_seconds
        ),
        run_idle_sleep_seconds=s.run_idle_sleep_seconds,
        outbox_lease_duration_seconds=(
            s.outbox_lease_duration_seconds
        ),
        connector_poll_interval_seconds=(
            s.connector_poll_interval_seconds
        ),
        case_human_sla_hours=s.case_human_sla_hours,
        case_default_status=s.case_default_status,
        case_auto_archive_enabled=s.case_auto_archive_enabled,
        case_auto_archive_after_hours=(
            s.case_auto_archive_after_hours
        ),
    )


@router.get("", response_model=AutomationSettingsResponse)
async def get_settings() -> AutomationSettingsResponse:
    try:
        store = get_automation_settings_store()
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "error": "settings_not_initialized",
                "message": str(exc),
            },
        ) from exc
    return _to_response(store.load())


@router.patch("", response_model=AutomationSettingsResponse)
async def patch_settings(
    payload: AutomationSettingsPatch,
) -> AutomationSettingsResponse:
    try:
        store = get_automation_settings_store()
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "error": "settings_not_initialized",
                "message": str(exc),
            },
        ) from exc

    updates: dict[str, Any] = payload.model_dump(
        exclude_unset=True
    )
    if not updates:
        return _to_response(store.load())

    saved = await store.save(updates)
    return _to_response(saved)


__all__ = ["router"]
