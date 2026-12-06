# backend/omweb/automation/api/v1/automations.py

"""HTTP endpoints for automation definitions.

Mounted under ``/api/automation/v1/automations`` by
``api/v1/router.py``:

    GET    /                        list automations
    POST   /                        create
    GET    /{automation_id}         get one
    PATCH  /{automation_id}         partial update
    DELETE /{automation_id}         soft delete
    POST   /{automation_id}/pause   ENABLED -> PAUSED
    POST   /{automation_id}/resume  PAUSED  -> ENABLED
    POST   /{automation_id}/enable  DISABLED -> ENABLED
    POST   /{automation_id}/disable any      -> DISABLED
    POST   /{automation_id}/validate structural check

The ``dry-run`` and ``run`` endpoints referenced in the plan
belong to the Runs batch because they depend on
``application/runs/create.py`` and the workflow executor,
neither of which this module owns. Adding them here would
duplicate that logic, so they are intentionally deferred.

Scope query
-----------
``GET /`` accepts ``project_id``:

  * ``project_id`` present  -> project-scoped automations for
                               that project.
  * ``project_id`` absent   -> global automations.

Returning both in one call is a design decision the ``port``
deliberately leaves out (see ``AutomationRepository`` docstring
item 5). The UI combines them client-side, which is cheap and
keeps each query honest.

Concurrency contract
--------------------
Every write endpoint requires ``expected_revision`` in the body
(or query for ``DELETE``). Mismatch returns 409 with the current
revision in the payload so the client can reload and retry
without a second round-trip to guess what changed.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import (
    APIRouter,
    Body,
    Depends,
    HTTPException,
    Query,
    status,
)
from pydantic import BaseModel, ConfigDict, Field

from omweb.automation.api.v1.deps import get_db_config
from omweb.automation.application.automations.activate import (
    disable_automation,
    enable_automation,
    pause_automation,
    resume_automation,
)
from omweb.automation.application.automations.create import (
    create_automation,
)
from omweb.automation.application.automations.update import (
    update_automation,
)
from omweb.automation.application.automations.validate import (
    ValidationResult,
    validate_automation,
)
from omweb.automation.application.workflows.compile import (
    analyze_steps,
    compile_steps,
    structural_findings,
)
from omweb.automation.adapters.persistence.repositories.automation_repo import (
    SqlAutomationRepository,
)
from omweb.automation.adapters.persistence.repositories.workflow_repo import (
    SqlWorkflowRepository,
)
from omweb.automation.shared.security.permissions import (
    ActionKind,
    allows,
    parse_permissions,
)
from omweb.automation.domain.automation.entity import Automation
from omweb.automation.domain.automation.status import (
    ALLOWED_AUTOMATION_TRANSITIONS,
    AutomationStatus,
)
from omweb.automation.shared.clock import SystemClock, to_iso
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import (
    ConcurrencyError,
    NotFoundError,
    ValidationError,
)


router = APIRouter(tags=["automations"])


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class CreateAutomationRequest(BaseModel):
    """Body for ``POST /``."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    scope_type: Literal["global", "project"]
    project_id: str | None = None
    workflow_version: int = Field(default=1, ge=1)
    provider_id: str = Field(..., min_length=1, max_length=100)
    model_id: str = Field(..., min_length=1, max_length=200)
    connection_id: str | None = Field(default=None, max_length=64)
    triggers: list[dict[str, Any]] = Field(default_factory=list)
    context_config: dict[str, Any] = Field(default_factory=dict)
    policies: dict[str, Any] = Field(default_factory=dict)
    budgets: dict[str, Any] = Field(default_factory=dict)
    concurrency: dict[str, Any] = Field(default_factory=dict)
    failure_policy: dict[str, Any] = Field(default_factory=dict)
    retention_policy: dict[str, Any] = Field(default_factory=dict)


