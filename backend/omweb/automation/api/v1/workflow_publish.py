# backend/omweb/automation/api/v1/workflow_publish.py

"""
Publish endpoints for the V2 workflow runtime.

Responsibilities
----------------
    POST /workflows/{automation_id}/publish
        Promote a saved workflow version to "active", i.e. the one
        triggers execute. This is the missing piece between
        "PUT /graph" (save a draft) and "the automation actually
        runs the new graph".

    GET  /workflows/{automation_id}/publish-status
        Report the active version and the latest saved version so
        the UI can render an "Activate" affordance when they
        differ.

Design
------
The automation row has a single integer `workflow_version` column
that points at the "active" row in `workflow_versions`. `PUT /graph`
inserts a new version and NEVER touches this column — that is the
correct behaviour for a draft-before-publish model (users save many
times before activating one). This endpoint is the explicit
transition.

Uses raw SQL via `text()` on purpose:
  * The endpoint must work before a domain repository gains a
    dedicated `update_workflow_version` method.
  * It keeps the surface small and reviewable.
  * Every statement is a single-table read or update — the joins
    below are trivial enough that raw SQL is *clearer* than an
    ORM query.

When a repository method lands, replace the raw SQL — the API
contract (request/response shapes) stays identical.

Assumed schema (verify against your migrations):
  automations         (id TEXT PK, workflow_version INTEGER, ...)
  workflow_definitions(id TEXT PK, automation_id TEXT FK, ...)
  workflow_versions   (id TEXT PK, definition_id TEXT FK,
                       version INTEGER, schema_version INTEGER, ...)

If your column names differ, adjust the SELECT / UPDATE bodies.
The rest of the file (routing, response models, error shapes) is
schema-agnostic.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import text


router = APIRouter()


# ---------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------


class PublishResponse(BaseModel):
    automation_id: str
    published_version: int
    previous_version: int
    published_at: datetime


class PublishStatusResponse(BaseModel):
    automation_id: str
    active_version: Optional[int] = Field(
        None, description="Version currently executed by triggers."
    )
    latest_version: Optional[int] = Field(
        None, description="Newest saved version in the repository."
    )
    is_published: bool = Field(
        ...,
        description=(
            "True when active == latest. False when the user has a "
            "draft that is not the version being executed."
        ),
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _get_session_factory(request: Request):
    """Fetch the AsyncSession factory off the app state."""
    db = getattr(request.app.state, "automation_db", None)
    if db is None:
        raise HTTPException(
            status_code=503,
            detail={
                "error": "database_not_initialized",
                "message": (
                    "The automation database is not initialized. "
                    "Check the backend startup logs."
                ),
            },
        )
    return db.session_factory


async def _load_automation_row(session, automation_id: str):
    result = await session.execute(
        text(
            "SELECT workflow_version FROM automations "
            "WHERE id = :id"
        ),
        {"id": automation_id},
    )
    return result.first()


async def _load_latest_version(session, automation_id: str):
    result = await session.execute(
        text(
            """
            SELECT wv.version, wv.schema_version
            FROM workflow_versions AS wv
            JOIN workflow_definitions AS wd
              ON wd.id = wv.definition_id
            WHERE wd.automation_id = :aid
            ORDER BY wv.version DESC
            LIMIT 1
            """
        ),
        {"aid": automation_id},
    )
    return result.first()


async def _load_version(session, automation_id: str, version: int):
    result = await session.execute(
        text(
            """
            SELECT wv.version, wv.schema_version
            FROM workflow_versions AS wv
            JOIN workflow_definitions AS wd
              ON wd.id = wv.definition_id
            WHERE wd.automation_id = :aid
              AND wv.version = :ver
            """
        ),
        {"aid": automation_id, "ver": version},
    )
    return result.first()


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.post(
    "/{automation_id}/publish",
    response_model=PublishResponse,
    status_code=200,
)
async def publish_workflow_endpoint(
    automation_id: str,
    request: Request,
    target_version: Optional[int] = Query(
        None,
        description=(
            "Publish this specific version. Omit to publish the "
            "latest saved version."
        ),
    ),
    actor: str = Query("operator", description="Actor name for audit."),
) -> PublishResponse:
    session_factory = _get_session_factory(request)

    async with session_factory() as session:
        # 1. Load automation
        row = await _load_automation_row(session, automation_id)
        if row is None:
            raise HTTPException(
                status_code=404,
                detail={
                    "error": "automation_not_found",
                    "message": (
                        f"Automation '{automation_id}' does not exist."
                    ),
                },
            )
        previous_version = int(row[0] or 1)

        # 2. Resolve target workflow version
        if target_version is not None:
            wv = await _load_version(session, automation_id, target_version)
            if wv is None:
                raise HTTPException(
                    status_code=404,
                    detail={
                        "error": "version_not_found",
                        "message": (
                            f"Workflow version {target_version} does "
                            f"not exist for automation '{automation_id}'."
                        ),
                    },
                )
        else:
            wv = await _load_latest_version(session, automation_id)
            if wv is None:
                raise HTTPException(
                    status_code=400,
                    detail={
                        "error": "no_workflow",
                        "message": (
                            "No workflow has been saved for this "
                            "automation yet. Build and save one in "
                            "the editor, then publish."
                        ),
                    },
                )

        new_version = int(wv[0])
        schema_version = int(wv[1])

        # 3. Require V2
        if schema_version != 2:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "legacy_workflow",
                    "message": (
                        "The latest workflow uses the legacy V1 "
                        "format. Migrate to V2 before publishing."
                    ),
                },
            )

        # 4. Idempotency — already active
        if previous_version == new_version:
            return PublishResponse(
                automation_id=automation_id,
                published_version=new_version,
                previous_version=previous_version,
                published_at=datetime.now(timezone.utc),
            )

        # 5. Update
        await session.execute(
            text(
                "UPDATE automations "
                "SET workflow_version = :ver "
                "WHERE id = :id"
            ),
            {"ver": new_version, "id": automation_id},
        )
        await session.commit()

        return PublishResponse(
            automation_id=automation_id,
            published_version=new_version,
            previous_version=previous_version,
            published_at=datetime.now(timezone.utc),
        )


@router.get(
    "/{automation_id}/publish-status",
    response_model=PublishStatusResponse,
)
async def publish_status_endpoint(
    automation_id: str,
    request: Request,
) -> PublishStatusResponse:
    session_factory = _get_session_factory(request)

    async with session_factory() as session:
        row = await _load_automation_row(session, automation_id)
        if row is None:
            raise HTTPException(
                status_code=404,
                detail={
                    "error": "automation_not_found",
                    "message": (
                        f"Automation '{automation_id}' does not exist."
                    ),
                },
            )
        active_version = int(row[0] or 1)

        latest = await _load_latest_version(session, automation_id)
        latest_version = int(latest[0]) if latest is not None else None

        return PublishStatusResponse(
            automation_id=automation_id,
            active_version=active_version,
            latest_version=latest_version,
            is_published=(
                latest_version is not None
                and active_version == latest_version
            ),
        )
