# backend/omweb/automation/application/workflows/graph_scheduler.py

"""Ready-set computation and edge activation for graph execution.

Two pure functions form the scheduling core:

    get_ready_nodes(state)
        Return the ids of nodes currently in READY status. The
        executor picks a subset (bounded by concurrency) and runs
        them. This is O(R) where R is the count of ready nodes.

    resolve_outgoing_edges(node_id, selected_outputs, graph, state)
        After a node succeeds (or fails via an error route), mark
        every outgoing edge of that node ACTIVATED or NOT_ACTIVATED,
        then cascade "skip" downstream for any node whose required
        inputs can never be satisfied.

The scheduler is deliberately STATELESS — all information comes from
the passed-in ``GraphRunState`` and ``WorkflowGraph``. This makes it
deterministic and trivially testable, and it makes recovery (reload
state → call scheduler) work with no special casing.

Design rules (Blueprint §11, §11.7, ADR-002):
    * Handle awareness: edges activate based on the source node's
      selected output handles, NOT on adjacency alone. A Condition
      that selects "true" does not activate the "false" edge.
    * Cascading skip: when a node is SKIPPED, all its outgoing edges
      become NOT_ACTIVATED. Downstream nodes that can no longer be
      satisfied (missing required input) become SKIPPED in turn.
    * Required-port awareness: a node is SKIPPED only when at least
      one REQUIRED input port has zero ACTIVATED incoming edges
      after all its incoming edges are resolved.
    * No false positives: a node is promoted to READY only when
      *every* incoming edge is resolved (ACTIVATED or NOT_ACTIVATED).
      A node with even one PENDING edge stays PENDING.

The scheduler does NOT mutate the graph — only the state.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from typing import Any

from omweb.automation.application.workflows.graph_compile import (
    CompiledGraph,
)
from omweb.automation.domain.execution.graph_run_state import (
    EdgeStatus,
    GraphRunState,
    NodeStatus,
)


# ---------------------------------------------------------------------------
# Ready-set
# ---------------------------------------------------------------------------


def get_ready_nodes(state: GraphRunState) -> tuple[str, ...]:
    """Return ids of nodes currently in READY status.

    Pure read. The executor is responsible for bounding concurrency.
    """
    return state.ready_nodes()


# ---------------------------------------------------------------------------
# Edge resolution
# ---------------------------------------------------------------------------


def resolve_outgoing_edges(
    *,
    node_id: str,
    selected_outputs: tuple[str, ...],
    graph: CompiledGraph,
    state: GraphRunState,
    now_iso: str,
) -> None:
    """Mark all outgoing edges of ``node_id`` as resolved.

    Rules:
        * For each edge whose ``source == node_id``:
            - If ``edge.source_handle in selected_outputs`` → ACTIVATED.
            - Otherwise → NOT_ACTIVATED.
        * After all edges are resolved, walk targets that became
          fully-resolved and promote them to READY or SKIPPED.

    ``selected_outputs`` is the tuple the node returned (SUCCEEDED
    case) or ``("error",)`` when a node failed and an error edge
    exists. Callers MUST pass the correct handles — passing an empty
    tuple deactivates every outgoing edge, which is correct for END
    nodes.

    Raises:
        ValidationError: on a state-machine violation (edge already
            resolved; the caller double-resolved an edge).
    """
    outgoing = graph.outgoing.get(node_id, ())
    targets_to_check: set[str] = set()

    for edge in outgoing:
        current = state.edge_state(edge.id)
        if current is not EdgeStatus.PENDING:
            # Idempotent — resolve_outgoing_edges may be called
            # twice on recovery. Silently skip already-resolved
            # edges.
            continue

        if edge.source_handle in selected_outputs:
            state.mark_edge_activated(edge.id, now_iso=now_iso)
        else:
            state.mark_edge_not_activated(edge.id, now_iso=now_iso)
        targets_to_check.add(edge.target)

    # Promote / skip targets in an iterative worklist. A skipped
    # target cascades to ITS targets, so this cannot be a simple
    # single pass.
    _promote_or_skip_targets(
        targets=targets_to_check,
        graph=graph,
        state=state,
        now_iso=now_iso,
    )


# ---------------------------------------------------------------------------
# Promotion / skip cascade
# ---------------------------------------------------------------------------


def _promote_or_skip_targets(
    *,
    targets: set[str],
    graph: CompiledGraph,
    state: GraphRunState,
    now_iso: str,
) -> None:
    """Iteratively promote or skip targets whose edges all resolved.

    A node is promote-eligible when EVERY incoming edge is resolved.
    At that point:
        * All required ports have >=1 ACTIVATED incoming edge → READY
        * Some required port has 0 ACTIVATED incoming edges → SKIPPED
          (cascades: all its outgoing edges become NOT_ACTIVATED)

    Uses a worklist so cascading skips are handled in one pass
    without recursion limits.
    """
    worklist: list[str] = list(targets)
    while worklist:
        target_id = worklist.pop()
        target_state = state.node_states.get(target_id)
        if target_state is None:
            continue
        if target_state.status is not NodeStatus.PENDING:
            continue

        incoming = graph.incoming.get(target_id, ())
        # All incoming edges must be resolved.
        if any(
            state.edge_state(e.id) is EdgeStatus.PENDING
            for e in incoming
        ):
            continue

        definition = graph.get_definition(target_id)
        if _required_ports_satisfied(
            definition=definition,
            incoming_edges=incoming,
            state=state,
        ):
            state.mark_node_ready(target_id, now_iso=now_iso)
        else:
            state.mark_node_skipped(target_id, now_iso=now_iso)
            # Cascade: every outgoing edge of a skipped node is
            # NOT_ACTIVATED, and its targets become promotion candidates.
            for edge in graph.outgoing.get(target_id, ()):
                if state.edge_state(edge.id) is EdgeStatus.PENDING:
                    state.mark_edge_not_activated(
                        edge.id, now_iso=now_iso
                    )
                    worklist.append(edge.target)


def _required_ports_satisfied(
    *,
    definition: Any,
    incoming_edges: tuple,
    state: GraphRunState,
) -> bool:
    """Return True if every required input port has >=1 active edge.

    Non-required ports never block promotion (they may legitimately
    receive 0 activated edges — e.g. an Action's optional "context"
    input).
    """
    # Build a set of (target_handle) values that have at least one
    # ACTIVATED edge targeting this node.
    activated_handles: set[str] = set()
    for edge in incoming_edges:
        if state.edge_state(edge.id) is EdgeStatus.ACTIVATED:
            activated_handles.add(edge.target_handle)

    for port in definition.input_ports:
        if not port.required:
            continue
        if port.id not in activated_handles:
            return False
    return True


# ---------------------------------------------------------------------------
# Failure routing
# ---------------------------------------------------------------------------


def resolve_failure_routing(
    *,
    node_id: str,
    graph: CompiledGraph,
    state: GraphRunState,
    now_iso: str,
) -> bool:
    """Handle a node that has just been marked FAILED.

    If the node has one or more outgoing edges with
    ``source_handle == "error"``, those edges are ACTIVATED and
    every other outgoing edge is NOT_ACTIVATED, allowing the graph
    to continue down an error branch.

    If the node has NO error edge, the run cannot recover via graph
    routing — this function returns False, and the caller MUST mark
    the run as FAILED.

    Returns:
        True if the failure was routed (graph continues).
        False if no error route exists (caller must fail the run).
    """
    outgoing = graph.outgoing.get(node_id, ())
    error_edges = [e for e in outgoing if e.source_handle == "error"]
    if not error_edges:
        return False

    resolve_outgoing_edges(
        node_id=node_id,
        selected_outputs=("error",),
        graph=graph,
        state=state,
        now_iso=now_iso,
    )
    return True


# ---------------------------------------------------------------------------
# Stall detection
# ---------------------------------------------------------------------------


def is_stalled(state: GraphRunState) -> bool:
    """True when the graph cannot make further progress.

    Conditions for stall:
        * No node is READY (nothing to execute)
        * No node is RUNNING (nothing in flight)
        * At least one node is PENDING (something is waiting, but
          cannot be resolved — its incoming edges are stuck on nodes
          that will never execute)

    A run that is stalled MUST be marked STALLED and terminated, or
    it will sit in the queue forever. This is the graph-level
    deadlock detection the blueprint requires (§24.2 "Merge لم يكتمل").
    """
    if state.is_terminal:
        return False
    if state.ready_nodes():
        return False
    if state.running_nodes():
        return False
    if state.pending_nodes():
        return True
    # No ready, no running, no pending: all nodes terminal. Not a
    # stall — this is a normal completion (or failure).
    return False


__all__ = [
    "get_ready_nodes",
    "is_stalled",
    "resolve_failure_routing",
    "resolve_outgoing_edges",
]
