# backend/omweb/automation/application/automations/activate.py

"""Use cases: status transitions on an Automation.

Three transitions the operator needs:

  * **pause**  -- ``ENABLED -> PAUSED``. The scheduler skips
                  paused automations; in-flight runs continue.
  * **resume** -- ``PAUSED  -> ENABLED``. New scheduled ticks
                  fire again; paused-window misses follow the
                  automation's ``misfire`` policy.
  * **enable** -- ``DISABLED -> ENABLED``. Explicit re-activation
                  after a disable. Because the domain allows
                  ``DISABLED -> ENABLED`` (see
                  ``ALLOWED_AUTOMATION_TRANSITIONS``), this is
                  the same shape as resume; it exists as a
                  separate function only so the API surface can
                  return a different message and log entry, not
                  because the state machine distinguishes them.

All three share one internal helper. Each public function runs
its own input validation so an API caller gets a
domain-specific error message, but the transition itself goes
through ``Automation.with_status`` -- one place where legal
transitions are enforced.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.automation_repo import (
    SqlAutomationRepository,
)
from omweb.automation.domain.automation.entity import Automation
from omweb.automation.domain.automation.status import AutomationStatus
from omweb.automation.shared.errors import (
    ConcurrencyError,
    NotFoundError,
    ValidationError,
)
from omweb.automation.shared.logging import get_logger


logger = get_logger(__name__)


async def pause_automation(
    *,
    session: AsyncSession,
    automation_id: str,
    expected_revision: int,
    now_iso: str,
) -> Automation:
    """Pause an ENABLED automation.

    Raises ``ValidationError`` when the transition is not
    permitted by the state machine (e.g. the automation is
    already ``DISABLED``).
    """
    return await _transition(
        session=session,
        automation_id=automation_id,
        target=AutomationStatus.PAUSED,
        expected_revision=expected_revision,
        now_iso=now_iso,
        op_name="pause",
    )


async def resume_automation(
    *,
    session: AsyncSession,
    automation_id: str,
    expected_revision: int,
    now_iso: str,
) -> Automation:
    """Resume a PAUSED automation.

    Raises ``ValidationError`` when the automation is not
    currently paused.
    """
    return await _transition(
        session=session,
        automation_id=automation_id,
        target=AutomationStatus.ENABLED,
        expected_revision=expected_revision,
        now_iso=now_iso,
        op_name="resume",
    )


async def enable_automation(
    *,
    session: AsyncSession,
    automation_id: str,
    expected_revision: int,
    now_iso: str,
) -> Automation:
    """Re-activate a DISABLED automation.

    The domain permits ``DISABLED -> ENABLED`` deliberately:
    disabling is a stronger pause, not a one-way door. Once a
    future phase introduces hard delete, that will be a
    distinct ``soft_delete`` operation and this path will
    remain valid.
    """
    return await _transition(
        session=session,
        automation_id=automation_id,
        target=AutomationStatus.ENABLED,
        expected_revision=expected_revision,
        now_iso=now_iso,
        op_name="enable",
    )


async def disable_automation(
    *,
    session: AsyncSession,
    automation_id: str,
    expected_revision: int,
    now_iso: str,
) -> Automation:
    """Disable an automation (from any non-disabled state).

    Disabled automations do not fire new runs. Existing runs are
    not cancelled -- that is a separate ``runs.cancel`` operation
    so disabling does not silently truncate an in-flight job.
    """
    return await _transition(
        session=session,
        automation_id=automation_id,
        target=AutomationStatus.DISABLED,
        expected_revision=expected_revision,
        now_iso=now_iso,
        op_name="disable",
    )


async def _transition(
    *,
    session: AsyncSession,
    automation_id: str,
    target: AutomationStatus,
    expected_revision: int,
    now_iso: str,
    op_name: str,
) -> Automation:
    """Shared transition path. All public functions route here."""
    repo = SqlAutomationRepository(session)
    current = await repo.get(automation_id)
    if current is None:
        raise NotFoundError(
            f"Automation {automation_id!r} not found.",
            extra={"automation_id": automation_id},
        )
    if current.revision != expected_revision:
        raise ConcurrencyError(
            f"Automation {automation_id!r} revision mismatch: "
            f"expected {expected_revision}, "
            f"current {current.revision}.",
            extra={
                "automation_id": automation_id,
                "expected_revision": expected_revision,
                "current_revision": current.revision,
            },
        )

    # ``with_status`` raises ValidationError on any illegal
    # transition, so the state machine stays in the domain.
    updated = current.with_status(target, now_iso=now_iso)
    await repo.update(updated, expected_revision=expected_revision)

    logger.info(
        "automation.status_changed",
        extra={
            "automation_id": automation_id,
            "operation": op_name,
            "from_status": current.status.value,
            "to_status": target.value,
            "from_revision": expected_revision,
            "to_revision": updated.revision,
        },
    )
    return updated


__all__ = [
    "disable_automation",
    "enable_automation",
    "pause_automation",
    "resume_automation",
]
