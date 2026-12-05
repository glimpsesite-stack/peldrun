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
    File,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from pydantic import BaseModel, Field

from omweb.automation.adapters.persistence.repositories.connector_repo import (
    ConnectorPackage,
    SqlConnectorRepository,
)
from omweb.automation.api.v1.deps import get_db_config
from omweb.automation.connectors.package_manager import (
    install_package_from_zip,
    uninstall_package,
)
from omweb.automation.shared.clock import SystemClock, to_iso
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import (
    ConcurrencyError,
    NotFoundError,
    ValidationError,
)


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


class InstallResponse(BaseModel):
    """Body for ``POST /install``."""

    package: PackageResponse
    source_hash: str
    installed_dir: str


class UninstallResponse(BaseModel):
    """Body for ``DELETE /{package_id}``."""

    package_key: str
    version: str
    removed_dir: str | None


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


def _http_from_error(exc: Exception) -> HTTPException:
    """Translate domain errors into HTTP responses for this router."""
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


def _packages_root(request: Request):
    """Extract the connector-packages root from app.state."""
    paths = getattr(request.app.state, "automation_paths", None)
    if paths is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "error": "automation_not_initialized",
                "message": (
                    "Automation paths are not initialized; the "
                    "bootstrap in main.py must run before this "
                    "endpoint can be used."
                ),
            },
        )
    return paths.connector_packages_dir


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


@router.post(
    "/install",
    response_model=InstallResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Install a connector package from a ZIP",
)
async def install_package_endpoint(
    request: Request,
    file: UploadFile = File(...),
    db: DatabaseConfig = Depends(get_db_config),
) -> InstallResponse:
    """Extract, validate, and persist a connector package.

    The ZIP must contain ``manifest.json`` at its root. Validation
    runs BEFORE anything is moved into place, so a malformed
    archive leaves the DB and filesystem untouched.

    Errors:

      * 400 -- empty upload, missing / invalid manifest,
        conflicting bundled package, or target dir exists.
      * 409 -- a package with the same ``(package_key, version)``
        is already installed.
    """
    if not file.filename or not file.filename.lower().endswith(".zip"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": "invalid_upload",
                "message": "Only .zip files are accepted.",
            },
        )

    archive_bytes = await file.read()
    if not archive_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": "empty_upload",
                "message": "Uploaded file is empty.",
            },
        )

    now_iso = to_iso(SystemClock().now())
    packages_root = _packages_root(request)

    async with db.session_factory() as sess:
        try:
            result = await install_package_from_zip(
                session=sess,
                packages_root=packages_root,
                archive_bytes=archive_bytes,
                now_iso=now_iso,
            )
            await sess.commit()
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return InstallResponse(
        package=_to_response(result.package),
        source_hash=result.source_hash,
        installed_dir=str(result.installed_dir),
    )


@router.delete(
    "/{package_id}",
    response_model=UninstallResponse,
    summary="Uninstall a connector package",
)
async def uninstall_package_endpoint(
    package_id: str,
    request: Request,
    db: DatabaseConfig = Depends(get_db_config),
) -> UninstallResponse:
    """Uninstall an installed (non-bundled) connector package.

    The package directory is moved to a trash folder and the DB
    row is transitioned to ``disabled`` -- not deleted -- so
    historical connections and runs still resolve.

    Errors:

      * 400 -- package is bundled (cannot be uninstalled).
      * 404 -- no package with the given ID.
    """
    now_iso = to_iso(SystemClock().now())
    packages_root = _packages_root(request)

    async with db.session_factory() as sess:
        try:
            repo = SqlConnectorRepository(sess)
            package = await repo.get_package(package_id)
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

            result = await uninstall_package(
                session=sess,
                packages_root=packages_root,
                package_key=package.package_key,
                version=package.version,
                now_iso=now_iso,
            )
            await sess.commit()
        except HTTPException:
            raise
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return UninstallResponse(
        package_key=result.package_key,
        version=result.version,
        removed_dir=(
            str(result.removed_dir)
            if result.removed_dir is not None
            else None
        ),
    )


__all__ = ["router"]
