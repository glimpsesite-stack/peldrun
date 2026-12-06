# backend/omweb/automation/api/v1/workflows.py

"""HTTP endpoints for workflow definitions.

Mounted under ``/api/automation/v1/workflows`` by
``api/v1/router.py``:

    GET  /by-automation/{automation_id}            current definition
    POST /by-automation/{automation_id}            create a new version
    POST /by-automation/{automation_id}/validate   validate only
    GET  /{definition_id}/versions/{version}       fetch one version

The design intentionally keeps one definition per automation
(enforced by UNIQUE on ``workflow_definitions.automation_id``).
"Editing" a workflow never mutates the existing version -- it
creates a new version row, which becomes ``current_version``. Old
runs keep referencing the version they were created with, so an
edit never affects historical execution.

Validation is a first-class endpoint because the frontend needs to
render findings BEFORE a save. The save path calls the same
compile step with the same analyzer, so "validate returns OK but
save fails" cannot happen for structural problems.
"""

from __future__ import annotations

from typing import Any

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    status,
)
from pydantic import BaseModel, ConfigDict, Field

from omweb.automation.adapters.persistence.repositories.workflow_repo import (
    SqlWorkflowRepository,
)
from omweb.automation.api.v1.deps import get_db_config
from omweb.automation.application.workflows.compile import (
    compile_steps,
    analyze_steps,
    compile_workflow_version,
    structural_findings,
)
from omweb.automation.domain.workflow.definition import (
    WorkflowDefinition,
    WorkflowVersion,
    new_workflow_definition,
)
from omweb.automation.domain.workflow.step import WorkflowStep
from omweb.automation.shared.clock import SystemClock, to_iso
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import (
    ConcurrencyError,
    ValidationError,
)


router = APIRouter(tags=["workflows"])


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class StepPayload(BaseModel):
    """One step in a workflow payload."""

    model_config = ConfigDict(extra="allow")

    id: str = Field(..., min_length=1, max_length=120)
    type: str = Field(..., min_length=1, max_length=30)
    inputs: dict[str, Any] = Field(default_factory=dict)
    settings: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] | None = None
    next_on_success: str | None = Field(default=None, max_length=120)
    next_on_failure: str | None = Field(default=None, max_length=120)
    branches: dict[str, str] = Field(default_factory=dict)
    retry: dict[str, Any] | None = None
    timeout_seconds: int = Field(default=60, ge=1, le=3600)
    permission: str | None = Field(default=None, max_length=120)


class CompileWorkflowRequest(BaseModel):
    """Body for ``POST /by-automation/{automation_id}`` and
    ``POST /by-automation/{automation_id}/validate``."""

    model_config = ConfigDict(extra="forbid")

    steps: list[StepPayload] = Field(..., min_length=1)
    actor: str = Field(default="operator", max_length=200)


class StepResponse(BaseModel):
    id: str
    type: str
    inputs: dict[str, Any]
    settings: dict[str, Any]
    output_schema: dict[str, Any] | None
    next_on_success: str | None
    next_on_failure: str | None
    branches: dict[str, str]
    retry: dict[str, Any] | None
    timeout_seconds: int
    permission: str | None


class DefinitionResponse(BaseModel):
    definition_id: str
    automation_id: str
    name: str
    current_version: int
    created_at: str
    updated_at: str


class VersionResponse(BaseModel):
    version_id: str
    definition_id: str
    version: int
    created_by: str
    created_at: str
    steps: list[StepResponse]


class WorkflowResponse(BaseModel):
    definition: DefinitionResponse
    version: VersionResponse


class ValidateResponse(BaseModel):
    valid: bool
    findings: list[dict[str, Any]]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _http_from_error(exc: Exception) -> HTTPException:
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


def _step_to_response(step: WorkflowStep) -> StepResponse:
    retry_dict: dict[str, Any] | None = None
    if step.retry is not None:
        try:
            from dataclasses import asdict
            retry_dict = asdict(step.retry)
        except Exception:
            retry_dict = None
    return StepResponse(
        id=step.id,
        type=step.type.value,
        inputs=dict(step.inputs or {}),
        settings=dict(step.settings or {}),
        output_schema=(
            dict(step.output_schema)
            if step.output_schema is not None
            else None
        ),
        next_on_success=step.next_on_success,
        next_on_failure=step.next_on_failure,
        branches=dict(step.branches or {}),
        retry=retry_dict,
        timeout_seconds=step.timeout_seconds,
        permission=step.permission,
    )


def _version_to_response(version: WorkflowVersion) -> VersionResponse:
    return VersionResponse(
        version_id=version.id,
        definition_id=version.definition_id,
        version=version.version,
        created_by=version.created_by,
        created_at=version.created_at,
        steps=[_step_to_response(s) for s in version.steps],
    )


def _definition_to_response(
    definition: WorkflowDefinition,
) -> DefinitionResponse:
    return DefinitionResponse(
        definition_id=definition.id,
        automation_id=definition.automation_id,
        name=definition.name,
        current_version=definition.current_version,
        created_at=definition.created_at,
        updated_at=definition.updated_at,
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get(
    "/by-automation/{automation_id}",
    response_model=WorkflowResponse,
    summary="Get the current workflow for an automation",
)
async def get_workflow_by_automation_endpoint(
    automation_id: str,
    db: DatabaseConfig = Depends(get_db_config),
) -> WorkflowResponse:
    """Return the current definition + its active version."""
    async with db.session_factory() as sess:
        try:
            repo = SqlWorkflowRepository(sess)
            definition = await repo.get_definition_by_automation(
                automation_id
            )
            if definition is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={
                        "error": "not_found",
                        "message": (
                            f"No workflow for automation "
                            f"{automation_id!r}."
                        ),
                    },
                )
            version = await repo.get_version(
                definition.id, definition.current_version
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise _http_from_error(exc) from exc

    if version is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "error": "workflow_version_missing",
                "message": (
                    f"Definition {definition.id!r} points at "
                    f"version {definition.current_version} but "
                    f"the version row is missing."
                ),
            },
        )

    return WorkflowResponse(
        definition=_definition_to_response(definition),
        version=_version_to_response(version),
    )


