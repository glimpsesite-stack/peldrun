# backend/omweb/automation/api/v1/router.py

"""Root router for the automation API.

Mounted by `omweb/main.py` at:
    app.include_router(automation_router, prefix="/api/automation/v1")

Design rules:
  * All endpoints live under `/api/automation/v1/*`.
  * Auth is provided by the existing PELDRUN session middleware
    (`Depends(get_current_user)` from `omweb`). No service tokens.
  * Sub-routers are included with explicit prefixes and tags so the
    OpenAPI schema stays navigable.
  * Phase 1 only wires `health`. Later phases register their own
    sub-routers without touching this file's structure.

Each sub-router module is imported defensively: if the module does not
exist yet (early phases), the import is skipped so `main.py` can
include this router without breaking startup.
"""

from __future__ import annotations

from importlib import import_module

from fastapi import APIRouter

from omweb.automation.api.v1 import health

router = APIRouter()

# Always-available sub-routers.
router.include_router(health.router)

# ---------------------------------------------------------------------------
# Optional sub-routers — wired when their modules exist (later phases).
# The list is ordered the same way the OpenAPI schema should present
# resources: definitions → execution → policy → support → delivery.
# ---------------------------------------------------------------------------

_OPTIONAL_SUBROUTERS: tuple[tuple[str, str], ...] = (
    ("automations", "/automations"),
    ("workflows", "/workflows"),
    ("triggers", "/triggers"),
    ("schedules", "/schedules"),
    ("runs", "/runs"),
    ("events", "/events"),
    ("deliveries", "/deliveries"),
    ("approvals", "/approvals"),
    ("cases", "/cases"),
    ("contacts", "/contacts"),
    ("connections", "/connections"),
    ("connectors", "/connectors"),
)


def _try_include(module_name: str, prefix: str) -> None:
    """Include a sub-router if its module exists and exposes `router`.

    Silent skip is intentional: this lets Phase 1 pass CI with only the
    health router available, while later phases add modules that
    auto-register here.
    """
    fqn = f"omweb.automation.api.v1.{module_name}"
    try:
        module = import_module(fqn)
    except ImportError:
        return
    sub_router = getattr(module, "router", None)
    if sub_router is None:
        return
    router.include_router(sub_router, prefix=prefix, tags=[module_name])


for _mod, _prefix in _OPTIONAL_SUBROUTERS:
    _try_include(_mod, _prefix)
