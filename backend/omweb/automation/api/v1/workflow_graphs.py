# backend/omweb/automation/api/v1/workflow_graphs.py

"""HTTP endpoints for V2 workflow graphs.

Mounted under ``/api/automation/v2/workflows`` by ``api/v2/router.py``:

    GET   /{automation_id}/graph                  read current graph
    PUT   /{automation_id}/graph                  save a new graph version
    POST  /{automation_id}/validate               validate only (no save)
    POST  /{automation_id}/test                   execute with test input
    POST  /{automation_id}/graph/migrate-preview  preview V1 → V2
    POST  /{automation_id}/graph/migrate          commit V1 → V2

V1 workflows are transparently converted to V2 on read. Writes
always create a NEW V2 version. The existing V1 editor keeps working
on its own endpoints — no behavior change for existing automations.

Transactions: the endpoint owns the commit boundary. Repository
methods flush but do not commit (per SRP-001). The V2 write path
bypasses ``SqlWorkflowRepository.add_version`` (which requires V1
steps) and inserts the version + nodes + edges directly against the
ORM models.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    status,
)
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.models.workflow import (
    WorkflowDefinitionModel,
    WorkflowVersionModel,
)
from omweb.automation.adapters.persistence.models.workflow_graph import (
    WorkflowEdgeModel,
    WorkflowNodeModel,
)
from omweb.automation.adapters.persistence.repositories.graph_repository import (
    SqlGraphRepository,
)
from omweb.automation.adapters.persistence.repositories.run_graph_state_repo import (
    SqlGraphStateStore,
)
from omweb.automation.adapters.persistence.repositories.workflow_repo import (
    SqlWorkflowRepository,
)
from omweb.automation.api.v1.deps import get_db_config
from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.runtime_catalog import (
    get_runtime_catalog,
)
from omweb.automation.application.workflows.graph_compile import (
    compile_graph,
)
from omweb.automation.application.workflows.graph_executor import (
    GraphExecutor,
    InMemoryGraphStateStore,
)
from omweb.automation.application.workflows.legacy_adapter import (
    MigrationError,
    convert_version_to_graph,
)
from omweb.automation.domain.execution.graph_run_state import (
    GraphRunState,
)
from omweb.automation.domain.workflow.graph_definition import (
    CURRENT_SCHEMA_VERSION,
    WorkflowGraph,
    new_workflow_graph,
)
from omweb.automation.domain.workflow.graph_edge import GraphEdge
from omweb.automation.domain.workflow.graph_node import (
    GraphNode,
    NodePosition,
)
from omweb.automation.domain.workflow.graph_validation import (
    GraphIssue,
    Severity,
    validate_graph,
)
from omweb.automation.shared.clock import SystemClock, to_iso
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import (
    ConcurrencyError,
    ValidationError,
)
from omweb.automation.shared.ids import new_id


router = APIRouter(tags=["automation-workflow-graphs-v2"])


# ---------------------------------------------------------------------------
# Pydantic payloads
# ---------------------------------------------------------------------------


class PositionPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x: float
    y: float


class GraphNodePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(..., min_length=1, max_length=120)
    type_id: str = Field(..., min_length=1, max_length=120)
    version: int = Field(default=1, ge=1)
    position: PositionPayload
    parameters: dict[str, Any] = Field(default_factory=dict)
    credential_refs: dict[str, str] = Field(default_factory=dict)
    retry: dict[str, Any] | None = None
    timeout_seconds: int = Field(default=0, ge=0)
    disabled: bool = False


class GraphEdgePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(..., min_length=1, max_length=160)
    source: str = Field(..., min_length=1, max_length=120)
    source_handle: str = Field(..., min_length=1, max_length=120)
    target: str = Field(..., min_length=1, max_length=120)
    target_handle: str = Field(..., min_length=1, max_length=120)
    label: str = Field(default="", max_length=200)


class WorkflowGraphPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: int = Field(default=CURRENT_SCHEMA_VERSION, ge=1)
    nodes: list[GraphNodePayload] = Field(..., min_length=1)
    edges: list[GraphEdgePayload] = Field(default_factory=list)
    ui: dict[str, Any] = Field(default_factory=dict)


class GraphResponse(BaseModel):
    """Serialized WorkflowGraph for the frontend.

    ``automation_id`` and ``is_v1_migrated`` are conveniences for the
    UI: the frontend needs to know which automation the graph belongs
    to (for subsequent PUTs), and whether the graph is a V1 row that
    was derived on read (so the UI can offer an upgrade prompt).
    """

    id: str
    definition_id: str
    automation_id: str
    version: int
    schema_version: int
    nodes: list[GraphNodePayload]
    edges: list[GraphEdgePayload]
    ui: dict[str, Any]
    created_by: str
    created_at: str
    is_v1_migrated: bool


class ValidateResponse(BaseModel):
    valid: bool
    findings: list[dict[str, Any]]


class TestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    graph: WorkflowGraphPayload
    input_data: dict[str, Any] = Field(default_factory=dict)
    timeout_seconds: int = Field(default=60, ge=1, le=300)


class NodeStateSnapshot(BaseModel):
    status: str
    attempt: int
    output: dict[str, Any] | None = None
    selected_outputs: list[str] = Field(default_factory=list)
    error: dict[str, Any] | None = None


class TestResponse(BaseModel):
    status: str
    lifecycle: str | None = None
    failure_reason: dict[str, Any] | None = None
    run_id: str | None = None
    node_states: dict[str, NodeStateSnapshot] = Field(
        default_factory=dict
    )
    findings: list[dict[str, Any]] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Conversions
# ---------------------------------------------------------------------------


def _payload_node_to_domain(p: GraphNodePayload) -> GraphNode:
    return GraphNode(
        id=p.id,
        type_id=p.type_id,
        version=p.version,
        position=NodePosition(x=p.position.x, y=p.position.y),
        parameters=dict(p.parameters),
        credential_refs=dict(p.credential_refs),
        retry=dict(p.retry) if p.retry is not None else None,
        timeout_seconds=p.timeout_seconds,
        disabled=p.disabled,
    )


def _payload_edge_to_domain(p: GraphEdgePayload) -> GraphEdge:
    return GraphEdge(
        id=p.id,
        source=p.source,
        source_handle=p.source_handle,
        target=p.target,
        target_handle=p.target_handle,
        label=p.label,
    )


def _domain_node_to_payload(n: GraphNode) -> GraphNodePayload:
    return GraphNodePayload(
        id=n.id,
        type_id=n.type_id,
        version=n.version,
        position=PositionPayload(
            x=n.position.x, y=n.position.y
        ),
        parameters=dict(n.parameters),
        credential_refs=dict(n.credential_refs),
        retry=dict(n.retry) if n.retry is not None else None,
        timeout_seconds=n.timeout_seconds,
        disabled=n.disabled,
    )


def _domain_edge_to_payload(e: GraphEdge) -> GraphEdgePayload:
    return GraphEdgePayload(
        id=e.id,
        source=e.source,
        source_handle=e.source_handle,
        target=e.target,
        target_handle=e.target_handle,
        label=e.label,
    )


def _graph_to_response(
    graph: WorkflowGraph,
    *,
    automation_id: str,
    is_v1_migrated: bool,
) -> GraphResponse:
    return GraphResponse(
        id=graph.id,
        definition_id=graph.definition_id,
        automation_id=automation_id,
        version=graph.version,
        schema_version=graph.schema_version,
        nodes=[_domain_node_to_payload(n) for n in graph.nodes],
        edges=[_domain_edge_to_payload(e) for e in graph.edges],
        ui=dict(graph.ui or {}),
        created_by=graph.created_by,
        created_at=graph.created_at,
        is_v1_migrated=is_v1_migrated,
    )


def _finding_to_dict(f: GraphIssue) -> dict[str, Any]:
    return {
        "code": f.code,
        "severity": f.severity.value,
        "message": f.message,
        "node_id": f.node_id,
        "edge_id": f.edge_id,
    }


def _http_400_from_validation(exc: ValidationError) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail={
            "error": exc.code,
            "message": str(exc),
            "extra": exc.extra or {},
        },
    )


# ---------------------------------------------------------------------------
# Write helpers
# ---------------------------------------------------------------------------


async def _get_or_create_definition_row(
    session: AsyncSession,
    *,
    automation_id: str,
    name: str | None,
    now_iso: str,
) -> WorkflowDefinitionModel:
    """Return the existing definition row for ``automation_id``,
    or insert a new one.

    A workflow definition is a 1:1 child of an automation. The
    parent MUST exist before we can create the child — the FK on
    ``workflow_definitions.automation_id`` enforces this at the
    DB level, and we check it explicitly here so the failure mode
    is a clean 404 (rather than a wrapped ``IntegrityError`` that
    the API surfaces as a 500).

    UNIQUE on ``automation_id`` guarantees at most one row. A
    concurrent create would race — the flush below surfaces an
    IntegrityError, which the caller translates to a 409.
    """
    # Verify the parent automation exists. Query only the id column
    # to avoid loading the full row.
    from omweb.automation.adapters.persistence.models.automation import (
        AutomationModel,
    )

    automation_exists = await session.execute(
        select(AutomationModel.id).where(
            AutomationModel.id == automation_id
        )
    )
    if automation_exists.scalar_one_or_none() is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "error": "automation_not_found",
                "message": (
                    f"Automation {automation_id!r} does not exist. "
                    f"Create the automation before saving its "
                    f"workflow graph. Use POST /api/automation/v1/"
                    f"automations to create one."
                ),
            },
        )

    stmt = select(WorkflowDefinitionModel).where(
        WorkflowDefinitionModel.automation_id == automation_id
    )
    existing = (
        await session.execute(stmt)
    ).scalar_one_or_none()
    if existing is not None:
        return existing

    row = WorkflowDefinitionModel(
        id=new_id(),
        automation_id=automation_id,
        name=name or f"Workflow for {automation_id}",
        current_version=0,
        created_at=now_iso,
        updated_at=now_iso,
    )
    session.add(row)
    await session.flush()
    return row


async def _persist_graph_version(
    session: AsyncSession,
    *,
    definition_row: WorkflowDefinitionModel,
    graph: WorkflowGraph,
) -> None:
    """Insert version + nodes + edges for a V2 graph. Caller commits.

    Bypasses ``SqlWorkflowRepository.add_version`` (which requires V1
    steps) and writes the ORM models directly. This is the canonical
    V2 write path — the same code will power the migration endpoint.
    """
    version_row = WorkflowVersionModel(
        id=graph.id,
        definition_id=graph.definition_id,
        version=graph.version,
        created_by=graph.created_by,
        created_at=graph.created_at,
        schema_version=CURRENT_SCHEMA_VERSION,
        metadata_json=json.dumps(
            {"ui": graph.ui or {}},
            ensure_ascii=False,
            sort_keys=True,
        ),
    )
    session.add(version_row)

    for idx, node in enumerate(graph.nodes):
        session.add(
            WorkflowNodeModel(
                workflow_version_id=graph.id,
                node_id=node.id,
                type_id=node.type_id,
                node_version=node.version,
                position_x=node.position.x,
                position_y=node.position.y,
                parameters_json=json.dumps(
                    node.parameters or {},
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                credential_refs_json=json.dumps(
                    node.credential_refs or {},
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                retry_json=(
                    json.dumps(
                        node.retry,
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                    if node.retry is not None
                    else None
                ),
                timeout_seconds=node.timeout_seconds,
                disabled=node.disabled,
                order_index=idx,
            )
        )

    for idx, edge in enumerate(graph.edges):
        session.add(
            WorkflowEdgeModel(
                workflow_version_id=graph.id,
                edge_id=edge.id,
                source_node_id=edge.source,
                source_handle=edge.source_handle,
                target_node_id=edge.target,
                target_handle=edge.target_handle,
                label=edge.label,
                order_index=idx,
            )
        )

    definition_row.current_version = graph.version
    definition_row.updated_at = graph.created_at
    await session.flush()


# ---------------------------------------------------------------------------
# Read endpoint
# ---------------------------------------------------------------------------


@router.get(
    "/{automation_id}/graph",
    response_model=GraphResponse,
    summary="Read the current workflow graph",
)
async def get_workflow_graph_endpoint(
    automation_id: str,
    version: int | None = Query(
        default=None,
        ge=1,
        description=(
            "Specific version. When omitted, the current (latest) "
            "version of the definition is returned."
        ),
    ),
    db: DatabaseConfig = Depends(get_db_config),
) -> GraphResponse:
    """Return a ``WorkflowGraph`` regardless of whether the
    underlying version row is stored as V1 (steps) or V2
    (nodes/edges).

    For V1 versions the response carries ``is_v1_migrated=True`` so
    the frontend can offer an upgrade prompt.
    """
    async with db.session_factory() as sess:
        workflow_repo = SqlWorkflowRepository(sess)
        definition = await workflow_repo.get_definition_by_automation(
            automation_id
        )
        if definition is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "error": "not_found",
                    "message": (
                        f"No workflow definition for automation "
                        f"{automation_id!r}."
                    ),
                },
            )

        target_version = (
            version if version is not None
            else definition.current_version
        )

        graph_repo = SqlGraphRepository(sess)
        try:
            graph = await graph_repo.load_graph(
                definition.id, target_version
            )
        except MigrationError as exc:
            raise _http_400_from_validation(exc) from exc

    if graph is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "error": "not_found",
                "message": (
                    f"Workflow version {automation_id}@"
                    f"{target_version} not found."
                ),
            },
        )

    is_v1 = graph.schema_version != CURRENT_SCHEMA_VERSION
    return _graph_to_response(
        graph,
        automation_id=automation_id,
        is_v1_migrated=is_v1,
    )


# ---------------------------------------------------------------------------
# Write endpoint
# ---------------------------------------------------------------------------


@router.put(
    "/{automation_id}/graph",
    response_model=GraphResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Save a new workflow graph version",
)
async def put_workflow_graph_endpoint(
    automation_id: str,
    payload: WorkflowGraphPayload,
    actor: str = Query(
        default="operator",
        min_length=1,
        max_length=200,
    ),
    db: DatabaseConfig = Depends(get_db_config),
    catalog: NodeCatalog = Depends(get_runtime_catalog),
) -> GraphResponse:
    """Validate and persist a new V2 version.

    The automation's ``workflow_version`` pointer is NOT updated —
    publishing is a separate Phase-8 operation. This endpoint is a
    draft-save: the graph becomes readable via
    ``GET /{automation_id}/graph?version=N`` immediately, but new
    runs continue to use whatever version the automation already
    points at.
    """
    now_iso = to_iso(SystemClock().now())

    async with db.session_factory() as sess:
        try:
            definition_row = await _get_or_create_definition_row(
                sess,
                automation_id=automation_id,
                name=None,
                now_iso=now_iso,
            )
            next_version = (definition_row.current_version or 0) + 1

            nodes = tuple(
                _payload_node_to_domain(n) for n in payload.nodes
            )
            edges = tuple(
                _payload_edge_to_domain(e) for e in payload.edges
            )

            graph = new_workflow_graph(
                definition_id=definition_row.id,
                version=next_version,
                nodes=list(nodes),
                edges=list(edges),
                created_by=actor,
                now_iso=now_iso,
                ui=dict(payload.ui or {}),
            )

            # Validate before persisting.
            findings = validate_graph(graph, catalog)
            errors = [
                f for f in findings if f.severity == Severity.ERROR
            ]
            if errors:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={
                        "error": "validation_failed",
                        "message": (
                            "Graph validation failed; nothing was "
                            "saved."
                        ),
                        "findings": [
                            _finding_to_dict(f) for f in errors
                        ],
                    },
                )

            await _persist_graph_version(
                sess,
                definition_row=definition_row,
                graph=graph,
            )
            await sess.commit()
        except HTTPException:
            await sess.rollback()
            raise
        except MigrationError as exc:
            await sess.rollback()
            raise _http_400_from_validation(exc) from exc
        except ConcurrencyError as exc:
            await sess.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "error": exc.code,
                    "message": str(exc),
                    "extra": exc.extra or {},
                },
            ) from exc
        except ValidationError as exc:
            await sess.rollback()
            raise _http_400_from_validation(exc) from exc
        except Exception as exc:
            await sess.rollback()
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail={
                    "error": "internal_error",
                    "message": str(exc),
                },
            ) from exc

    return _graph_to_response(
        graph,
        automation_id=automation_id,
        is_v1_migrated=False,
    )


# ---------------------------------------------------------------------------
# Validation endpoint
# ---------------------------------------------------------------------------


@router.post(
    "/{automation_id}/validate",
    response_model=ValidateResponse,
    summary="Validate a graph without saving",
)
async def validate_workflow_graph_endpoint(
    automation_id: str,
    payload: WorkflowGraphPayload,
    catalog: NodeCatalog = Depends(get_runtime_catalog),
) -> ValidateResponse:
    """Run semantic validation and return every finding.

    Never raises on validation errors — returns ``valid=False`` with
    the findings list instead. This is the endpoint the frontend
    calls before PUT to surface issues in the ValidationPanel.

    ``automation_id`` is accepted for parity with the PUT endpoint
    but is not used by validation today. Reserved for future
    per-automation policy checks.
    """
    _ = automation_id  # Reserved for policy checks.
    try:
        nodes = tuple(
            _payload_node_to_domain(n) for n in payload.nodes
        )
        edges = tuple(
            _payload_edge_to_domain(e) for e in payload.edges
        )
        graph = new_workflow_graph(
            definition_id="__validation__",
            version=1,
            nodes=list(nodes),
            edges=list(edges),
            created_by="validator",
            now_iso=to_iso(SystemClock().now()),
            ui=dict(payload.ui or {}),
        )
    except ValidationError as exc:
        return ValidateResponse(
            valid=False,
            findings=[
                {
                    "code": exc.code,
                    "severity": "error",
                    "message": str(exc),
                    "node_id": None,
                    "edge_id": None,
                }
            ],
        )

    findings = validate_graph(graph, catalog)
    error_findings = [
        f for f in findings if f.severity == Severity.ERROR
    ]
    return ValidateResponse(
        valid=len(error_findings) == 0,
        findings=[_finding_to_dict(f) for f in findings],
    )


# ---------------------------------------------------------------------------
# Test endpoint
# ---------------------------------------------------------------------------


@router.post(
    "/{automation_id}/test",
    response_model=TestResponse,
    summary="Execute a graph against test input (synchronous)",
)
async def test_workflow_graph_endpoint(
    automation_id: str,
    payload: TestRequest,
    catalog: NodeCatalog = Depends(get_runtime_catalog),
) -> TestResponse:
    """Execute the graph synchronously against ``input_data``.

    NOT durable — uses ``InMemoryGraphStateStore`` so nothing is
    persisted. The run ID returned is a test-only identifier that
    cannot be resumed or cancelled through the runs API.

    Side-effect warning: this endpoint uses the REAL NodeExecutors.
    A node that performs an external action (HTTP, Telegram, ...)
    WILL fire that action during a test run. When side-effecting
    nodes are added, a ``dry_run`` flag will be introduced.
    """
    _ = automation_id  # Reserved for policy checks.
    now_iso = to_iso(SystemClock().now())

    # Build the graph for validation + execution.
    try:
        nodes = tuple(
            _payload_node_to_domain(n) for n in payload.graph.nodes
        )
        edges = tuple(
            _payload_edge_to_domain(e) for e in payload.graph.edges
        )
        graph = new_workflow_graph(
            definition_id="__test__",
            version=1,
            nodes=list(nodes),
            edges=list(edges),
            created_by="tester",
            now_iso=now_iso,
            ui=dict(payload.graph.ui or {}),
        )
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": exc.code,
                "message": str(exc),
                "extra": exc.extra or {},
            },
        ) from exc

    findings = validate_graph(graph, catalog)
    errors = [f for f in findings if f.severity == Severity.ERROR]
    if errors:
        return TestResponse(
            status="validation_failed",
            lifecycle=None,
            failure_reason=None,
            run_id=None,
            node_states={},
            findings=[_finding_to_dict(f) for f in errors],
        )

    try:
        compiled = compile_graph(graph, catalog)
    except ValidationError as exc:
        raise _http_400_from_validation(exc) from exc

    run_id = f"test-{new_id()}"
    store = InMemoryGraphStateStore()
    executor = GraphExecutor(catalog=catalog, state_store=store)

    import asyncio as _asyncio

    try:
        state: GraphRunState = await _asyncio.wait_for(
            executor.execute(
                graph=compiled,
                run_id=run_id,
                initial_data=dict(payload.input_data or {}),
                now_fn=lambda: to_iso(SystemClock().now()),
            ),
            timeout=payload.timeout_seconds,
        )
    except _asyncio.TimeoutError:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail={
                "error": "test_timeout",
                "message": (
                    f"Test execution exceeded "
                    f"{payload.timeout_seconds}s."
                ),
            },
        ) from None

    return TestResponse(
        status=state.lifecycle.value,
        lifecycle=state.lifecycle.value,
        failure_reason=state.failure_reason,
        run_id=run_id,
        node_states={
            nid: NodeStateSnapshot(
                status=ns.status.value,
                attempt=ns.attempt,
                output=ns.output,
                selected_outputs=list(ns.selected_outputs),
                error=ns.error,
            )
            for nid, ns in state.node_states.items()
        },
        findings=[],
    )


# ---------------------------------------------------------------------------
# Migration endpoints
# ---------------------------------------------------------------------------


@router.post(
    "/{automation_id}/graph/migrate-preview",
    response_model=GraphResponse,
    summary="Preview the V1 → V2 migration",
)
async def migrate_preview_endpoint(
    automation_id: str,
    version: int | None = Query(
        default=None,
        ge=1,
        description=(
            "V1 version to preview. Defaults to the current "
            "definition version."
        ),
    ),
    db: DatabaseConfig = Depends(get_db_config),
) -> GraphResponse:
    """Return the V2 graph derived from the automation's V1
    version WITHOUT persisting anything.

    Deterministic: same V1 input → identical V2 output across runs.
    """
    async with db.session_factory() as sess:
        workflow_repo = SqlWorkflowRepository(sess)
        definition = await workflow_repo.get_definition_by_automation(
            automation_id
        )
        if definition is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "error": "not_found",
                    "message": (
                        f"No workflow definition for automation "
                        f"{automation_id!r}."
                    ),
                },
            )
        target_version = (
            version if version is not None
            else definition.current_version
        )
        v1 = await workflow_repo.get_version(
            definition.id, target_version
        )

    if v1 is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "error": "not_found",
                "message": (
                    f"Workflow version {automation_id}@"
                    f"{target_version} not found."
                ),
            },
        )

    try:
        graph = convert_version_to_graph(v1)
    except MigrationError as exc:
        raise _http_400_from_validation(exc) from exc

    return _graph_to_response(
        graph,
        automation_id=automation_id,
        is_v1_migrated=True,
    )


@router.post(
    "/{automation_id}/graph/migrate",
    response_model=GraphResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Persist a V1 → V2 migration as a new version",
)
async def migrate_commit_endpoint(
    automation_id: str,
    version: int | None = Query(
        default=None,
        ge=1,
    ),
    actor: str = Query(
        default="operator",
        min_length=1,
        max_length=200,
    ),
    db: DatabaseConfig = Depends(get_db_config),
    catalog: NodeCatalog = Depends(get_runtime_catalog),
) -> GraphResponse:
    """Persist the V2 graph derived from the automation's V1
    version as a NEW version row.

    The V1 version row is NOT modified. ``automation.workflow_version``
    is NOT updated (publishing is a Phase-8 concern).
    """
    now_iso = to_iso(SystemClock().now())

    async with db.session_factory() as sess:
        try:
            workflow_repo = SqlWorkflowRepository(sess)
            definition = await workflow_repo.get_definition_by_automation(
                automation_id
            )
            if definition is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={
                        "error": "not_found",
                        "message": (
                            f"No workflow definition for automation "
                            f"{automation_id!r}."
                        ),
                    },
                )
            source_version = (
                version if version is not None
                else definition.current_version
            )
            v1 = await workflow_repo.get_version(
                definition.id, source_version
            )
            if v1 is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={
                        "error": "not_found",
                        "message": (
                            f"Workflow version {automation_id}@"
                            f"{source_version} not found."
                        ),
                    },
                )

            try:
                derived = convert_version_to_graph(
                    v1,
                    created_by=actor,
                    now_iso=now_iso,
                )
            except MigrationError as exc:
                raise _http_400_from_validation(exc) from exc

            definition_row = await _get_or_create_definition_row(
                sess,
                automation_id=automation_id,
                name=definition.name,
                now_iso=now_iso,
            )
            next_version = (definition_row.current_version or 0) + 1

            graph = new_workflow_graph(
                definition_id=definition_row.id,
                version=next_version,
                nodes=list(derived.nodes),
                edges=list(derived.edges),
                created_by=actor,
                now_iso=now_iso,
                ui=dict(derived.ui or {}),
            )

            findings = validate_graph(graph, catalog)
            errors = [
                f for f in findings if f.severity == Severity.ERROR
            ]
            if errors:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={
                        "error": "validation_failed",
                        "message": (
                            "Migrated graph failed validation; "
                            "nothing was saved."
                        ),
                        "findings": [
                            _finding_to_dict(f) for f in errors
                        ],
                    },
                )

            await _persist_graph_version(
                sess,
                definition_row=definition_row,
                graph=graph,
            )
            await sess.commit()
        except HTTPException:
            await sess.rollback()
            raise
        except ConcurrencyError as exc:
            await sess.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "error": exc.code,
                    "message": str(exc),
                    "extra": exc.extra or {},
                },
            ) from exc
        except ValidationError as exc:
            await sess.rollback()
            raise _http_400_from_validation(exc) from exc
        except Exception as exc:
            await sess.rollback()
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail={
                    "error": "internal_error",
                    "message": str(exc),
                },
            ) from exc

    return _graph_to_response(
        graph,
        automation_id=automation_id,
        is_v1_migrated=False,
    )


__all__ = ["router"]