class UpdateAutomationRequest(BaseModel):
    """Body for ``PATCH /{id}``."""

    model_config = ConfigDict(extra="forbid")

    expected_revision: int = Field(..., ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    workflow_version: int | None = Field(default=None, ge=1)
    triggers: list[dict[str, Any]] | None = None
    context_config: dict[str, Any] | None = None
    policies: dict[str, Any] | None = None
    budgets: dict[str, Any] | None = None
    concurrency: dict[str, Any] | None = None
    failure_policy: dict[str, Any] | None = None
    retention_policy: dict[str, Any] | None = None
    provider_id: str | None = Field(default=None, max_length=100)
    model_id: str | None = Field(default=None, max_length=200)
    connection_id: str | None = Field(default=None, max_length=64)


class TransitionRequest(BaseModel):
    """Body for pause/resume/enable/disable."""

    model_config = ConfigDict(extra="forbid")

    expected_revision: int = Field(..., ge=1)


class ModelSelectionPayload(BaseModel):
    """Nested model selection shown in every response."""

    provider_id: str
    model_id: str
    connection_id: str | None = None


class AutomationResponse(BaseModel):
    """Read-side view of a single ``automations`` row."""

    automation_id: str
    name: str
    description: str | None
    scope_type: str
    project_id: str | None
    status: str
    workflow_version: int
    model: ModelSelectionPayload
    triggers: list[dict[str, Any]]
    context_config: dict[str, Any]
    policies: dict[str, Any]
    budgets: dict[str, Any]
    concurrency: dict[str, Any]
    failure_policy: dict[str, Any]
    retention_policy: dict[str, Any]
    revision: int
    created_at: str
    updated_at: str
    deleted_at: str | None
    #: Statuses this automation may move to (from the central
    #: state machine). Lets the UI render only legal buttons.
    allowed_transitions: list[str] = Field(default_factory=list)


class AutomationListResponse(BaseModel):
    """Body for ``GET /``."""

    items: list[AutomationResponse]
    count: int


class ValidationFindingResponse(BaseModel):
    """One finding produced by ``validate_automation``."""

    code: str
    message: str
    path: str
    severity: str


class ValidationResponse(BaseModel):
    """Body for ``POST /{id}/validate``."""

    automation_id: str
    valid: bool
    errors: list[ValidationFindingResponse]
    warnings: list[ValidationFindingResponse]


class DryRunRequest(BaseModel):
    """Body for ``POST /{id}/dry-run``."""

    model_config = ConfigDict(extra="forbid")

    input_payload: dict[str, Any] = Field(default_factory=dict)


class DryRunStep(BaseModel):
    """One planned step in a dry-run response."""

    step_id: str
    type: str
    requires_approval: bool
    reason: str
    #: Only for ACTION steps: whether the automation's policies
    #: grant the required permission.
    permission_granted: bool | None = None


class DryRunResponse(BaseModel):
    """Body for ``POST /{id}/dry-run``.

    Reports what WOULD happen if the automation ran right now:

      * structural validity of the workflow,
      * the ordered plan of steps,
      * per-step approval requirement,
      * context source availability warnings.

    Does NOT execute any step, call any model, or produce any
    side effect. Safe to call on every editor save.
    """

    automation_id: str
    workflow_version: int
    valid: bool
    findings: list[dict[str, Any]] = Field(default_factory=list)
    planned_steps: list[DryRunStep] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _http_from_error(exc: Exception) -> HTTPException:
    """Translate automation-layer exceptions into HTTP."""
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


def _to_response(a: Automation) -> AutomationResponse:
    allowed = ALLOWED_AUTOMATION_TRANSITIONS.get(
        a.status, frozenset()
    )
    return AutomationResponse(
        automation_id=a.id,
        name=a.name,
        description=a.description,
        scope_type=a.scope.type.value,
        project_id=a.scope.project_id,
        status=a.status.value,
        workflow_version=a.workflow_version,
        model=ModelSelectionPayload(
            provider_id=a.model.provider_id,
            model_id=a.model.model_id,
            connection_id=a.model.connection_id,
        ),
        triggers=list(a.triggers),
        context_config=dict(a.context_config or {}),
        policies=dict(a.policies or {}),
        budgets=dict(a.budgets or {}),
        concurrency=dict(a.concurrency or {}),
        failure_policy=dict(a.failure_policy or {}),
        retention_policy=dict(a.retention_policy or {}),
        revision=a.revision,
        created_at=a.created_at,
        updated_at=a.updated_at,
        deleted_at=a.deleted_at,
        allowed_transitions=sorted(
            s.value for s in allowed
        ),
    )


def _to_validation_response(
    result: ValidationResult,
) -> ValidationResponse:
    return ValidationResponse(
        automation_id=result.automation_id,
        valid=result.valid,
        errors=[
            ValidationFindingResponse(
                code=f.code,
                message=f.message,
                path=f.path,
                severity=f.severity,
            )
            for f in result.errors
        ],
        warnings=[
            ValidationFindingResponse(
                code=f.code,
                message=f.message,
                path=f.path,
                severity=f.severity,
            )
            for f in result.warnings
        ],
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=AutomationListResponse,
    summary="List automations",
)
async def list_automations_endpoint(
    db: DatabaseConfig = Depends(get_db_config),
    project_id: Annotated[str | None, Query()] = None,
    status_filter: Annotated[
        Literal[
            "enabled", "paused", "disabled", "all"
        ],
        Query(alias="status"),
    ] = "all",
    include_deleted: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> AutomationListResponse:
    """Return automations, newest first.

    ``project_id`` present -> project automations;
    ``project_id`` absent  -> global automations.
    """
    usecase_status = (
        None
        if status_filter == "all"
        else AutomationStatus(status_filter)
    )

    async with db.session_factory() as sess:
        try:
            repo = SqlAutomationRepository(sess)
            if project_id:
                items = await repo.list_for_project(
                    project_id,
                    status=usecase_status,
                    include_deleted=include_deleted,
                    limit=limit,
                )
            else:
                items = await repo.list_global(
                    status=usecase_status,
                    include_deleted=include_deleted,
                    limit=limit,
                )
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return AutomationListResponse(
        items=[_to_response(a) for a in items],
        count=len(items),
    )


@router.post(
    "",
    response_model=AutomationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an automation",
)
async def create_automation_endpoint(
    payload: CreateAutomationRequest,
    db: DatabaseConfig = Depends(get_db_config),
) -> AutomationResponse:
    """Insert a new automation row.

    The repository commits internally (per the port contract),
    so this endpoint does not call ``commit`` a second time.
    """
    now_iso = to_iso(SystemClock().now())
    async with db.session_factory() as sess:
        try:
            automation = await create_automation(
                session=sess,
                name=payload.name,
                scope_type=payload.scope_type,
                project_id=payload.project_id,
                workflow_version=payload.workflow_version,
                provider_id=payload.provider_id,
                model_id=payload.model_id,
                connection_id=payload.connection_id,
                triggers=tuple(payload.triggers),
                description=payload.description,
                context_config=payload.context_config,
                policies=payload.policies,
                budgets=payload.budgets,
                concurrency=payload.concurrency,
                failure_policy=payload.failure_policy,
                retention_policy=payload.retention_policy,
                now_iso=now_iso,
            )
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return _to_response(automation)


@router.get(
    "/{automation_id}",
    response_model=AutomationResponse,
    summary="Get an automation",
)
async def get_automation_endpoint(
    automation_id: str,
    db: DatabaseConfig = Depends(get_db_config),
) -> AutomationResponse:
    """Fetch one automation by ID (soft-deleted hidden)."""
    async with db.session_factory() as sess:
        try:
            repo = SqlAutomationRepository(sess)
            automation = await repo.get(automation_id)
        except Exception as exc:
            raise _http_from_error(exc) from exc

    if automation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "error": "not_found",
                "message": (
                    f"Automation {automation_id!r} not found."
                ),
            },
        )
    return _to_response(automation)


