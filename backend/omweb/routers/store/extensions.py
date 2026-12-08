"""
Extension Catalog HTTP API (Store -> Extensions -> Catalog tab).

Exposes the ``ExtensionCatalog`` engine over REST so the Store's
Extensions section can browse a catalog of installable MCP extensions
and install them with one click. Mirrors the Provider Packages catalog
router (``store/providers.py``) and the Agent catalog routes, with one
extension-specific difference: install is ASYNCHRONOUS.

Why async install
-----------------
A bundle install may run ``pip install`` / ``npm install`` for several
minutes. A synchronous endpoint would time out at the proxy layer.
Following the Provider Packages pattern, ``POST /catalog/{id}/install``
creates an in-memory job, returns ``202 {job_id}`` immediately, and runs
the install in a background task. The frontend polls
``GET /catalog/install-status/{job_id}`` for real progress logs.

Routing order
-------------
FastAPI matches routes in registration order. This router MUST be
mounted BEFORE ``store_rtr.router`` in ``main.py``. The store router
declares ``DELETE /extensions/{ext_id}``; without the catalog routes
registered first, a ``GET /extensions/catalog`` request matches that
catch-all path with ``ext_id="catalog"`` and -- since no GET handler
exists on it -- returns HTTP 405. Mounting this router first gives the
literal ``/catalog`` paths a full match before the catch-all is tried.

Mounting (backend/omweb/main.py)::

    from omweb.routers.store import extensions as store_extensions
    app.include_router(
        store_extensions.router,
        prefix="/api/store/extensions",
        tags=["store", "extensions"],
    )
    # ... MUST appear BEFORE: app.include_router(store_rtr.router, ...)

Error mapping
-------------
``ExtensionCatalogError`` carries {error, code, details} and a recommended
HTTP status (``http_status_for``). ``McpBundleError`` from the install
pipeline is forwarded with its own {error, code} payload. Both are stored
on the job so the polling endpoint surfaces them verbatim.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query

from omweb.extensions.bundle_manager import McpBundleError
from omweb.extensions.catalog.catalog import get_extension_catalog
from omweb.extensions.catalog.errors import (
    ExtensionCatalogError,
    http_status_for,
)
from omweb.extensions.registry import extension_registry

logger = logging.getLogger("omweb.routers.store.extensions")

router = APIRouter()

# ---------------------------------------------------------------------------
# Async install job tracking (in-memory)
# ---------------------------------------------------------------------------
# Mirrors the Provider Packages INSTALL_JOBS pattern. Jobs survive until
# server restart; the payload is small and bounded (500 log lines max).
INSTALL_JOBS: Dict[str, Dict[str, Any]] = {}

_MAX_JOBS = 50
_MAX_LOG_LINES = 500
_MAX_LOG_LINE_LEN = 2000


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _cleanup_jobs() -> None:
    """Drop the oldest completed jobs once the cap is exceeded."""
    if len(INSTALL_JOBS) < _MAX_JOBS:
        return
    completed = [
        (jid, j.get("started_at") or "")
        for jid, j in INSTALL_JOBS.items()
        if j.get("status") in ("success", "failed")
    ]
    completed.sort(key=lambda pair: pair[1])
    excess = len(INSTALL_JOBS) - (_MAX_JOBS - 1)
    for jid, _ in completed[:excess]:
        INSTALL_JOBS.pop(jid, None)


def _job_log(job: Dict[str, Any], message: str) -> None:
    """Append a bounded log line to a job (tail survives overflow)."""
    logs = job.setdefault("logs", [])
    if len(logs) >= _MAX_LOG_LINES:
        logs.pop(0)
    logs.append(str(message)[:_MAX_LOG_LINE_LEN])


def _build_installed_map() -> Dict[str, Dict[str, Any]]:
    """Index installed extensions by lowercased id (single registry scan)."""
    try:
        extensions = extension_registry.list_extensions()
    except Exception:
        return {}
    indexed: Dict[str, Dict[str, Any]] = {}
    for ext in extensions:
        eid = ext.get("id")
        if isinstance(eid, str) and eid:
            indexed[eid.lower()] = ext
    return indexed


def _enrich_install_state(
    payload: Dict[str, Any],
    installed_map: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Add response-time install-state fields to a serialized catalog item.

    These are computed by joining the catalog against the installed
    registry; they are NOT part of the portable on-disk catalog file.
    The frontend may also derive them client-side -- both agree because
    catalog IDs and installed extension IDs share the canonical form.
    """
    item_id = str(payload.get("id") or "").lower()
    ext = installed_map.get(item_id)
    installed_version = ext.get("version") if ext else None
    payload["is_installed"] = ext is not None
    payload["is_active"] = bool(ext and ext.get("status") == "active")
    payload["installed_version"] = installed_version
    payload["is_builtin"] = bool(ext.get("is_builtin")) if ext else False
    payload["update_available"] = bool(
        ext
        and installed_version
        and str(installed_version) != str(payload.get("version"))
    )
    return payload