@router.post(
    "/by-automation/{automation_id}",
    response_model=WorkflowResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new workflow version",
)
async def create_workflow_endpoint(
    automation_id: str,
    payload: CompileWorkflowRequest,
    db: DatabaseConfig = Depends(get_db_config),
) -> WorkflowResponse:
    """Compile + validate + persist a new workflow version.

    Behavior:

      * No definition exists for this automation: creates one at
        version 1 and stores the compiled version.
      * A definition exists: creates version ``current + 1`` and
        bumps the definition's ``current_version``.

    A concurrent double-submit that races for the same version
    number surfaces as 409 -- the caller retries, and the second
    attempt gets the next number.
    """
    now_iso = to_iso(SystemClock().now())
    raw_steps = [s.model_dump() for s in payload.steps]

    async with db.session_factory() as sess:
        try:
            repo = SqlWorkflowRepository(sess)
            definition = await repo.get_definition_by_automation(
                automation_id
            )

            if definition is None:
                definition = new_workflow_definition(
                    automation_id=automation_id,
                    name=f"Workflow for {automation_id}",
                    now_iso=now_iso,
                )
                await repo.add_definition(definition)
                next_version = 1
            else:
                next_version = definition.current_version + 1

            compiled = compile_workflow_version(
                definition_id=definition.id,
                version=next_version,
                raw_steps=raw_steps,
                created_by=payload.actor,
                now_iso=now_iso,
            )
            await repo.add_version(compiled)

            if next_version != definition.current_version:
                await repo.update_definition_current_version(
                    definition.id,
                    current_version=next_version,
                    now_iso=now_iso,
                )

            # [ROOT CAUSE FIX]
            # The UI saves a new workflow version here, but the
            # automation row still points at the OLD version until
            # an explicit PATCH /automations/{id} is issued.
            #
            # Because `RunWorker` resolves the active workflow via
            # `automation.workflow_version`, failing to update it
            # here means new runs continue executing the old
            # workflow (e.g. hardcoded responses). We bind the
            # activation to the same transaction to keep the two
            # tables consistent.
            from omweb.automation.adapters.persistence.repositories.automation_repo import (
                SqlAutomationRepository,
            )
            from omweb.automation.application.automations.update import (
                update_automation,
            )

            auto_repo = SqlAutomationRepository(sess)
            automation = await auto_repo.get(automation_id)
            if automation is not None:
                await update_automation(
                    session=sess,
                    automation_id=automation_id,
                    expected_revision=automation.revision,
                    workflow_version=next_version,
                    now_iso=now_iso,
                )

            # Re-read the definition so the response carries the
            # updated `current_version`.
            refreshed = await repo.get_definition(definition.id)
            await sess.commit()
        except HTTPException:
            raise
        except Exception as exc:
            await sess.rollback()
            raise _http_from_error(exc) from exc

    return WorkflowResponse(
        definition=_definition_to_response(refreshed or definition),
        version=_version_to_response(compiled),
    )


@router.post(
    "/by-automation/{automation_id}/validate",
    response_model=ValidateResponse,
    summary="Validate a workflow payload",
)
async def validate_workflow_endpoint(
    automation_id: str,
    payload: CompileWorkflowRequest,
) -> ValidateResponse:
    """Run structural validation without persisting.

    Returns ``valid=True`` when there are no error-severity
    findings. The payload is parsed with the SAME compile path
    the save endpoint uses, so a payload that passes here is
    guaranteed to save (barring a database-level race).
    """
    raw_steps = [s.model_dump() for s in payload.steps]

    try:
        steps = compile_steps(raw_steps)
        analysis = analyze_steps(steps)
        findings = structural_findings(analysis)
        error_findings = [
            f for f in findings if f["severity"] == "error"
        ]
        return ValidateResponse(
            valid=len(error_findings) == 0,
            findings=findings,
        )
    except ValidationError as exc:
        return ValidateResponse(
            valid=False,
            findings=[
                {
                    "code": exc.code,
                    "severity": "error",
                    "path": "workflow",
                    "message": str(exc),
                    **({"extra": exc.extra} if exc.extra else {}),
                }
            ],
        )


@router.get(
    "/{definition_id}/versions/{version}",
    response_model=VersionResponse,
    summary="Get one workflow version",
)
async def get_version_endpoint(
    definition_id: str,
    version: int,
    db: DatabaseConfig = Depends(get_db_config),
) -> VersionResponse:
    """Fetch a specific (definition, version) pair."""
    async with db.session_factory() as sess:
        try:
            repo = SqlWorkflowRepository(sess)
            loaded = await repo.get_version(definition_id, version)
        except Exception as exc:
            raise _http_from_error(exc) from exc

    if loaded is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "error": "not_found",
                "message": (
                    f"Workflow version "
                    f"{definition_id}@{version} not found."
                ),
            },
        )
    return _version_to_response(loaded)


__all__ = ["router"]
