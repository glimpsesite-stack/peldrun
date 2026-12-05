# backend/omweb/automation/api/v1/contacts.py

"""HTTP endpoints for support contacts (Phase 13).

Mounted under ``/api/automation/v1/contacts``:

    GET    /                        list contacts
    GET    /{contact_id}            contact detail with identities

Read-only on purpose. Merging two contacts is a destructive,
hard-to-reverse operation that the plan requires to be a deliberate
decision, not a side effect of an API call
(plan v2.0 section 30: "merging identities must be a trusted
decision, never a model guess"). Until the merge workflow exists,
this surface exposes what an operator needs to answer "who is this
customer and where can I reach them?".
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel

from omweb.automation.adapters.persistence.repositories.support_repo import (
    SqlSupportRepository,
)
from omweb.automation.api.v1.deps import get_db_config
from omweb.automation.domain.support.contact import Contact
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import AutomationError


router = APIRouter(tags=["contacts"])


class ContactIdentityResponse(BaseModel):
    """One channel identity belonging to a contact."""

    kind: str
    value: str
    verified: bool
    disabled: bool


class ContactResponse(BaseModel):
    """Read-side view of a ``contacts`` row."""

    contact_id: str
    project_id: str | None
    display_name: str | None
    merged_into: str | None
    consent_state: str | None
    identities: list[ContactIdentityResponse]
    metadata: dict[str, Any]
    created_at: str
    updated_at: str


class ContactListResponse(BaseModel):
    """Body for ``GET /``."""

    items: list[ContactResponse]
    count: int


def _http_from_error(exc: Exception) -> HTTPException:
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


def _to_contact_response(contact: Contact) -> ContactResponse:
    return ContactResponse(
        contact_id=contact.id,
        project_id=contact.project_id,
        display_name=contact.display_name,
        merged_into=contact.merged_into,
        consent_state=contact.consent_state,
        identities=[
            ContactIdentityResponse(
                kind=i.kind,
                value=i.value,
                verified=i.verified,
                disabled=i.disabled,
            )
            for i in contact.identities
        ],
        metadata=dict(contact.metadata or {}),
        created_at=contact.created_at,
        updated_at=contact.updated_at,
    )


@router.get(
    "",
    response_model=ContactListResponse,
    summary="List contacts",
)
async def list_contacts_endpoint(
    db: DatabaseConfig = Depends(get_db_config),
    project_id: Annotated[str | None, Query()] = None,
    include_merged: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> ContactListResponse:
    """Return contacts with their identities, newest first.

    ``include_merged=true`` returns the forwarding stubs created by
    a merge instead of the active contacts. That is a diagnostic
    view: use it to check where an old identity now points.
    """
    async with db.session_factory() as sess:
        try:
            repo = SqlSupportRepository(sess)
            items = await repo.list_contacts(
                project_id=project_id,
                merged=include_merged,
                limit=limit,
            )
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return ContactListResponse(
        items=[_to_contact_response(c) for c in items],
        count=len(items),
    )


@router.get(
    "/{contact_id}",
    response_model=ContactResponse,
    summary="Get a contact",
)
async def get_contact_endpoint(
    contact_id: str,
    db: DatabaseConfig = Depends(get_db_config),
) -> ContactResponse:
    """Fetch one contact by ID. Returns 404 when it does not exist."""
    async with db.session_factory() as sess:
        repo = SqlSupportRepository(sess)
        contact = await repo.get_contact(contact_id)

    if contact is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "error": "not_found",
                "message": f"Contact {contact_id!r} not found.",
            },
        )
    return _to_contact_response(contact)


__all__ = ["router"]
