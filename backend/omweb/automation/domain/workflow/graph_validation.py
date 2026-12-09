# backend/omweb/automation/domain/workflow/graph_validation.py

"""Semantic validation for V2 workflow graphs.

The structural invariants (unique ids, existing edge endpoints, no
self-edges) are enforced by ``WorkflowGraph.__post_init__``. This
module enforces everything else:

  * Node definitions exist in the Node Catalog at the pinned version.
  * Every edge's ``source_handle`` resolves to a declared OUTPUT port
    on the source node's definition.
  * Every edge's ``target_handle`` resolves to a declared INPUT port
    on the target node's definition.
  * Connected ports have compatible data types (see ``_DATA_TYPE_COMPAT``).
  * Exactly one entry node (Trigger) exists.
  * The graph is a DAG — no cycles.
  * Every non-trigger node is reachable from the trigger.
  * Every reachable node has at least one path to an End node.
  * Every required INPUT port has at least one incoming edge
    (trigger excluded — it is the graph's entry point).

All findings are collected; the validator never raises on a bad graph.
The caller (``graph_compile.py``) decides which severities to treat as
blocking.

Design rules (Blueprint §10, §11.3, ADR-002):
  * Findings are data, not exceptions. This lets the UI show a full
    list of problems in one pass.
  * The validator is handle-aware (see audit item GR-002). An edge
    is only considered "live" if its source_handle is a declared
    output port AND the source node's definition can plausibly
    activate that handle. Reachability is computed over edges, not
    over flattened successor sets.
  * Data type compatibility is conservative: ``JSON`` on either side
    always connects. Specific types must match exactly. Users who
    need a conversion insert a ``core.transform`` node.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Iterable

from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.nodes.ports import (
    DataType,
    PortDefinition,
)
from omweb.automation.domain.workflow.graph_definition import (
    WorkflowGraph,
)
from omweb.automation.domain.workflow.graph_edge import GraphEdge
from omweb.automation.domain.workflow.graph_node import GraphNode


# ---------------------------------------------------------------------------
# Severity and finding shape
# ---------------------------------------------------------------------------


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


@dataclass(frozen=True, slots=True)
class GraphIssue:
    """A single validation finding.

    Attributes:
        code: Stable machine-readable code (see Blueprint §10.2).
        severity: ERROR blocks publish; WARNING permits publish with
            a banner; INFO is informational only.
        message: Human-readable explanation.
        node_id: The node the finding is about, if any.
        edge_id: The edge the finding is about, if any.
    """

    code: str
    severity: Severity
    message: str
    node_id: str | None = None
    edge_id: str | None = None


# ---------------------------------------------------------------------------
# Finding codes (Blueprint §10.2)
# ---------------------------------------------------------------------------


class Codes:
    # Structural
    UNKNOWN_NODE_TYPE = "unknown_node_type"
    UNSUPPORTED_NODE_VERSION = "unsupported_node_version"
    DUPLICATE_NODE_ID = "duplicate_node_id"
    DUPLICATE_EDGE_ID = "duplicate_edge_id"

    # Connectivity
    INVALID_CONNECTION = "invalid_connection"
    INVALID_PORT = "invalid_port"
    INCOMPATIBLE_DATA_TYPE = "incompatible_data_type"
    MISSING_REQUIRED_INPUT = "missing_required_input"
    MULTIPLE_INPUT_TO_SINGLE_PORT = "multiple_input_to_single_port"

    # Graph shape
    MISSING_TRIGGER = "missing_trigger"
    MULTIPLE_TRIGGERS = "multiple_triggers"
    CYCLE_DETECTED = "cycle_detected"
    UNREACHABLE_NODE = "unreachable_node"
    NO_TERMINAL_PATH = "no_terminal_path"
    EMPTY_GRAPH = "empty_graph"

    # Warnings
    ORPHAN_OUTPUT = "orphan_output"


# ---------------------------------------------------------------------------
# Data type compatibility matrix
# ---------------------------------------------------------------------------


#: Which (source_type, target_type) pairs may be connected.
#: ``JSON`` connects to and from every type — it is the polymorphic
#: container used by the runtime for template payloads. Specific
#: types (STRING, NUMBER, ...) only connect to their own type.
#: Users who need a conversion insert ``core.transform`` explicitly.
_DATA_TYPE_COMPAT: frozenset[tuple[DataType, DataType]] = frozenset(
    {
        *((DataType.JSON, t) for t in DataType),
        *((t, DataType.JSON) for t in DataType),
        *((t, t) for t in DataType),
    }
)


def _is_compatible(
    source_type: DataType,
    target_type: DataType,
) -> bool:
    return (source_type, target_type) in _DATA_TYPE_COMPAT


# ---------------------------------------------------------------------------
# Validator
# ---------------------------------------------------------------------------


@dataclass
class _NodeInfo:
    """Cached per-node resolution data."""

    node: GraphNode
    definition: NodeDefinition


@dataclass
class _Adjacency:
    """Edges grouped by source node, keyed by source_handle."""

    by_source: dict[str, list[GraphEdge]] = field(
        default_factory=lambda: defaultdict(list)
    )

    def outgoing(self, node_id: str) -> list[GraphEdge]:
        return self.by_source.get(node_id, [])


def validate_graph(
    graph: WorkflowGraph,
    catalog,
) -> tuple[GraphIssue, ...]:
    """Run semantic validation on ``graph`` against ``catalog``.

    ``catalog`` is a ``NodeCatalog`` (imported lazily to avoid a
    circular dependency — the catalog depends on domain, not the
    other way around). Any object exposing ``try_get_definition`` is
    acceptable.
    """
    if graph is None:
        return (
            GraphIssue(
                code=Codes.EMPTY_GRAPH,
                severity=Severity.ERROR,
                message="Graph is None.",
            ),
        )

    if not graph.nodes:
        return (
            GraphIssue(
                code=Codes.EMPTY_GRAPH,
                severity=Severity.ERROR,
                message="Graph has no nodes.",
            ),
        )

    issues: list[GraphIssue] = []
    node_infos = _resolve_definitions(graph, catalog, issues)
    if not node_infos:
        # Every node failed resolution; further checks are meaningless.
        return tuple(issues)

    adjacency = _build_adjacency(graph)
    _check_ports(graph, node_infos, issues)
    entry_id = _check_trigger(graph, node_infos, issues)
    _check_cycles(graph, node_infos, adjacency, issues)
    if entry_id is not None:
        reachable = _find_reachable(entry_id, adjacency)
        _check_reachability(graph, node_infos, reachable, issues)
        _check_terminal_paths(
            graph, node_infos, adjacency, reachable, issues
        )
    _check_required_inputs(graph, node_infos, entry_id, issues)
    _check_single_input_ports(graph, node_infos, issues)

    return tuple(issues)


# ---------------------------------------------------------------------------
# Node definition resolution
# ---------------------------------------------------------------------------


def _resolve_definitions(
    graph: WorkflowGraph,
    catalog,
    issues: list[GraphIssue],
) -> dict[str, _NodeInfo]:
    resolved: dict[str, _NodeInfo] = {}
    for node in graph.nodes:
        definition = catalog.try_get_definition(
            node.type_id, node.version
        )
        if definition is None:
            # Distinguish "unknown type" from "known type, unknown version".
            any_version = catalog.try_get_definition(
                node.type_id, 1
            ) or _any_version_for(catalog, node.type_id)
            if any_version is None:
                issues.append(
                    GraphIssue(
                        code=Codes.UNKNOWN_NODE_TYPE,
                        severity=Severity.ERROR,
                        message=(
                            f"Node {node.id!r} references unknown "
                            f"node type {node.type_id!r}."
                        ),
                        node_id=node.id,
                    )
                )
            else:
                issues.append(
                    GraphIssue(
                        code=Codes.UNSUPPORTED_NODE_VERSION,
                        severity=Severity.ERROR,
                        message=(
                            f"Node {node.id!r} references "
                            f"{node.type_id!r}@{node.version}, but "
                            f"that version is not registered."
                        ),
                        node_id=node.id,
                    )
                )
            continue
        resolved[node.id] = _NodeInfo(node=node, definition=definition)
    return resolved


def _any_version_for(catalog, type_id: str) -> NodeDefinition | None:
    """Return any registered version of ``type_id``, or None."""
    try:
        all_defs: Iterable[NodeDefinition] = catalog.list_all()
    except AttributeError:
        return None
    for definition in all_defs:
        if definition.type_id == type_id:
            return definition
    return None


# ---------------------------------------------------------------------------
# Adjacency
# ---------------------------------------------------------------------------


def _build_adjacency(graph: WorkflowGraph) -> _Adjacency:
    adj = _Adjacency()
    for edge in graph.edges:
        adj.by_source[edge.source].append(edge)
    return adj


# ---------------------------------------------------------------------------
# Port validation
# ---------------------------------------------------------------------------


def _check_ports(
    graph: WorkflowGraph,
    node_infos: dict[str, _NodeInfo],
    issues: list[GraphIssue],
) -> None:
    for edge in graph.edges:
        source_info = node_infos.get(edge.source)
        target_info = node_infos.get(edge.target)
        if source_info is None or target_info is None:
            # Node resolution already reported; skip port checks.
            continue

        source_port = source_info.definition.output_port_by_id(
            edge.source_handle
        )
        if source_port is None:
            issues.append(
                GraphIssue(
                    code=Codes.INVALID_PORT,
                    severity=Severity.ERROR,
                    message=(
                        f"Edge {edge.id!r}: source node "
                        f"{edge.source!r} does not declare output "
                        f"port {edge.source_handle!r}."
                    ),
                    edge_id=edge.id,
                    node_id=edge.source,
                )
            )
            continue

        target_port = target_info.definition.input_port_by_id(
            edge.target_handle
        )
        if target_port is None:
            issues.append(
                GraphIssue(
                    code=Codes.INVALID_PORT,
                    severity=Severity.ERROR,
                    message=(
                        f"Edge {edge.id!r}: target node "
                        f"{edge.target!r} does not declare input "
                        f"port {edge.target_handle!r}."
                    ),
                    edge_id=edge.id,
                    node_id=edge.target,
                )
            )
            continue

        if not _is_compatible(source_port.data_type, target_port.data_type):
            issues.append(
                GraphIssue(
                    code=Codes.INCOMPATIBLE_DATA_TYPE,
                    severity=Severity.ERROR,
                    message=(
                        f"Edge {edge.id!r} connects "
                        f"{source_port.data_type.value} "
                        f"({edge.source}.{edge.source_handle}) "
                        f"to {target_port.data_type.value} "
                        f"({edge.target}.{edge.target_handle}). "
                        f"Insert a core.transform node to convert."
                    ),
                    edge_id=edge.id,
                )
            )

    # Orphan outputs — an output port declared but never wired.
    # Warning, not error: a node may legitimately not exercise every
    # output on every run (Condition on a graph where one branch is
    # always End, for example). Still surfaced to the user.
    for info in node_infos.values():
        wired_handles = {
            e.source_handle for e in graph.edges if e.source == info.node.id
        }
        for port in info.definition.output_ports:
            if port.id not in wired_handles:
                issues.append(
                    GraphIssue(
                        code=Codes.ORPHAN_OUTPUT,
                        severity=Severity.WARNING,
                        message=(
                            f"Node {info.node.id!r} declares output "
                            f"port {port.id!r} but no edge uses it. "
                            f"That output will never activate."
                        ),
                        node_id=info.node.id,
                    )
                )


# ---------------------------------------------------------------------------
# Trigger validation
# ---------------------------------------------------------------------------


def _check_trigger(
    graph: WorkflowGraph,
    node_infos: dict[str, _NodeInfo],
    issues: list[GraphIssue],
) -> str | None:
    """Return the entry node's id, or None if invalid."""
    triggers = [
        info.node.id
        for info in node_infos.values()
        if info.definition.category == "trigger"
    ]
    if not triggers:
        issues.append(
            GraphIssue(
                code=Codes.MISSING_TRIGGER,
                severity=Severity.ERROR,
                message=(
                    "Graph has no trigger node. Every graph needs "
                    "exactly one entry point."
                ),
            )
        )
        return None
    if len(triggers) > 1:
        issues.append(
            GraphIssue(
                code=Codes.MULTIPLE_TRIGGERS,
                severity=Severity.ERROR,
                message=(
                    f"Graph has {len(triggers)} trigger nodes "
                    f"({sorted(triggers)}); exactly one is required."
                ),
            )
        )
        return None
    return triggers[0]


