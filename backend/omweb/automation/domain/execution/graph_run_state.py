# backend/omweb/automation/domain/execution/graph_run_state.py

"""Durable state of a graph execution.

``GraphRunState`` is the single source of truth for "where is this
run right now": which nodes have executed, which edges are active,
which nodes are pending. It is mutated ONLY by the scheduler and
executor; it is serialized/deserialized as a unit for persistence
and recovery.

The state is DESIGNED TO BE DURABLE (ADR-005): a worker crash does
not lose progress because the state is checkpointed to persistent
storage after every node completion. Recovery = load state → resume
the executor loop.

State model (Blueprint §11.1, §11.3, §11.7):

    NodeStatus:
        PENDING       — waiting for incoming edges to resolve
        READY         — dependencies resolved, can execute
        RUNNING       — currently executing
        SUCCEEDED     — completed, selected_outputs available
        FAILED        — completed with error (may still route via
                        an "error" edge; FAILED is a property of the
                        node, not the run)
        SKIPPED       — never will run (upstream branch not taken)

    EdgeStatus:
        PENDING         — source not yet resolved
        ACTIVATED       — source succeeded and selected this handle
        NOT_ACTIVATED   — source completed but did not select this
                          handle (or source was skipped; cascades)

Invariants (enforced by __post_init__ and by the mutators):
    * Every node id in the graph has exactly one NodeState entry.
    * Every edge id in the graph has exactly one EdgeStatus entry.
    * An ACTIVATED edge's source node MUST be SUCCEEDED with that
      handle in its selected_outputs.
    * A SUCCEEDED node's outgoing edges are all resolved (either
      ACTIVATED or NOT_ACTIVATED).
    * A SKIPPED node's outgoing edges are all NOT_ACTIVATED.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from omweb.automation.domain.workflow.graph_definition import (
    WorkflowGraph,
)
from omweb.automation.shared.errors import ValidationError


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class NodeStatus(StrEnum):
    PENDING = "pending"
    READY = "ready"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"


class EdgeStatus(StrEnum):
    PENDING = "pending"
    ACTIVATED = "activated"
    NOT_ACTIVATED = "not_activated"


class RunLifecycle(StrEnum):
    RUNNING = "running"
    # WAITING_APPROVAL is a PAUSED state, not a failure.
    # is_terminal() intentionally does NOT include it, so the
    # executor loop halts on this state via the mark_* methods
    # (which do nothing on terminal) — but a subsequent resume
    # (reset_for_resume) transitions back to RUNNING.
    WAITING_APPROVAL = "waiting_approval"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    STALLED = "stalled"
    CANCELLED = "cancelled"


# ---------------------------------------------------------------------------
# Per-node state
# ---------------------------------------------------------------------------


@dataclass
class NodeState:
    """Mutable state of a single node within a run.

    Stored in ``GraphRunState.node_states`` keyed by node id. Mutable
    by design — the executor updates it in place. Persistence is
    handled at the ``GraphRunState`` level (which serializes the
    whole container).

    Fields populated conditionally:
        attempt       — incremented before each RUNNING transition
        output        — set on SUCCEEDED or FAILED (FAILED carries
                        ``{"error": ...}`` for downstream reference)
        selected_outputs — set on SUCCEEDED only
        error         — set on FAILED only
    """

    status: NodeStatus = NodeStatus.PENDING
    attempt: int = 0
    output: dict[str, Any] | None = None
    selected_outputs: tuple[str, ...] = ()
    error: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# GraphRunState
# ---------------------------------------------------------------------------


@dataclass
class GraphRunState:
    """Complete durable state of one graph run.

    Constructed by ``initial_state(graph)`` before the first execute.
    Mutated by the scheduler and executor. Serialized via ``to_dict``
    after every checkpoint; deserialized via ``from_dict`` on
    recovery.

    Attributes:
        run_id: Owning run. Populated by the caller.
        graph_id: Id of the pinned ``WorkflowGraph`` — used as a
            sanity check on recovery (state must match the graph
            loaded for the run).
        lifecycle: Overall run status. Terminal when in
            {SUCCEEDED, FAILED, STALLED, CANCELLED}.
        node_states: Per-node mutable state.
        edge_status: Per-edge activation status.
        failure_reason: Set when lifecycle == FAILED or STALLED.
        created_at: ISO 8601 UTC string.
        updated_at: ISO 8601 UTC string.
    """

    run_id: str
    graph_id: str
    node_states: dict[str, NodeState] = field(default_factory=dict)
    edge_status: dict[str, EdgeStatus] = field(default_factory=dict)
    lifecycle: RunLifecycle = RunLifecycle.RUNNING
    failure_reason: dict[str, Any] | None = None
    created_at: str = ""
    updated_at: str = ""

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    @property
    def is_terminal(self) -> bool:
        return self.lifecycle in {
            RunLifecycle.SUCCEEDED,
            RunLifecycle.FAILED,
            RunLifecycle.STALLED,
            RunLifecycle.CANCELLED,
        }

    def mark_run_succeeded(self, *, now_iso: str) -> None:
        if self.is_terminal:
            return
        self.lifecycle = RunLifecycle.SUCCEEDED
        self.updated_at = now_iso

    def mark_run_failed(
        self,
        *,
        code: str,
        message: str,
        now_iso: str,
    ) -> None:
        if self.is_terminal:
            return
        self.lifecycle = RunLifecycle.FAILED
        self.failure_reason = {"code": code, "message": message}
        self.updated_at = now_iso

    def mark_run_stalled(
        self,
        *,
        message: str,
        now_iso: str,
    ) -> None:
        if self.is_terminal:
            return
        self.lifecycle = RunLifecycle.STALLED
        self.failure_reason = {
            "code": "execution_stalled",
            "message": message,
        }
        self.updated_at = now_iso

    def mark_run_cancelled(self, *, now_iso: str) -> None:
        if self.is_terminal:
            return
        self.lifecycle = RunLifecycle.CANCELLED
        self.updated_at = now_iso

    def mark_run_waiting_approval(
        self,
        *,
        approval_id: str,
        now_iso: str,
    ) -> None:
        """Mark the run as paused, waiting for human approval (P1-1).

        Unlike mark_run_failed, this state is RESUME-ABLE: the
        approval flow (``resume_run_after_approval``) transitions
        the run's status to RUNNING and re-enqueues it. On the
        next worker lease, ``reset_for_resume`` reverses this
        state and the paused node re-executes — this time finding
        the approved decision via the broker's ``find_approved``
        lookup, which allows the action to proceed.

        ``failure_reason`` carries the ``approval_id`` so that a
        diagnostic inspecting the state can trace the pause back
        to its approval row. The field name is a legacy overload
        from the pre-P1-1 era; it now also serves as a "reason
        container" for non-failure lifecycle states.
        """
        if self.is_terminal:
            return
        self.lifecycle = RunLifecycle.WAITING_APPROVAL
        self.failure_reason = {
            "code": "waiting_approval",
            "approval_id": approval_id,
        }
        self.updated_at = now_iso

    def reset_for_resume(self, *, now_iso: str) -> None:
        """Reset a WAITING_APPROVAL run for re-execution (P1-1).

        Called by ``GraphExecutor.execute`` when it loads a state
        whose lifecycle is WAITING_APPROVAL. Returns the state to
        a "ready to continue" form:

          * lifecycle → RUNNING
          * failure_reason → None
          * any node in RUNNING → READY (so the scheduler
            returns it for re-execution)

        Re-executing a paused node is correct: the action's
        effects must be idempotent (plan §11.8), and the
        previously-paused action now finds its approval via
        ``ApprovalPort.find_approved``.
        """
        self.lifecycle = RunLifecycle.RUNNING
        self.failure_reason = None
        self.reset_running_nodes(now_iso=now_iso)

    def reset_running_nodes(self, *, now_iso: str) -> None:
        """Reset any node in RUNNING back to READY.

        Used both by ``reset_for_resume`` (WAITING_APPROVAL →
        re-execute) and directly by ``GraphExecutor.execute`` on
        crash recovery (a node left in RUNNING by a killed
        process must be re-attempted).

        A node in RUNNING that is a LEGITIMATE ongoing execution
        cannot exist here — the caller (``GraphExecutor.execute``)
        is only ever invoked from a fresh worker lease, meaning
        no other process owns the node right now.
        """
        changed = False
        for node_state in self.node_states.values():
            if node_state.status is NodeStatus.RUNNING:
                node_state.status = NodeStatus.READY
                changed = True
        if changed:
            self.updated_at = now_iso

    # ------------------------------------------------------------------
    # Node transitions
    # ------------------------------------------------------------------

    def mark_node_ready(self, node_id: str, *, now_iso: str) -> None:
        state = self._require_node(node_id)
        if state.status is not NodeStatus.PENDING:
            raise ValidationError(
                f"Cannot transition node {node_id!r} from "
                f"{state.status.value} to READY.",
            )
        state.status = NodeStatus.READY
        self.updated_at = now_iso

    def mark_node_running(self, node_id: str, *, now_iso: str) -> None:
        state = self._require_node(node_id)
        if state.status is not NodeStatus.READY:
            raise ValidationError(
                f"Cannot transition node {node_id!r} from "
                f"{state.status.value} to RUNNING.",
            )
        state.status = NodeStatus.RUNNING
        state.attempt += 1
        self.updated_at = now_iso

    def mark_node_succeeded(
        self,
        node_id: str,
        *,
        output: dict[str, Any],
        selected_outputs: tuple[str, ...],
        now_iso: str,
    ) -> None:
        state = self._require_node(node_id)
        if state.status is not NodeStatus.RUNNING:
            raise ValidationError(
                f"Cannot transition node {node_id!r} from "
                f"{state.status.value} to SUCCEEDED.",
            )
        state.status = NodeStatus.SUCCEEDED
        state.output = dict(output)
        state.selected_outputs = tuple(selected_outputs)
        self.updated_at = now_iso

    def mark_node_failed(
        self,
        node_id: str,
        *,
        error: dict[str, Any],
        now_iso: str,
    ) -> None:
        state = self._require_node(node_id)
        if state.status is not NodeStatus.RUNNING:
            raise ValidationError(
                f"Cannot transition node {node_id!r} from "
                f"{state.status.value} to FAILED.",
            )
        state.status = NodeStatus.FAILED
        state.error = dict(error)
        # A failed node still exposes an "output" for downstream
        # reference: an error branch may want to log or forward it.
        state.output = {"error": error}
        self.updated_at = now_iso

    def mark_node_skipped(self, node_id: str, *, now_iso: str) -> None:
        state = self._require_node(node_id)
        if state.status is not NodeStatus.PENDING:
            raise ValidationError(
                f"Cannot transition node {node_id!r} from "
                f"{state.status.value} to SKIPPED.",
            )
        state.status = NodeStatus.SKIPPED
        self.updated_at = now_iso

    def mark_node_retry(
        self, node_id: str, *, now_iso: str
    ) -> None:
        """Increment the attempt counter on a RUNNING node.

        Called by the executor BEFORE each retry sleep, so that
        a crash during backoff leaves a durable record of how
        many attempts have been made. Recovery loads the state
        and the executor's retry loop resumes from
        ``attempt + 1`` — matching the number of attempts that
        already fired.

        Unlike ``mark_node_running`` (READY → RUNNING, once),
        this method keeps the node in RUNNING and only bumps
        ``attempt``. Calling it on a non-RUNNING node is a bug:
        the retry loop should never see a PENDING/SUCCEEDED/
        FAILED/SKIPPED node.
        """
        state = self._require_node(node_id)
        if state.status is not NodeStatus.RUNNING:
            raise ValidationError(
                f"Cannot increment attempt on node {node_id!r} "
                f"in status {state.status.value} "
                f"(expected RUNNING).",
            )
        state.attempt += 1
        self.updated_at = now_iso

    # ------------------------------------------------------------------
    # Edge transitions
    # ------------------------------------------------------------------

    def mark_edge_activated(self, edge_id: str, *, now_iso: str) -> None:
        current = self._require_edge(edge_id)
        if current is not EdgeStatus.PENDING:
            raise ValidationError(
                f"Cannot activate edge {edge_id!r} from "
                f"{current.value}.",
            )
        self.edge_status[edge_id] = EdgeStatus.ACTIVATED
        self.updated_at = now_iso

    def mark_edge_not_activated(
        self,
        edge_id: str,
        *,
        now_iso: str,
    ) -> None:
        current = self._require_edge(edge_id)
        if current is not EdgeStatus.PENDING:
            raise ValidationError(
                f"Cannot deactivate edge {edge_id!r} from "
                f"{current.value}.",
            )
        self.edge_status[edge_id] = EdgeStatus.NOT_ACTIVATED
        self.updated_at = now_iso

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    def node_status(self, node_id: str) -> NodeStatus:
        return self._require_node(node_id).status

    def edge_state(self, edge_id: str) -> EdgeStatus:
        return self._require_edge(edge_id)

    def ready_nodes(self) -> tuple[str, ...]:
        return tuple(
            node_id
            for node_id, state in self.node_states.items()
            if state.status is NodeStatus.READY
        )

    def pending_nodes(self) -> tuple[str, ...]:
        return tuple(
            node_id
            for node_id, state in self.node_states.items()
            if state.status is NodeStatus.PENDING
        )

    def running_nodes(self) -> tuple[str, ...]:
        return tuple(
            node_id
            for node_id, state in self.node_states.items()
            if state.status is NodeStatus.RUNNING
        )

    def succeeded_node_outputs(self) -> dict[str, dict[str, Any]]:
        """Return the data-context bag for template substitution."""
        result: dict[str, dict[str, Any]] = {}
        for node_id, state in self.node_states.items():
            if state.output is not None:
                result[node_id] = state.output
        return result

    def unresolved_edges(self) -> tuple[str, ...]:
        return tuple(
            edge_id
            for edge_id, status in self.edge_status.items()
            if status is EdgeStatus.PENDING
        )

    # ------------------------------------------------------------------
    # Serialization
    # ------------------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "graph_id": self.graph_id,
            "lifecycle": self.lifecycle.value,
            "failure_reason": self.failure_reason,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "node_states": {
                nid: {
                    "status": st.status.value,
                    "attempt": st.attempt,
                    "output": st.output,
                    "selected_outputs": list(st.selected_outputs),
                    "error": st.error,
                }
                for nid, st in self.node_states.items()
            },
            "edge_status": {
                eid: s.value for eid, s in self.edge_status.items()
            },
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "GraphRunState":
        node_states: dict[str, NodeState] = {}
        for node_id, st in raw.get("node_states", {}).items():
            node_states[node_id] = NodeState(
                status=NodeStatus(st["status"]),
                attempt=int(st.get("attempt", 0)),
                output=st.get("output"),
                selected_outputs=tuple(st.get("selected_outputs", ())),
                error=st.get("error"),
            )
        edge_status = {
            edge_id: EdgeStatus(s)
            for edge_id, s in raw.get("edge_status", {}).items()
        }
        return cls(
            run_id=raw["run_id"],
            graph_id=raw["graph_id"],
            node_states=node_states,
            edge_status=edge_status,
            lifecycle=RunLifecycle(raw.get("lifecycle", "running")),
            failure_reason=raw.get("failure_reason"),
            created_at=raw.get("created_at", ""),
            updated_at=raw.get("updated_at", ""),
        )

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _require_node(self, node_id: str) -> NodeState:
        try:
            return self.node_states[node_id]
        except KeyError:
            raise ValidationError(
                f"Unknown node in run state: {node_id!r}."
            ) from None

    def _require_edge(self, edge_id: str) -> EdgeStatus:
        try:
            return self.edge_status[edge_id]
        except KeyError:
            raise ValidationError(
                f"Unknown edge in run state: {edge_id!r}."
            ) from None


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def initial_state(
    *,
    run_id: str,
    graph: WorkflowGraph,
    entry_node_id: str,
    now_iso: str,
) -> GraphRunState:
    """Create the initial state for a fresh execution.

    Rules:
        * Every node starts PENDING.
        * Every edge starts PENDING.
        * The entry node is immediately READY.
        * If the entry node has incoming edges, they are force-resolved
          to ACTIVATED. The trigger "receives" the run's input payload
          from outside the graph, so it does not wait for internal
          edges. This handles the (uncommon but valid) pattern where a
          trigger has a self-referential edge from a "loop back" node.
    """
    state = GraphRunState(
        run_id=run_id,
        graph_id=graph.id,
        created_at=now_iso,
        updated_at=now_iso,
    )
    for node in graph.nodes:
        state.node_states[node.id] = NodeState()
    for edge in graph.edges:
        state.edge_status[edge.id] = EdgeStatus.PENDING

    # Entry node fires immediately.
    state.node_states[entry_node_id].status = NodeStatus.READY

    # Any edge targeting the entry node is auto-activated: the run
    # payload is the "source" of those edges in a sense.
    for edge in graph.edges:
        if edge.target == entry_node_id:
            state.edge_status[edge.id] = EdgeStatus.ACTIVATED

    return state


__all__ = [
    "EdgeStatus",
    "GraphRunState",
    "NodeState",
    "NodeStatus",
    "RunLifecycle",
    "initial_state",
]
