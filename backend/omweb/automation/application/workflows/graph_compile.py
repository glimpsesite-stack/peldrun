# backend/omweb/automation/application/workflows/graph_compile.py

"""Graph Compiler — turn a WorkflowGraph into a runnable plan.

The compiler is the gate between "authoring" and "execution". It is
the only component allowed to declare a graph "publishable" and it
produces the ``CompiledGraph`` that the runtime consumes.

Design rules (Blueprint §10, §11, §13.3, ADR-002):
  * The compiler NEVER mutates the input graph. It resolves
    definitions, runs validation, and returns a ``CompiledGraph``
    carrying resolved references.
  * Every validation ERROR blocks compilation. Warnings permit
    compilation; the caller decides whether to surface them.
  * Definition resolution is done once, here, so the runtime does
    not re-query the catalog on every dispatch.
  * The compiler is pure — no I/O, no database, no clock. Callers
    supply everything.

``CompiledGraph`` deliberately exposes ``entry_node_id`` and
``definitions`` (per-node) so the runtime never has to do lookups
against ``WorkflowGraph.nodes`` or ``NodeCatalog`` during execution.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.workflow.graph_definition import (
    WorkflowGraph,
)
from omweb.automation.domain.workflow.graph_edge import GraphEdge
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.domain.workflow.graph_validation import (
    Codes,
    GraphIssue,
    Severity,
    validate_graph,
)
from omweb.automation.shared.errors import ValidationError


# ---------------------------------------------------------------------------
# CompiledGraph
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CompiledGraph:
    """A graph whose references have been resolved and validated.

    Attributes:
        graph: The original ``WorkflowGraph``, unchanged.
        entry_node_id: Id of the unique trigger node.
        definitions: Resolved ``NodeDefinition`` per ``GraphNode.id``.
        outgoing: Edges grouped by source node id.
        incoming: Edges grouped by target node id.
        warnings: Non-blocking findings worth surfacing to the user.

    The ``outgoing`` and ``incoming`` maps are precomputed so the
    runtime does not walk the full edge list on every node dispatch.
    """

    graph: WorkflowGraph
    entry_node_id: str
    definitions: dict[str, NodeDefinition]
    outgoing: dict[str, tuple[GraphEdge, ...]] = field(
        default_factory=dict
    )
    incoming: dict[str, tuple[GraphEdge, ...]] = field(
        default_factory=dict
    )
    warnings: tuple[GraphIssue, ...] = ()

    def get_definition(self, node_id: str) -> NodeDefinition:
        return self.definitions[node_id]

    def get_node(self, node_id: str) -> GraphNode:
        node = self.graph.node_by_id(node_id)
        if node is None:
            raise KeyError(
                f"Compiled graph missing node {node_id!r}."
            )
        return node


# ---------------------------------------------------------------------------
# Compilation
# ---------------------------------------------------------------------------


def compile_graph(
    graph: WorkflowGraph,
    catalog,
) -> CompiledGraph:
    """Validate ``graph`` against ``catalog`` and return the plan.

    Raises:
        ValidationError: with ``extra={"findings": [...]}`` on any
            ERROR-severity finding. The ``findings`` list matches
            ``graph_validation.GraphIssue`` field names so the API
            can pass them through to the client verbatim.
    """
    findings = validate_graph(graph, catalog)
    errors = tuple(
        f for f in findings if f.severity == Severity.ERROR
    )
    if errors:
        raise ValidationError(
            "Graph validation failed.",
            extra={
                "findings": [_finding_to_dict(f) for f in errors],
            },
        )

    # Resolve definitions for every node — must succeed because
    # validate_graph already reported anything missing.
    definitions: dict[str, NodeDefinition] = {}
    for node in graph.nodes:
        definition = catalog.try_get_definition(
            node.type_id, node.version
        )
        if definition is None:  # Defensive: shouldn't happen.
            raise ValidationError(
                f"Node {node.id!r} failed catalog resolution after "
                f"validation passed.",
                extra={
                    "type_id": node.type_id,
                    "version": node.version,
                },
            )
        definitions[node.id] = definition

    # Build adjacency maps.
    outgoing: dict[str, list[GraphEdge]] = {
        node.id: [] for node in graph.nodes
    }
    incoming: dict[str, list[GraphEdge]] = {
        node.id: [] for node in graph.nodes
    }
    for edge in graph.edges:
        outgoing[edge.source].append(edge)
        incoming[edge.target].append(edge)

    # Locate the entry node — validation guarantees exactly one.
    entry_id: str | None = None
    for node in graph.nodes:
        definition = definitions[node.id]
        if definition.category == "trigger":
            entry_id = node.id
            break
    if entry_id is None:
        # Should be unreachable after validation; defensive only.
        raise ValidationError(
            "Graph has no trigger node after validation.",
            extra={"code": Codes.MISSING_TRIGGER},
        )

    warnings = tuple(
        f for f in findings if f.severity == Severity.WARNING
    )

    return CompiledGraph(
        graph=graph,
        entry_node_id=entry_id,
        definitions=definitions,
        outgoing={k: tuple(v) for k, v in outgoing.items()},
        incoming={k: tuple(v) for k, v in incoming.items()},
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _finding_to_dict(issue: GraphIssue) -> dict:
    return {
        "code": issue.code,
        "severity": issue.severity.value,
        "message": issue.message,
        "node_id": issue.node_id,
        "edge_id": issue.edge_id,
    }


def validate_graph_only(
    graph: WorkflowGraph,
    catalog,
) -> tuple[GraphIssue, ...]:
    """Run validation without compiling. Used by the validate API."""
    return validate_graph(graph, catalog)


__all__ = [
    "CompiledGraph",
    "compile_graph",
    "validate_graph_only",
]
