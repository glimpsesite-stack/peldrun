# backend/omweb/automation/api/v1/nodes.py

"""HTTP endpoints for the Node Catalog (V2 API).

Mounted under ``/api/automation/v2/nodes`` by ``api/v2/router.py``:

    GET  /                       list all nodes (optionally filtered)
    GET  /categories             list distinct categories
    GET  /{type_id}              one node definition

Reads from the process-wide NodeCatalog singleton (see
``application/nodes/runtime_catalog.py``). Responses are cached by
the frontend for the session lifetime — the catalog changes only on
redeploy or plugin install.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.runtime_catalog import (
    get_runtime_catalog,
)
from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.nodes.ports import PortDefinition


router = APIRouter(tags=["automation-nodes-v2"])


# ---------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------


class PortResponse(BaseModel):
    id: str
    direction: str
    data_type: str
    required: bool
    multiple: bool
    description: str


class NodeDefinitionResponse(BaseModel):
    """Serialized NodeDefinition for the frontend.

    Mirrors the domain contract 1:1 (plus serialized ports). The
    frontend uses ``type_id`` to look up a React component, and
    ``input_schema`` + ``ui_schema`` to render the configuration
    form dynamically.
    """

    model_config = ConfigDict(extra="forbid")

    type_id: str
    version: int
    name: str
    category: str
    description: str
    input_ports: list[PortResponse]
    output_ports: list[PortResponse]
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    ui_schema: dict[str, Any]
    capabilities: list[str]
    supports_retry: bool
    supports_timeout: bool
    requires_credentials: bool
    # Optional branding hints. When ``None``, the frontend falls
    # back to its local Lucide registry keyed by ``type_id``.
    # When set, the frontend renders the custom brand icon from
    # ``<Icon name={icon_name} />`` tinted with ``brand_color``.
    icon_name: str | None = None
    brand_color: str | None = None


class NodeListResponse(BaseModel):
    nodes: list[NodeDefinitionResponse]
    categories: list[str]
    total: int


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _port_to_response(port: PortDefinition) -> PortResponse:
    return PortResponse(
        id=port.id,
        direction=port.direction.value,
        data_type=port.data_type.value,
        required=port.required,
        multiple=port.multiple,
        description=port.description,
    )


def _definition_to_response(
    definition: NodeDefinition,
) -> NodeDefinitionResponse:
    return NodeDefinitionResponse(
        type_id=definition.type_id,
        version=definition.version,
        name=definition.name,
        category=definition.category,
        description=definition.description,
        input_ports=[
            _port_to_response(p) for p in definition.input_ports
        ],
        output_ports=[
            _port_to_response(p) for p in definition.output_ports
        ],
        input_schema=dict(definition.input_schema or {}),
        output_schema=dict(definition.output_schema or {}),
        ui_schema=dict(definition.ui_schema or {}),
        capabilities=list(definition.capabilities),
        supports_retry=definition.supports_retry,
        supports_timeout=definition.supports_timeout,
        requires_credentials=definition.requires_credentials,
        icon_name=definition.icon_name,
        brand_color=definition.brand_color,
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=NodeListResponse,
    summary="List node definitions",
)
async def list_nodes_endpoint(
    category: str | None = Query(
        default=None,
        description=(
            "Filter to a specific category (e.g. 'core', 'trigger')."
        ),
    ),
    latest_only: bool = Query(
        default=True,
        description=(
            "When true (default), return only the latest version "
            "of each type_id. When false, return every version."
        ),
    ),
    catalog: NodeCatalog = Depends(get_runtime_catalog),
) -> NodeListResponse:
    """List registered node definitions.

    Sorted by ``(category, type_id, version)`` so the frontend can
    render a stable order without re-sorting.
    """
    if latest_only:
        definitions = list(catalog.list_latest())
    else:
        definitions = list(catalog.list_all())

    if category is not None:
        definitions = [
            d for d in definitions if d.category == category
        ]

    definitions.sort(key=lambda d: (d.category, d.type_id, d.version))

    return NodeListResponse(
        nodes=[_definition_to_response(d) for d in definitions],
        categories=list(catalog.categories()),
        total=len(definitions),
    )


@router.get(
    "/categories",
    response_model=list[str],
    summary="List distinct node categories",
)
async def list_categories_endpoint(
    catalog: NodeCatalog = Depends(get_runtime_catalog),
) -> list[str]:
    return list(catalog.categories())


@router.get(
    "/{type_id}",
    response_model=NodeDefinitionResponse,
    summary="Get one node definition",
)
async def get_node_endpoint(
    type_id: str,
    version: int | None = Query(
        default=None,
        ge=1,
        description=(
            "Specific definition version. When omitted, the latest "
            "registered version is returned."
        ),
    ),
    catalog: NodeCatalog = Depends(get_runtime_catalog),
) -> NodeDefinitionResponse:
    if version is not None:
        definition = catalog.try_get_definition(type_id, version)
        if definition is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "error": "not_found",
                    "message": (
                        f"Node definition "
                        f"{type_id!r}@{version} is not registered."
                    ),
                },
            )
        return _definition_to_response(definition)

    candidates = [
        d for d in catalog.list_all() if d.type_id == type_id
    ]
    if not candidates:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "error": "not_found",
                "message": (
                    f"Node type {type_id!r} is not registered."
                ),
            },
        )
    latest = max(candidates, key=lambda d: d.version)
    return _definition_to_response(latest)


__all__ = ["router"]