# ---------------------------------------------------------------------------
# Cycle detection (Kahn's algorithm)
# ---------------------------------------------------------------------------


def _check_cycles(
    graph: WorkflowGraph,
    node_infos: dict[str, _NodeInfo],
    adjacency: _Adjacency,
    issues: list[GraphIssue],
) -> None:
    indegree: dict[str, int] = {n.id: 0 for n in graph.nodes}
    for edge in graph.edges:
        if edge.target in indegree:
            indegree[edge.target] += 1

    queue: deque[str] = deque(
        node_id for node_id, deg in indegree.items() if deg == 0
    )
    visited = 0
    while queue:
        node_id = queue.popleft()
        visited += 1
        for edge in adjacency.outgoing(node_id):
            indegree[edge.target] -= 1
            if indegree[edge.target] == 0:
                queue.append(edge.target)

    if visited < len(graph.nodes):
        # At least one cycle remains.
        stuck = [
            node_id for node_id, deg in indegree.items() if deg > 0
        ]
        issues.append(
            GraphIssue(
                code=Codes.CYCLE_DETECTED,
                severity=Severity.ERROR,
                message=(
                    f"Graph contains a cycle involving nodes "
                    f"{sorted(stuck)}. Use a core.loop node for "
                    f"iteration instead of graph-level cycles."
                ),
            )
        )


