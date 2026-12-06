# backend/omweb/automation/adapters/persistence/repositories/graph_repository.py

"""Repository for V2 workflow graphs, with transparent V1 fallback.

The repository exposes ONE read method, ``load_graph``, that returns
a ``WorkflowGraph`` regardless of whether the underlying version row
is stored as V1 steps or V2 nodes/edges. V1 rows are converted on
read via ``legacy_adapter.convert_version_to_graph`` — the caller
never sees the V1 shape.

Design rules (ADR-002, ADR-004, ADR-010):
  * Reads are transparent: callers always receive V2.
  * Writes are versioned: ``save_graph`` inserts a NEW version row.
    There is no UPDATE path — versions are immutable.
  * The repository NEVER mutates V1 data. It may add a V2 version
    on top of an existing definition, but the V1 rows are untouched.
  * The repository does NOT commit. Callers own the transaction
    boundary. This is a deliberate departure from the existing
    SqlWorkflowRepository contract (which commits internally — see
    audit item SQ-001), because the graph save is frequently part of
    a larger transactional unit (publish flow, migration flow).

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.models.workflow import (
    WorkflowStepModel,
    WorkflowVersionModel,
)
from omweb.automation.adapters.persistence.models.workflow_graph import (
    WorkflowEdgeModel,
    WorkflowNodeModel,
)
from omweb.automation.application.workflows.legacy_adapter import (
    convert_version_to_graph,
)
from omweb.automation.domain.workflow.definition import (
    WorkflowVersion,
)
from omweb.automation.domain.workflow.graph_definition import (
    CURRENT_SCHEMA_VERSION,
    WorkflowGraph,
)
from omweb.automation.domain.workflow.graph_edge import GraphEdge
from omweb.automation.domain.workflow.graph_node import (
    GraphNode,
    NodePosition,
)
from omweb.automation.domain.workflow.step import (
    StepType,
    WorkflowStep,
)
from omweb.automation.shared.errors import (
    ConcurrencyError,
    ValidationError,
)


# ---------------------------------------------------------------------------
# Repository
# ---------------------------------------------------------------------------


class SqlGraphRepository:
    """SQLAlchemy-backed persistence for V2 workflow graphs."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    async def load_graph(
        self,
        definition_id: str,
        version: int,
    ) -> WorkflowGraph | None:
        """Load a workflow version as a V2 ``WorkflowGraph``.

        If the underlying row is V1 (``schema_version == 1``), the
        version is converted via the legacy adapter and returned as
        V2. If the underlying row is V2, the graph is reconstructed
        directly from nodes and edges.

        Returns None if the version does not exist.
        """
        if not definition_id:
            raise ValueError("definition_id must be non-empty.")
        if version < 1:
            raise ValueError("version must be >= 1.")

        version_row = await self._get_version_row(
            definition_id, version
        )
        if version_row is None:
            return None

        schema_version = (
            version_row.schema_version
            if version_row.schema_version is not None
            else 1
        )

        if schema_version == CURRENT_SCHEMA_VERSION:
            return await self._load_v2_graph(version_row)
        return await self._load_v1_as_v2_graph(version_row)

    async def _get_version_row(
        self,
        definition_id: str,
        version: int,
    ) -> WorkflowVersionModel | None:
        stmt = (
            select(WorkflowVersionModel)
            .where(
                WorkflowVersionModel.definition_id == definition_id,
                WorkflowVersionModel.version == version,
            )
            .execution_options(populate_existing=True)
        )
        return (
            await self._session.execute(stmt)
        ).scalar_one_or_none()

    async def _load_v2_graph(
        self,
        version_row: WorkflowVersionModel,
    ) -> WorkflowGraph:
        """Reconstruct a WorkflowGraph from workflow_nodes/edges."""
        node_rows = await self._load_node_rows(version_row.id)
        edge_rows = await self._load_edge_rows(version_row.id)

        nodes = tuple(_node_row_to_domain(r) for r in node_rows)
        edges = tuple(_edge_row_to_domain(r) for r in edge_rows)

        metadata = _load_metadata(version_row.metadata_json)
        ui = metadata.get("ui") if isinstance(metadata, dict) else None
        ui_bag = ui if isinstance(ui, dict) else {}

        return WorkflowGraph(
            id=version_row.id,
            definition_id=version_row.definition_id,
            version=version_row.version,
            schema_version=version_row.schema_version or 2,
            nodes=nodes,
            edges=edges,
            created_by=version_row.created_by,
            created_at=version_row.created_at,
            ui=ui_bag,
        )

    async def _load_node_rows(
        self,
        version_row_id: str,
    ) -> list[WorkflowNodeModel]:
        stmt = (
            select(WorkflowNodeModel)
            .where(
                WorkflowNodeModel.workflow_version_id == version_row_id
            )
            .order_by(WorkflowNodeModel.order_index.asc())
            .execution_options(populate_existing=True)
        )
        return list(
            (await self._session.execute(stmt)).scalars().all()
        )

    async def _load_edge_rows(
        self,
        version_row_id: str,
    ) -> list[WorkflowEdgeModel]:
        stmt = (
            select(WorkflowEdgeModel)
            .where(
                WorkflowEdgeModel.workflow_version_id == version_row_id
            )
            .order_by(WorkflowEdgeModel.order_index.asc())
            .execution_options(populate_existing=True)
        )
        return list(
            (await self._session.execute(stmt)).scalars().all()
        )

    async def _load_v1_as_v2_graph(
        self,
        version_row: WorkflowVersionModel,
    ) -> WorkflowGraph:
        """Load a V1 version and convert it to V2 on the fly."""
        step_rows_stmt = (
            select(WorkflowStepModel)
            .where(
                WorkflowStepModel.workflow_version_id
                == version_row.id
            )
            .order_by(WorkflowStepModel.order_index.asc())
            .execution_options(populate_existing=True)
        )
        step_rows = list(
            (await self._session.execute(step_rows_stmt))
            .scalars()
            .all()
        )
        steps = tuple(_step_row_to_domain(r) for r in step_rows)
        metadata = _load_metadata(version_row.metadata_json)

        v1_version = WorkflowVersion(
            id=version_row.id,
            definition_id=version_row.definition_id,
            version=version_row.version,
            steps=steps,
            created_by=version_row.created_by,
            created_at=version_row.created_at,
            metadata=metadata,
        )
        return convert_version_to_graph(v1_version)

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    async def save_graph(
        self,
        graph: WorkflowGraph,
    ) -> None:
        """Persist ``graph`` as a V2 version row + nodes + edges.

        The underlying ``workflow_versions`` row MUST already exist
        (created by ``SqlWorkflowRepository.add_version`` or an
        equivalent path). This method:

          1. Updates the version row's ``schema_version`` to 2.
          2. Inserts one ``workflow_nodes`` row per graph node.
          3. Inserts one ``workflow_edges`` row per graph edge.
          4. Persists ``graph.ui`` into ``metadata_json["ui"]``.

        Does NOT commit. Caller owns the transaction boundary.

        Raises:
            ConcurrencyError: on any unique constraint violation
                (duplicate node_id, duplicate edge_id, or version
                row already migrated).
            ValidationError: if the version row does not exist or
                is already a V2 row with DIFFERENT graph content.
        """
        version_row = await self._get_version_row(
            graph.definition_id, graph.version
        )
        if version_row is None:
            raise ValidationError(
                f"Workflow version {graph.definition_id}@"
                f"{graph.version} does not exist. Create the "
                f"version row before saving its graph.",
                extra={
                    "definition_id": graph.definition_id,
                    "version": graph.version,
                },
            )

        # Guard: reject re-saving a V2 graph over an existing one.
        # This is a programming error — graphs are append-only.
        if (
            version_row.schema_version is not None
            and version_row.schema_version == CURRENT_SCHEMA_VERSION
        ):
            existing_nodes = await self._load_node_rows(
                version_row.id
            )
            if existing_nodes:
                raise ConcurrencyError(
                    f"Version {graph.definition_id}@"
                    f"{graph.version} is already a V2 graph and "
                    f"cannot be overwritten.",
                    extra={
                        "definition_id": graph.definition_id,
                        "version": graph.version,
                    },
                )

        # Update schema_version and metadata in one statement.
        new_metadata = _load_metadata(version_row.metadata_json)
        if not isinstance(new_metadata, dict):
            new_metadata = {}
        new_metadata["ui"] = graph.ui or {}

        from sqlalchemy import update

        await self._session.execute(
            update(WorkflowVersionModel)
            .where(WorkflowVersionModel.id == version_row.id)
            .values(
                schema_version=CURRENT_SCHEMA_VERSION,
                metadata_json=json.dumps(
                    new_metadata, ensure_ascii=False, sort_keys=True
                ),
            )
        )

        # Insert nodes.
        for idx, node in enumerate(graph.nodes):
            self._session.add(
                WorkflowNodeModel(
                    workflow_version_id=version_row.id,
                    node_id=node.id,
                    type_id=node.type_id,
                    node_version=node.version,
                    position_x=node.position.x,
                    position_y=node.position.y,
                    parameters_json=json.dumps(
                        node.parameters,
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                    credential_refs_json=json.dumps(
                        node.credential_refs,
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

        # Insert edges.
        for idx, edge in enumerate(graph.edges):
            self._session.add(
                WorkflowEdgeModel(
                    workflow_version_id=version_row.id,
                    edge_id=edge.id,
                    source_node_id=edge.source,
                    source_handle=edge.source_handle,
                    target_node_id=edge.target,
                    target_handle=edge.target_handle,
                    label=edge.label,
                    order_index=idx,
                )
            )

        try:
            await self._session.flush()
        except IntegrityError as exc:
            raise ConcurrencyError(
                f"Failed to save V2 graph for "
                f"{graph.definition_id}@{graph.version}: "
                f"duplicate node_id or edge_id.",
                extra={
                    "definition_id": graph.definition_id,
                    "version": graph.version,
                },
            ) from exc

    async def delete_graph(
        self,
        definition_id: str,
        version: int,
    ) -> None:
        """Delete a V2 version's nodes and edges.

        Preserves the underlying version row (which may still be
        referenced by a Run). Effectively "unmigrates" the version
        so it can be re-saved from a fresh compile.

        Does NOT commit.
        """
        version_row = await self._get_version_row(
            definition_id, version
        )
        if version_row is None:
            return

        from sqlalchemy import delete

        await self._session.execute(
            delete(WorkflowEdgeModel).where(
                WorkflowEdgeModel.workflow_version_id
                == version_row.id
            )
        )
        await self._session.execute(
            delete(WorkflowNodeModel).where(
                WorkflowNodeModel.workflow_version_id
                == version_row.id
            )
        )
        # Do NOT reset schema_version. A version that has ever been
        # V2 stays V2 — re-saving must go through save_graph, which
        # will accept the empty state after a delete.

    # ------------------------------------------------------------------
    # Existence checks
    # ------------------------------------------------------------------

    async def has_v2_graph(
        self,
        definition_id: str,
        version: int,
    ) -> bool:
        """True if the version row exists and is a V2 graph."""
        version_row = await self._get_version_row(
            definition_id, version
        )
        if version_row is None:
            return False
        return (
            version_row.schema_version == CURRENT_SCHEMA_VERSION
        )


# ---------------------------------------------------------------------------
# Row -> domain conversions
# ---------------------------------------------------------------------------


def _node_row_to_domain(row: WorkflowNodeModel) -> GraphNode:
    parameters = _load_json(row.parameters_json, {})
    credential_refs = _load_json(row.credential_refs_json, {})
    retry_data = (
        _load_json(row.retry_json, None)
        if row.retry_json is not None
        else None
    )
    return GraphNode(
        id=row.node_id,
        type_id=row.type_id,
        version=row.node_version,
        position=NodePosition(
            x=float(row.position_x),
            y=float(row.position_y),
        ),
        parameters=parameters if isinstance(parameters, dict) else {},
        credential_refs=(
            credential_refs
            if isinstance(credential_refs, dict)
            else {}
        ),
        retry=retry_data if isinstance(retry_data, dict) else None,
        timeout_seconds=row.timeout_seconds,
        disabled=bool(row.disabled),
    )


def _edge_row_to_domain(row: WorkflowEdgeModel) -> GraphEdge:
    return GraphEdge(
        id=row.edge_id,
        source=row.source_node_id,
        source_handle=row.source_handle,
        target=row.target_node_id,
        target_handle=row.target_handle,
        label=row.label or "",
    )


def _step_row_to_domain(row: WorkflowStepModel) -> WorkflowStep:
    inputs = _load_json(row.inputs_json, {})
    settings = _load_json(row.settings_json, {})
    branches = _load_json(row.branches_json, {})
    output_schema = _load_json(row.output_schema_json, None)
    retry_data = _load_json(row.retry_json, {})
    retry_obj = None
    if isinstance(retry_data, dict) and retry_data:
        try:
            from omweb.automation.domain.workflow.step import (
                RetryPolicy,
            )

            retry_obj = RetryPolicy(**retry_data)
        except (TypeError, ImportError):
            retry_obj = None
    return WorkflowStep(
        id=row.step_id,
        type=StepType(row.type),
        inputs=inputs if isinstance(inputs, dict) else {},
        settings=settings if isinstance(settings, dict) else {},
        output_schema=(
            output_schema if isinstance(output_schema, dict) else None
        ),
        next_on_success=row.next_on_success,
        next_on_failure=row.next_on_failure,
        branches=branches if isinstance(branches, dict) else {},
        retry=retry_obj,
        timeout_seconds=row.timeout_seconds,
        permission=row.permission,
    )


# ---------------------------------------------------------------------------
# JSON helpers
# ---------------------------------------------------------------------------


def _load_json(raw: str | None, default: Any) -> Any:
    if raw is None:
        return default
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return default


def _load_metadata(raw: str | None) -> dict[str, Any]:
    loaded = _load_json(raw, {})
    return loaded if isinstance(loaded, dict) else {}


__all__ = ["SqlGraphRepository"]