def _catalog_error_to_http(exc: ExtensionCatalogError) -> HTTPException:
    return HTTPException(status_code=http_status_for(exc), detail=exc.to_dict())


# ===========================================================================
# Catalog listing -- literal paths BEFORE /catalog/{item_id}
# ===========================================================================

@router.get("/catalog")
async def list_extension_catalog() -> Dict[str, Any]:
    """
    Return every catalog item with derived install state.

    Serves the builtin baseline immediately and refreshes the remote
    overlay best-effort (``ensure_fresh`` never raises and honours both
    the positive and negative TTL), so an unreachable catalog host can
    never block this endpoint.
    """
    catalog = get_extension_catalog()
    try:
        await catalog.ensure_fresh()
    except Exception as exc:  # noqa: BLE001 -- best-effort
        logger.warning("Extension catalog refresh failed (non-fatal): %s", exc)

    installed_map = _build_installed_map()
    items: List[Dict[str, Any]] = []
    for item in catalog.list_items():
        payload = item.model_dump()
        items.append(_enrich_install_state(payload, installed_map))

    return {
        "status": "ok",
        "items": items,
        "total": len(items),
        "status_info": catalog.get_status(),
    }


@router.get("/catalog/status")
async def get_extension_catalog_status() -> Dict[str, Any]:
    """Return catalog cache/fetch diagnostics for operators."""
    return {"status": "ok", "catalog": get_extension_catalog().get_status()}


@router.post("/catalog/refresh")
async def refresh_extension_catalog(
    force_remote: bool = Query(True),
) -> Dict[str, Any]:
    """Reload local files and (optionally) force a remote fetch."""
    catalog = get_extension_catalog()
    local_count = catalog.reload()

    remote_ok: Optional[bool] = None
    if force_remote:
        try:
            remote_ok = await catalog.refresh()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Remote catalog refresh raised (non-fatal): %s", exc)
            remote_ok = False

    return {
        "status": "ok",
        "total": local_count,
        "remote_refresh_attempted": force_remote,
        "remote_refresh_ok": remote_ok,
        "message": f"Catalog reloaded: {local_count} item(s).",
        "status_info": catalog.get_status(),
    }


@router.get("/catalog/install-status/{job_id}")
async def get_install_status(job_id: str) -> Dict[str, Any]:
    """
    Return the current state of an install job.

    The frontend polls this every second until ``job.status`` reaches
    ``success`` or ``failed``. Response shape::

        {status: "ok", job: {job_id, status, logs, result, error,
                             started_at, finished_at}}
    """
    job = INSTALL_JOBS.get(job_id)
    if job is None:
        raise HTTPException(
            status_code=404,
            detail={
                "error": f"Install job '{job_id}' not found.",
                "code": "EXTENSION_CATALOG_JOB_NOT_FOUND",
                "details": {"job_id": job_id},
            },
        )
    return {"status": "ok", "job": job}


@router.get("/catalog/{item_id}")
async def get_extension_catalog_item(item_id: str) -> Dict[str, Any]:
    """Return a single catalog item with derived install state."""
    catalog = get_extension_catalog()
    try:
        await catalog.ensure_fresh()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Extension catalog refresh failed (non-fatal): %s", exc)

    try:
        item = catalog.get_or_raise(item_id)
    except ExtensionCatalogError as exc:
        raise _catalog_error_to_http(exc)

    payload = _enrich_install_state(item.model_dump(), _build_installed_map())
    return {"status": "ok", "item": payload}