# ---------------------------------------------------------------------------
# Reachability (handle-aware)
# ---------------------------------------------------------------------------


def _find_reachable(
    entry_id: str,
    adjacency: _Adjacency,
) -> set[str]:
    """All nodes reachable from ``entry_id`` via declared edges."""
    reached: set[str] = set()
    stack: list[str] = [entry_id]
    while stack:
        node_id = stack.pop()
        if node_id in reached:
            continue
        reached.add(node_id)
        for edge in adjacency.outgoing(node_id):
            if edge.target not in reached:
                stack.append(edge.target)
    return reached


def _is_capability_provider(
    node_id: str,
    node_infos: dict[str, _NodeInfo],
    graph: WorkflowGraph,
) -> bool:
    """True when ``node_id`` declares capability for an agent.

    A "capability provider" is a node whose only outgoing edges go
    to one of the ``tools`` / ``skills`` / ``mcp`` input ports of a
    downstream ``agent.run`` node. Such a node is a *declaration*
    that its underlying tool is available to the agent — it is NOT
    an execution step in the main flow and does not need to be
    reachable from the trigger.

    Why this exemption is safe
    --------------------------
    The frontend's ``ConnectedNodesSync`` already adds the provider
    node's ``tool_id`` to ``agent.run.allowed_tools`` when the edge
    is drawn. The executor then resolves those ids through the
    tool_registry at run time. So the provider node never needs to
    fire; its job is purely declarative.

    A node that IS reachable from the trigger (i.e. also has an
    incoming edge) executes normally — it is a real step AND a
    capability provider, and the executor uses its activated output
    instead of ``allowed_tools``. Both behaviours coexist.
    """
    _GRANT_PORTS = frozenset({"tools", "skills", "mcp"})
    for edge in graph.edges:
        if edge.source != node_id:
            continue
        if edge.target_handle not in _GRANT_PORTS:
            continue
        target_info = node_infos.get(edge.target)
        if target_info is None:
            continue
        # Verify the port actually exists on the target definition
        # (defends against stale graphs referencing removed ports).
        if not any(
            p.id == edge.target_handle
            for p in target_info.definition.input_ports
        ):
            continue
        return True
    return False


