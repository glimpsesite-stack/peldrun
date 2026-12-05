# backend/omweb/automation/api/v1/connectors.py

"""HTTP endpoints for the connector catalog.

Mounted under ``/api/automation/v1/connectors`` by
``api/v1/router.py``:

    GET /                         list installed connector packages
    GET /{package_id}             fetch one package by id

The catalog is a read-only view over ``connector_packages``. It
exists so the UI can render "which connectors are available to
connect" without needing to enumerate connections. Mutations
(install, uninstall, permissions) live under
``/api/automation/v1/connections`` because they act on the
package through a specific connection.

Design invariant -- **no secrets in the response**.
``connector_packages.manifest_json`` and
``approved_permissions_json`` are the only two config blobs on
the row, and both are already operator-visible. The package
record has no secret material; secrets live in
``connection_secrets`` and are never exposed by this module.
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
from pydantic import BaseModel, Field

from omweb.automation.adapters.persistence.repositories.connector_repo import (
    ConnectorPackage,
    SqlConnectorRepository,
)
from omweb.automation.api.v1.deps import get_db_config
from omweb.automation.shared.db.session import DatabaseConfig


router = APIRouter(tags=["connectors"])


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class PackageResponse(BaseModel):
    """Read-side view of a ``connector_packages`` row."""

    package_id: str
    package_key: str
    version: str
    name: str
    source: str
    source_hash: str
    status: str
    manifest: dict[str, Any] = Field(default_factory=dict)
    approved_permissions: dict[str, bool] = Field(default_factory=dict)


class PackageListResponse(BaseModel):
    """Body for ``GET /``."""

    items: list[PackageResponse]
    count: int


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _to_response(p: ConnectorPackage) -> PackageResponse:
    return PackageResponse(
        package_id=p.package_id,
        package_key=p.package_key,
        version=p.version,
        name=p.name,
        source=p.source,
        source_hash=p.source_hash,
        status=p.status,
        manifest=dict(p.manifest or {}),
        approved_permissions=dict(p.approved_permissions or {}),
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=PackageListResponse,
    summary="List connector packages",
)
async def list_packages_endpoint(
    db: DatabaseConfig = Depends(get_db_config),
    status_filter: Annotated[
        Literal["active", "disabled", "all"],
        Query(alias="status"),
    ] = "active",
) -> PackageListResponse:
    """Return connector packages.

    ``status=active`` (default) returns only enabled packages --
    the ones an operator can pick when creating a connection.
    ``status=all`` returns historical versions too (e.g. after
    an upgrade), which the UI shows in a separate "installed
    versions" drawer.
    """
    usecase_status = (
        None if status_filter == "all" else status_filter
    )
    async with db.session_factory() as sess:
        try:
            repo = SqlConnectorRepository(sess)
            items = await repo.list_packages(
                status=usecase_status
            )
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail={
                    "error": "internal_error",
                    "message": str(exc),
                },
            ) from exc

    return PackageListResponse(
        items=[_to_response(p) for p in items],
        count=len(items),
    )


@router.get(
    "/{package_id}",
    response_model=PackageResponse,
    summary="Get a connector package",
)
async def get_package_endpoint(
    package_id: str,
    db: DatabaseConfig = Depends(get_db_config),
) -> PackageResponse:
    """Fetch one package by ID."""
    async with db.session_factory() as sess:
        try:
            repo = SqlConnectorRepository(sess)
            package = await repo.get_package(package_id)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail={
                    "error": "internal_error",
                    "message": str(exc),
                },
            ) from exc

    if package is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "error": "not_found",
                "message": (
                    f"Package {package_id!r} not found."
                ),
            },
        )
    return _to_response(package)


__all__ = ["router"]
