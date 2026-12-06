# backend/omweb/automation/api/v2/router.py

"""Aggregator for the V2 automation API.

Mounted by ``omweb.main`` at ``/api/automation/v2``. The v1 router
continues to exist at ``/api/automation/v1`` and serves the legacy
workflows / runs / connectors endpoints. The two APIs coexist for
the duration of the V1 → V2 transition (see ADR-010).

Mounting strategy
-----------------
* ``nodes`` at ``/nodes`` — read-only Node Catalog.
* ``workflow_graphs`` at ``/workflows`` — graph CRUD + validate +
  test + migrate.
* ``execution_events`` at ``/runs`` — state snapshot + SSE + cancel.

The v2 routers live in ``api/v1`` because they consume the same
repositories and ports as the v1 endpoints. Only the URL prefix
distinguishes them; the implementation layer is shared.
"""

from __future__ import annotations

from fastapi import APIRouter

from omweb.automation.api.v1 import (
    execution_events,
    nodes,
    workflow_graphs,
    workflow_publish,
)


router = APIRouter()

router.include_router(
    nodes.router,
    prefix="/nodes",
)
router.include_router(
    workflow_graphs.router,
    prefix="/workflows",
)
# Publish endpoints. Mounted at the same /workflows prefix so
# `POST /workflows/{id}/publish` and `GET /workflows/{id}/publish-status`
# sit next to the graph endpoints they complement.
router.include_router(
    workflow_publish.router,
    prefix="/workflows",
)
router.include_router(
    execution_events.router,
    prefix="/runs",
)


__all__ = ["router"]