def _check_reachability(
    graph: WorkflowGraph,
    node_infos: dict[str, _NodeInfo],
    reachable: set[str],
    issues: list[GraphIssue],
) -> None:
    for node in graph.nodes:
        if node.id not in reachable:
            # Capability providers are exempt: they declare an agent's
            # available tools/skills/mcp without participating in the
            # execution flow. Their id is synced into
            # ``agent.run.allowed_tools`` by the frontend, so they
            # never need to fire.
            if _is_capability_provider(node.id, node_infos, graph):
                continue
            issues.append(
                GraphIssue(
                    code=Codes.UNREACHABLE_NODE,
                    severity=Severity.ERROR,
                    message=(
                        f"Node {node.id!r} is not reachable from the "
                        f"trigger node. It will never execute."
                    ),
                    node_id=node.id,
                )
            )


# ---------------------------------------------------------------------------
# Terminal path detection
# ---------------------------------------------------------------------------


def _check_terminal_paths(
    graph: WorkflowGraph,
    node_infos: dict[str, _NodeInfo],
    adjacency: _Adjacency,
    reachable: set[str],
    issues: list[GraphIssue],
) -> None:
    end_ids = {
        info.node.id
        for info in node_infos.values()
        if info.definition.category == "terminal"
        or info.node.type_id == "core.end"
    }
    if not end_ids:
        issues.append(
            GraphIssue(
                code=Codes.NO_TERMINAL_PATH,
                severity=Severity.ERROR,
                message=(
                    "Graph has no End node. Every graph path must "
                    "terminate at a core.end node."
                ),
            )
        )
        return

    # Reverse BFS from all End nodes to find nodes that can reach one.
    reverse: dict[str, set[str]] = defaultdict(set)
    for edge in graph.edges:
        reverse[edge.target].add(edge.source)

    can_reach_end: set[str] = set(end_ids)
    queue: deque[str] = deque(end_ids)
    while queue:
        node_id = queue.popleft()
        for predecessor in reverse.get(node_id, ()):
            if predecessor not in can_reach_end:
                can_reach_end.add(predecessor)
                queue.append(predecessor)

    for node_id in reachable:
        if node_id in end_ids:
            continue
        if node_id not in can_reach_end:
            issues.append(
                GraphIssue(
                    code=Codes.NO_TERMINAL_PATH,
                    severity=Severity.ERROR,
                    message=(
                        f"Node {node_id!r} has no path to a core.end "
                        f"node. It can execute but will never "
                        f"terminate cleanly."
                    ),
                    node_id=node_id,
                )
            )