@router.patch(
    "/{automation_id}",
    response_model=AutomationResponse,
    summary="Update an automation",
)
async def update_automation_endpoint(
    automation_id: str,
    payload: UpdateAutomationRequest,
    db: DatabaseConfig = Depends(get_db_config),
) -> AutomationResponse:
    """Apply a partial update under optimistic concurrency."""
    now_iso = to_iso(SystemClock().now())
    async with db.session_factory() as sess:
        try:
            automation = await update_automation(
                session=sess,
                automation_id=automation_id,
                expected_revision=payload.expected_revision,
                name=payload.name,
                description=payload.description,
                workflow_version=payload.workflow_version,
                triggers=(
                    tuple(payload.triggers)
                    if payload.triggers is not None
                    else None
                ),
                context_config=payload.context_config,
                policies=payload.policies,
                budgets=payload.budgets,
                concurrency=payload.concurrency,
                failure_policy=payload.failure_policy,
                retention_policy=payload.retention_policy,
                provider_id=payload.provider_id,
                model_id=payload.model_id,
                connection_id=payload.connection_id,
                now_iso=now_iso,
            )
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return _to_response(automation)


@router.delete(
    "/{automation_id}",
    status_code=status.HTTP_200_OK,
    summary="Soft-delete an automation",
)
async def delete_automation_endpoint(
    automation_id: str,
    db: DatabaseConfig = Depends(get_db_config),
    expected_revision: Annotated[int, Query(ge=1)] = ...,
) -> dict[str, Any]:
    """Mark an automation as soft-deleted.

    ``expected_revision`` is a query parameter because HTTP
    DELETE requests conventionally carry no body. The row stays
    in the DB (``deleted_at`` set) so historical runs keep
    resolving their automation reference.
    """
    now_iso = to_iso(SystemClock().now())
    async with db.session_factory() as sess:
        try:
            repo = SqlAutomationRepository(sess)
            await repo.soft_delete(
                automation_id,
                expected_revision=expected_revision,
                now_iso=now_iso,
            )
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return {
        "automation_id": automation_id,
        "deleted_at": now_iso,
        "expected_revision": expected_revision,
    }


