# backend/omweb/automation/domain/workflow/graph_definition.py

"""WorkflowGraph — the V2 executable representation of a workflow.

A ``WorkflowGraph`` is the schema-versioned container that replaces
(or, for V1 rows, is derived from) ``WorkflowVersion``. Every runtime
component (Graph Compiler, Graph Scheduler, Graph Executor) consumes
``WorkflowGraph`` — never ``WorkflowVersion`` directly. This is what
makes ADR-002 ("Graph is the source of truth") enforceable in code.

Design rules (Blueprint §7.1, §13, ADR-002, ADR-004, ADR-010):
  * Frozen value object. Editing means creating a new version.
  * ``schema_version`` discriminates V1 (derived via LegacyAdapter)
    from V2 (native).
  * The graph is validated structurally at construction (unique ids,
    no self-edges, all edge endpoints exist). Semantic validation
    (ports match, data types compatible, trigger presence, DAG-ness,
    reachability) lives in ``domain/workflow/graph_validation.py``
    (Phase 4) and is invoked by the Graph Compiler, not here.
  * The ``ui`` bag is opaque — the entity does not validate its
    contents. The frontend and the API layer own its schema.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from omweb.automation.domain.workflow.graph_edge import GraphEdge
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.shared.errors import ValidationError
from omweb.automation.shared.ids import new_id


# ---------------------------------------------------------------------------
# Schema version
# ---------------------------------------------------------------------------


CURRENT_SCHEMA_VERSION = 2
"""The schema version this module produces. V1 is derived on read."""


# ---------------------------------------------------------------------------
# WorkflowGraph
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WorkflowGraph:
    """Immutable executable representation of a workflow version.

    Attributes:
        id: UUIDv7 identifier of this specific graph version. Matches
            the underlying ``WorkflowVersion.id`` for V2 rows; for
            derived V1 graphs, the caller decides whether to assign a
            fresh id or preserve the version id.
        definition_id: FK to the owning ``WorkflowDefinition.id``.
        version: Monotonic version number, mirrors
            ``WorkflowDefinition.current_version`` semantics.
        schema_version: Discriminator. Must equal
            ``CURRENT_SCHEMA_VERSION`` for native V2 graphs. V1 graphs
            are converted to V2 before being passed to any runtime
            component, so this field is always 2 at execution time.
        nodes: Tuple of ``GraphNode``. Order is UI-only — the runtime
            derives execution order from edges. Constructors should
            preserve insertion order so the UI remains stable.
        edges: Tuple of ``GraphEdge``. Order is UI-only.
        ui: Opaque bag for canvas viewport, node annotations, and any
            other frontend-only state. Persisted verbatim in
            ``workflow_versions.metadata_json``. Never read by the
            runtime.
        created_by: Opaque actor identifier.
        created_at: ISO 8601 UTC string.

    Validation (structural only, at construction):
        * Non-empty ``id``, ``definition_id``, ``created_by``,
          ``created_at``.
        * ``version`` and ``schema_version`` are >= 1.
        * Every node id is unique.
        * Every edge id is unique.
        * Every edge endpoint references an existing node.
    """

    id: str
    definition_id: str
    version: int
    schema_version: int
    nodes: tuple[GraphNode, ...]
    edges: tuple[GraphEdge, ...]
    created_by: str
    created_at: str
    ui: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.id:
            raise ValidationError("WorkflowGraph.id must be non-empty.")
        if not self.definition_id:
            raise ValidationError(
                "WorkflowGraph.definition_id must be non-empty."
            )
        if self.version < 1:
            raise ValidationError("WorkflowGraph.version must be >= 1.")
        if self.schema_version < 1:
            raise ValidationError(
                "WorkflowGraph.schema_version must be >= 1."
            )
        if not self.created_by:
            raise ValidationError(
                "WorkflowGraph.created_by must be non-empty."
            )
        if not self.created_at:
            raise ValidationError(
                "WorkflowGraph.created_at must be non-empty."
            )

        node_ids: set[str] = set()
        for node in self.nodes:
            if node.id in node_ids:
                raise ValidationError(
                    f"Duplicate node id in graph: {node.id!r}."
                )
            node_ids.add(node.id)

        edge_ids: set[str] = set()
        for edge in self.edges:
            if edge.id in edge_ids:
                raise ValidationError(
                    f"Duplicate edge id in graph: {edge.id!r}."
                )
            edge_ids.add(edge.id)

            if edge.source not in node_ids:
                raise ValidationError(
                    f"Edge {edge.id!r} references unknown source "
                    f"node {edge.source!r}."
                )
            if edge.target not in node_ids:
                raise ValidationError(
                    f"Edge {edge.id!r} references unknown target "
                    f"node {edge.target!r}."
                )

    # ------------------------------------------------------------------
    # Lookups
    # ------------------------------------------------------------------

    def node_by_id(self, node_id: str) -> GraphNode | None:
        for node in self.nodes:
            if node.id == node_id:
                return node
        return None

    def edge_by_id(self, edge_id: str) -> GraphEdge | None:
        for edge in self.edges:
            if edge.id == edge_id:
                return edge
        return None

    def outgoing_edges(self, node_id: str) -> tuple[GraphEdge, ...]:
        """Return all edges whose source is ``node_id``."""
        return tuple(e for e in self.edges if e.source == node_id)

    def incoming_edges(self, node_id: str) -> tuple[GraphEdge, ...]:
        """Return all edges whose target is ``node_id``."""
        return tuple(e for e in self.edges if e.target == node_id)

    @property
    def node_ids(self) -> frozenset[str]:
        return frozenset(n.id for n in self.nodes)

    @property
    def is_native_v2(self) -> bool:
        """True when the graph was authored directly at schema V2."""
        return self.schema_version == CURRENT_SCHEMA_VERSION

    def with_ui(self, ui: dict[str, Any]) -> "WorkflowGraph":
        """Return a copy with the ``ui`` bag replaced."""
        return WorkflowGraph(
            id=self.id,
            definition_id=self.definition_id,
            version=self.version,
            schema_version=self.schema_version,
            nodes=self.nodes,
            edges=self.edges,
            created_by=self.created_by,
            created_at=self.created_at,
            ui=dict(ui),
        )


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def new_workflow_graph(
    *,
    definition_id: str,
    version: int,
    nodes: list[GraphNode],
    edges: list[GraphEdge],
    created_by: str,
    now_iso: str,
    ui: dict[str, Any] | None = None,
) -> WorkflowGraph:
    """Build a fresh V2 WorkflowGraph.

    Structural invariants (unique ids, existing endpoints, no
    self-edges) are enforced by the entities themselves. Semantic
    validation is deferred to the Graph Compiler, which is the only
    component allowed to reject a graph on structural grounds after
    construction.
    """
    return WorkflowGraph(
        id=new_id(),
        definition_id=definition_id,
        version=version,
        schema_version=CURRENT_SCHEMA_VERSION,
        nodes=tuple(nodes),
        edges=tuple(edges),
        created_by=created_by,
        created_at=now_iso,
        ui=ui or {},
    )


__all__ = [
    "CURRENT_SCHEMA_VERSION",
    "WorkflowGraph",
    "new_workflow_graph",
]