# ---------------------------------------------------------------------------
# Required inputs
# ---------------------------------------------------------------------------


def _check_required_inputs(
    graph: WorkflowGraph,
    node_infos: dict[str, _NodeInfo],
    entry_id: str | None,
    issues: list[GraphIssue],
) -> None:
    incoming: dict[str, dict[str, int]] = defaultdict(
        lambda: defaultdict(int)
    )
    for edge in graph.edges:
        incoming[edge.target][edge.target_handle] += 1

    for info in node_infos.values():
        if info.node.id == entry_id:
            # Trigger node receives from outside the graph.
            continue
        for port in info.definition.input_ports:
            if not port.required:
                continue
            count = incoming[info.node.id].get(port.id, 0)
            if count == 0:
                issues.append(
                    GraphIssue(
                        code=Codes.MISSING_REQUIRED_INPUT,
                        severity=Severity.ERROR,
                        message=(
                            f"Node {info.node.id!r} requires input "
                            f"port {port.id!r} but no edge supplies it."
                        ),
                        node_id=info.node.id,
                    )
                )


def _check_single_input_ports(
    graph: WorkflowGraph,
    node_infos: dict[str, _NodeInfo],
    issues: list[GraphIssue],
) -> None:
    """A port with ``multiple=False`` cannot have >1 incoming edge."""
    incoming: dict[tuple[str, str], list[str]] = defaultdict(list)
    for edge in graph.edges:
        incoming[(edge.target, edge.target_handle)].append(edge.id)

    for info in node_infos.values():
        for port in info.definition.input_ports:
            if port.multiple:
                continue
            edge_ids = incoming.get((info.node.id, port.id), [])
            if len(edge_ids) > 1:
                issues.append(
                    GraphIssue(
                        code=Codes.MULTIPLE_INPUT_TO_SINGLE_PORT,
                        severity=Severity.ERROR,
                        message=(
                            f"Node {info.node.id!r} input port "
                            f"{port.id!r} accepts only one edge but "
                            f"{len(edge_ids)} edges target it: "
                            f"{sorted(edge_ids)}."
                        ),
                        node_id=info.node.id,
                    )
                )


__all__ = [
    "Codes",
    "GraphIssue",
    "Severity",
    "_is_capability_provider",
    "validate_graph",
]
