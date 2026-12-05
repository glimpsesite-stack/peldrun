# backend/omweb/automation/api/v1/approvals.py

"""HTTP endpoints for the approvals subsystem.

Three endpoints, all mounted under
``/api/automation/v1/approvals`` (auto-registered by
``api/v1/router.py`` once this module exists):

    GET    /                            list approvals
    GET    /{approval_id}               fetch one approval
    POST   /{approval_id}/decision      approve or deny, then
                                        resume the run

Design invariants
-----------------

* **POST decision is atomic per run.** The decision and the run
  transition happen in the SAME session (see
  ``application/runs/resume.py`` for the exact commit ordering).
  If any step fails, the whole decision is rolled back by the
  session's ``__aexit__`` -- no half-decided approvals.

* **The run status is authoritative, not the approval.**

  ``ApprovalPort.decide_approval`` transitions the approval row.
  ``resume_run_after_approval`` transitions the run. Both must
  succeed for the caller to consider the decision complete. The
  response reports both, so the UI can immediately reflect the
  new run state without a second round-trip.

* **Error mapping uses ``AutomationError.status_code``.**

  Unlike the connections API (which has to map supervisor
  errors), the approvals API only sees ``AutomationError``
  subclasses. ``_http_from_error`` maps them via the base
  class's ``status_code`` attribute, so a new
  ``AutomationError`` subclass (e.g. ``NotFoundError``) gets the
  correct HTTP status without a code change here.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field

from omweb.automation.adapters.persistence.repositories.approval_repo import (
    SqlApprovalRepository,
)
from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.adapters.queue.sqlite_queue import (
    SqliteDurableQueue,
)
from omweb.automation.api.v1.deps import get_db_config
from omweb.automation.application.approvals.get import (
    get_approval as get_approval_usecase,
)
from omweb.automation.application.approvals.list import (
    list_approvals as list_approvals_usecase,
)
from omweb.automation.application.runs.resume import (
    resume_run_after_approval,
)
from omweb.automation.ports.approval import Approval
from omweb.automation.shared.clock import SystemClock, to_iso
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import (
    AutomationError,
    NotFoundError,
    ValidationError,
)


router = APIRouter(tags=["approvals"])


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class ApprovalResponse(BaseModel):
    """Read-side view of an ``approvals`` row."""

    approval_id: str
    decision_id: str
    run_id: str
    automation_id: str
    action_type: str
    action_ref: str | None
    payload: dict[str, Any]
    status: str
    requested_at: str
    expires_at: str
    decided_at: str | None
    decided_by: str | None
    reason: str | None


class ApprovalListResponse(BaseModel):
    """Body for ``GET /``."""

    items: list[ApprovalResponse]
    count: int


class DecideApprovalRequest(BaseModel):
    """Body for ``POST /{id}/decision``."""

    model_config = ConfigDict(extra="forbid")

    approved: bool
    decided_by: str = Field(..., min_length=1, max_length=200)
    reason: str | None = Field(default=None, max_length=2000)


class DecideApprovalResponse(BaseModel):
    """Body for ``POST /{id}/decision``."""

    approval: ApprovalResponse
    run_id: str
    # ``running`` on approve, ``failed`` on deny. The run may
    # transition further (``succeeded`` / retried) once the
    # worker picks it up -- this field reflects the state at
    # response time.
    run_status: str
    # ``True`` when the run was enqueued for worker pickup;
    # ``False`` on denial (no queue item is created).
    resumed: bool


# ---------------------------------------------------------------------------
# Error mapping
# ---------------------------------------------------------------------------


def _http_from_error(exc: Exception) -> HTTPException:
    """Translate an ``AutomationError`` subclass into an HTTP error.

    Uses the base class's ``status_code`` attribute directly, so
    ``ValidationError`` -> 400, ``NotFoundError`` -> 404,
    ``ConcurrencyError`` -> 409, etc., without per-class
    branches. Unknown exceptions become 500 with a generic code.
    """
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
        detail={
            "error": "internal_error",
            "message": str(exc),
        },
    )


# ---------------------------------------------------------------------------
# Response conversion
# ---------------------------------------------------------------------------


def _to_approval_response(a: Approval) -> ApprovalResponse:
    return ApprovalResponse(
        approval_id=a.approval_id,
        decision_id=a.decision_id,
        run_id=a.run_id,
        automation_id=a.automation_id,
        action_type=a.action_type,
        action_ref=a.action_ref,
        payload=dict(a.payload or {}),
        status=a.status,
        requested_at=a.requested_at,
        expires_at=a.expires_at,
        decided_at=a.decided_at,
        decided_by=a.decided_by,
        reason=a.reason,
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=ApprovalListResponse,
    summary="List approvals",
)
async def list_approvals_endpoint(
    db: DatabaseConfig = Depends(get_db_config),
    status_filter: Annotated[
        Literal["pending", "approved", "denied", "expired", "all"],
        Query(alias="status"),
    ] = "pending",
    run_id: Annotated[str | None, Query()] = None,
    automation_id: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> ApprovalListResponse:
    """Return approvals matching the supplied filters.

    ``status=all`` returns every status; the default
    (``status=pending``) surfaces only actionable approvals.
    Soft-deleted approvals are not a concept -- approvals are
    append-only and terminated by their status field.

    The ``denied`` value is what the DB stores (not
    ``rejected``); see ``application/approvals/list.py`` for the
    Phase 12 reconciliation note.
    """
    usecase_status = (
        None if status_filter == "all" else status_filter
    )
    async with db.session_factory() as sess:
        try:
            repo = SqlApprovalRepository(sess)
            items = await list_approvals_usecase(
                approval_port=repo,
                status=usecase_status,
                run_id=run_id,
                automation_id=automation_id,
                limit=limit,
            )
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return ApprovalListResponse(
        items=[_to_approval_response(a) for a in items],
        count=len(items),
    )


@router.get(
    "/{approval_id}",
    response_model=ApprovalResponse,
    summary="Get an approval",
)
async def get_approval_endpoint(
    approval_id: str,
    db: DatabaseConfig = Depends(get_db_config),
) -> ApprovalResponse:
    """Fetch one approval by ID.

    Returns 404 when the approval does not exist.
    """
    async with db.session_factory() as sess:
        try:
            repo = SqlApprovalRepository(sess)
            approval = await get_approval_usecase(
                approval_port=repo,
                approval_id=approval_id,
            )
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return _to_approval_response(approval)


@router.post(
    "/{approval_id}/decision",
    response_model=DecideApprovalResponse,
    summary="Decide an approval",
)
async def decide_approval_endpoint(
    approval_id: str,
    payload: DecideApprovalRequest,
    db: DatabaseConfig = Depends(get_db_config),
) -> DecideApprovalResponse:
    """Approve or deny a pending approval, then resume the run.

    On approval, the run is re-enqueued and the worker resumes
    execution. On denial, the run transitions to FAILED with
    ``error.code = "approval_denied"`` and no queue item is
    created.

    The decision and the run transition are atomic per session.
    If any step fails, the whole decision is rolled back.

    Errors:

      * 400 -- approval no longer pending, run not in
        WAITING_APPROVAL, missing ``approval_id`` on the run.
      * 404 -- approval does not exist.
      * 409 -- run status was advanced concurrently (rare).
    """
    now_iso = to_iso(SystemClock().now())

    async with db.session_factory() as sess:
        try:
            approval_repo = SqlApprovalRepository(sess)
            run_repo = SqlRunRepository(sess)
            queue = SqliteDurableQueue(sess)

            # Pre-check: approval must exist and be pending. This
            # produces a clean 404 / 400 before we touch the run,
            # so the error message names the approval (not the
            # run) -- which is what the operator clicked on.
            existing = await approval_repo.get(approval_id)
            if existing is None:
                raise NotFoundError(
                    f"Approval {approval_id} not found.",
                    extra={"approval_id": approval_id},
                )
            if existing.status != "pending":
                raise ValidationError(
                    f"Approval {approval_id} is no longer pending "
                    f"(current status: {existing.status}).",
                    extra={
                        "approval_id": approval_id,
                        "status": existing.status,
                    },
                )

            run = await resume_run_after_approval(
                run_repo=run_repo,
                approval_port=approval_repo,
                queue=queue,
                run_id=existing.run_id,
                approved=payload.approved,
                decided_by=payload.decided_by,
                reason=payload.reason,
                now_iso=now_iso,
            )

            # Re-fetch the approval to reflect its post-decision
            # status. ``SqlApprovalRepository.get`` uses
            # ``populate_existing=True``, so this sees the fresh
            # committed value even under expire_on_commit=False.
            updated = await approval_repo.get(approval_id)
            if updated is None:  # defensive -- should never happen
                raise RuntimeError(
                    f"Approval {approval_id} vanished after "
                    f"decision -- database corruption?"
                )
        except HTTPException:
            raise
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return DecideApprovalResponse(
        approval=_to_approval_response(updated),
        run_id=run.id,
        run_status=run.status.value,
        resumed=payload.approved,
    )


__all__ = ["router"]