# ===========================================================================
# Install -- async job creation
# ===========================================================================

@router.post("/catalog/{item_id}/install", status_code=202)
async def install_extension_from_catalog(item_id: str) -> Dict[str, Any]:
    """
    Start an asynchronous catalog install.

    Pre-checks (item exists, installable, no duplicate in-flight job)
    return immediate HTTP errors. The download + install itself runs in
    a background task; poll ``/catalog/install-status/{job_id}`` for
    progress and the terminal result.
    """
    catalog = get_extension_catalog()

    # Immediate validation for fast, precise feedback.
    try:
        item = catalog.get_or_raise(item_id)
    except ExtensionCatalogError as exc:
        raise _catalog_error_to_http(exc)

    if not item.installable:
        raise HTTPException(
            status_code=400,
            detail={
                "error": item.installability_reason,
                "code": "EXTENSION_CATALOG_NOT_INSTALLABLE",
                "details": {"item_id": item.id},
            },
        )

    # Reject a duplicate in-flight install for the same item.
    for job in INSTALL_JOBS.values():
        if job.get("item_id") == item.id and job.get("status") == "running":
            raise HTTPException(
                status_code=409,
                detail={
                    "error": f"An install for '{item.id}' is already in progress.",
                    "code": "EXTENSION_CATALOG_INSTALL_IN_PROGRESS",
                    "details": {"item_id": item.id},
                },
            )

    _cleanup_jobs()
    job_id = f"job_{uuid.uuid4().hex[:12]}"
    INSTALL_JOBS[job_id] = {
        "job_id": job_id,
        "item_id": item.id,
        "status": "running",
        "logs": ["[system] Install job accepted. Starting pipeline..."],
        "result": None,
        "error": None,
        "started_at": _now_iso(),
        "finished_at": None,
    }

    asyncio.create_task(_run_install_background(job_id, item.id))

    return {
        "status": "accepted",
        "job_id": job_id,
        "message": "Install started. Poll /catalog/install-status/{job_id}.",
    }


async def _run_install_background(job_id: str, item_id: str) -> None:
    """
    Background worker for one install job.

    Delegates to ``ExtensionCatalog.install_from_catalog`` (download +
    SHA-256 verify + session teardown + bundle install). All exceptions
    are caught and stored on the job so the polling endpoint never hangs.
    """
    job = INSTALL_JOBS.get(job_id)
    if job is None:
        logger.warning("Install job %s disappeared; aborting.", job_id)
        return

    catalog = get_extension_catalog()
    try:
        result = await catalog.install_from_catalog(
            item_id,
            progress_callback=lambda msg: _job_log(job, msg),
        )
        job["status"] = "success"
        job["result"] = result
        job["finished_at"] = _now_iso()
        _job_log(job, "[system] Installation completed successfully.")
    except ExtensionCatalogError as exc:
        job["status"] = "failed"
        job["error"] = exc.to_dict()
        job["finished_at"] = _now_iso()
        _job_log(job, f"[error] {exc.message}")
        logger.info("Extension catalog install rejected (%s): %s", exc.code, exc)
    except McpBundleError as exc:
        job["status"] = "failed"
        job["error"] = exc.to_dict()
        job["finished_at"] = _now_iso()
        _job_log(job, f"[error] {exc.message}")
        logger.info("Extension bundle install failed (%s): %s", exc.code, exc)
    except Exception as exc:  # noqa: BLE001 -- defensive
        job["status"] = "failed"
        job["error"] = {
            "error": f"Install failed: {exc}",
            "code": "EXTENSION_CATALOG_INSTALL_FAILED",
            "details": {"item_id": item_id, "exception_type": type(exc).__name__},
        }
        job["finished_at"] = _now_iso()
        _job_log(job, f"[error] {exc}")
        logger.exception("Unexpected extension install error for %s", item_id)


__all__ = ["router"]