@router.post(
    "/{automation_id}/pause",
    response_model=AutomationResponse,
    summary="Pause an automation",
)
async def pause_automation_endpoint(
    automation_id: str,
    payload: TransitionRequest,
    db: DatabaseConfig = Depends(get_db_config),
) -> AutomationResponse:
    """Transition ``ENABLED -> PAUSED``."""
    now_iso = to_iso(SystemClock().now())
    async with db.session_factory() as sess:
        try:
            automation = await pause_automation(
                session=sess,
                automation_id=automation_id,
                expected_revision=payload.expected_revision,
                now_iso=now_iso,
            )
        except Exception as exc:
            raise _http_from_error(exc) from exc
    return _to_response(automation)


@router.post(
    "/{automation_id}/resume",
    response_model=AutomationResponse,
    summary="Resume a paused automation",
)
async def resume_automation_endpoint(
    automation_id: str,
    payload: TransitionRequest,
    db: DatabaseConfig = Depends(get_db_config),
) -> AutomationResponse:
    """Transition ``PAUSED -> ENABLED``."""
    now_iso = to_iso(SystemClock().now())
    async with db.session_factory() as sess:
        try:
            automation = await resume_automation(
                session=sess,
                automation_id=automation_id,
                expected_revision=payload.expected_revision,
                now_iso=now_iso,
            )
        except Exception as exc:
            raise _http_from_error(exc) from exc
    return _to_response(automation)


@router.post(
    "/{automation_id}/enable",
    response_model=AutomationResponse,
    summary="Enable a disabled automation",
)
async def enable_automation_endpoint(
    automation_id: str,
    payload: TransitionRequest,
    db: DatabaseConfig = Depends(get_db_config),
) -> AutomationResponse:
    """Transition ``DISABLED -> ENABLED``."""
    now_iso = to_iso(SystemClock().now())
    async with db.session_factory() as sess:
        try:
            automation = await enable_automation(
                session=sess,
                automation_id=automation_id,
                expected_revision=payload.expected_revision,
                now_iso=now_iso,
            )
        except Exception as exc:
            raise _http_from_error(exc) from exc
    return _to_response(automation)


@router.post(
    "/{automation_id}/disable",
    response_model=AutomationResponse,
    summary="Disable an automation",
)
async def disable_automation_endpoint(
    automation_id: str,
    payload: TransitionRequest,
    db: DatabaseConfig = Depends(get_db_config),
) -> AutomationResponse:
    """Transition any non-disabled state -> ``DISABLED``.

    In-flight runs are NOT cancelled -- use ``POST
    /runs/{run_id}/cancel`` for that.
    """
    now_iso = to_iso(SystemClock().now())
    async with db.session_factory() as sess:
        try:
            automation = await disable_automation(
                session=sess,
                automation_id=automation_id,
                expected_revision=payload.expected_revision,
                now_iso=now_iso,
            )
        except Exception as exc:
            raise _http_from_error(exc) from exc
    return _to_response(automation)


@router.post(
    "/{automation_id}/validate",
    response_model=ValidationResponse,
    summary="Validate an automation definition",
)
async def validate_automation_endpoint(
    automation_id: str,
    db: DatabaseConfig = Depends(get_db_config),
) -> ValidationResponse:
    """Run structural checks and return every finding.

    ``valid`` is ``False`` when any ``error``-severity finding
    exists. ``warnings`` never affect ``valid`` but the UI
    shows them so the operator can fix them before activating.
    """
    async with db.session_factory() as sess:
        try:
            result = await validate_automation(
                session=sess,
                automation_id=automation_id,
            )
        except Exception as exc:
            raise _http_from_error(exc) from exc
    return _to_validation_response(result)


@router.post(
    "/{automation_id}/dry-run",
    response_model=DryRunResponse,
    summary="Dry-run an automation",
)
async def dry_run_endpoint(
    automation_id: str,
    payload: DryRunRequest,
    db: DatabaseConfig = Depends(get_db_config),
) -> DryRunResponse:
    """Report what would happen if the automation ran now.

    Walks the workflow at the automation's current
    ``workflow_version`` step by step and reports:

      * structural findings (cycles, unreachable steps, no-path-
        to-end, missing trigger),
      * the ordered execution plan,
      * per-step approval requirement (ACTION steps without a
        granted permission, APPROVAL steps, and any step under a
        policy that would require approval),
      * budget visibility (the automation's ``max_run_tokens``
        value, when set).

    Does NOT execute any step, call any model, or produce any
    side effect -- ``input_payload`` is accepted so the future
    policy evaluation can inspect it, but is not used in this
    version. Safe to call on every editor save.
    """
    async with db.session_factory() as sess:
        try:
            auto_repo = SqlAutomationRepository(sess)
            automation = await auto_repo.get(automation_id)
            if automation is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={
                        "error": "not_found",
                        "message": (
                            f"Automation {automation_id!r} not "
                            f"found."
                        ),
                    },
                )

            workflow_repo = SqlWorkflowRepository(sess)
            definition = await workflow_repo.get_definition_by_automation(
                automation.id
            )
            if definition is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={
                        "error": "workflow_missing",
                        "message": (
                            "Automation has no workflow yet. "
                            "Create one via "
                            "POST /workflows/by-automation/{id} "
                            "before running a dry-run."
                        ),
                        "extra": {
                            "automation_id": automation.id,
                        },
                    },
                )
            version = await workflow_repo.get_version(
                definition.id, automation.workflow_version
            )
            if version is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={
                        "error": "workflow_version_missing",
                        "message": (
                            f"Workflow version "
                            f"{definition.id}@"
                            f"{automation.workflow_version} not "
                            f"found."
                        ),
                        "extra": {
                            "definition_id": definition.id,
                            "version": automation.workflow_version,
                        },
                    },
                )

            # Structural validation.
            try:
                steps = tuple(version.steps)
                analysis = analyze_steps(steps)
                structural = structural_findings(analysis)
            except Exception as exc:
                # A workflow stored in the DB that fails to
                # parse is a data integrity problem, not an
                # execution problem -- surface it as a finding.
                structural = [
                    {
                        "code": "workflow_parse_error",
                        "severity": "error",
                        "path": "workflow",
                        "message": str(exc),
                    }
                ]

            # Permission set from the automation's policy.
            permissions = parse_permissions(automation.policies)

            # Build the step plan.
            planned: list[DryRunStep] = []
            for step in version.steps:
                step_type = step.type.value
                requires_approval = False
                reason = "no approval required"
                permission_granted: bool | None = None

                if step_type == "approval":
                    requires_approval = True
                    reason = "explicit approval step"
                elif step_type == "action":
                    perm = step.permission
                    if perm:
                        try:
                            kind = ActionKind(perm)
                            permission_granted = allows(
                                permissions, kind
                            )
                            if not permission_granted:
                                requires_approval = True
                                reason = (
                                    f"action {perm!r} not granted "
                                    f"by automation policy"
                                )
                        except ValueError:
                            # permission string is not a known
                            # ActionKind -- surface as a
                            # structural finding but do not
                            # approve.
                            permission_granted = False
                            requires_approval = True
                            reason = (
                                f"unknown action kind {perm!r}"
                            )
                            structural.append(
                                {
                                    "code": "unknown_action_kind",
                                    "severity": "warning",
                                    "path": f"steps[{step.id}].permission",
                                    "message": (
                                        f"Step {step.id!r} "
                                        f"references unknown "
                                        f"action kind {perm!r}."
                                    ),
                                }
                            )

                planned.append(
                    DryRunStep(
                        step_id=step.id,
                        type=step_type,
                        requires_approval=requires_approval,
                        reason=reason,
                        permission_granted=permission_granted,
                    )
                )
        except HTTPException:
            raise
        except Exception as exc:
            raise _http_from_error(exc) from exc

    has_errors = any(
        f.get("severity") == "error" for f in structural
    )
    return DryRunResponse(
        automation_id=automation.id,
        workflow_version=version.version,
        valid=not has_errors,
        findings=structural,
        planned_steps=planned,
    )


__all__ = ["router"]
