# backend/omweb/automation/application/workflows/graph_executor.py

"""Graph Executor — the runtime loop that replaces the V1 step loop.

The V1 executor iterated ``workflow.steps`` in list order. The Graph
Executor instead:

    1. Loads the CompiledGraph (definitions resolved, adjacency
       precomputed).
    2. Loads or initializes a GraphRunState (durable checkpoint).
    3. Loops:
        a. Ask the scheduler for READY nodes.
        b. Execute each ready node via its NodeExecutor, wrapped in
           a lease heartbeat.
        c. On success: mark SUCCEEDED, resolve outgoing edges
           (ACTIVATED / NOT_ACTIVATED per selected_outputs).
        d. On failure: mark FAILED, try to route via "error" edge.
           If no error edge exists, mark the run FAILED.
        e. Persist the checkpoint.
    4. Terminate when no ready nodes remain (either all succeeded
       → run SUCCEEDED, or the graph stalls → run STALLED).

Design rules (ADR-002, ADR-004, ADR-005, Blueprint §11):
  * The executor does NOT consult step ordering. It calls the
    scheduler, which reads state only.
  * Every node result is persisted BEFORE edges are activated. If
    the process crashes between the two, recovery is: node
    succeeded in state (loaded), edges still PENDING → resolve
    edges from the persisted selected_outputs on resume. This
    makes activation crash-safe.
  * Idempotency: on resume, if a node is already SUCCEEDED, the
    scheduler will not return it as ready. The executor never
    re-executes a succeeded node.
  * Cancellation: the executor checks a ``cancel_event`` between
    each batch. This is the point where the queue's
    ``lease_owner`` is rechecked — if we no longer own it, we
    abort without touching state.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.workflows.graph_compile import (
    CompiledGraph,
)
from omweb.automation.application.workflows.graph_scheduler import (
    get_ready_nodes,
    is_stalled,
    resolve_failure_routing,
    resolve_outgoing_edges,
)
from omweb.automation.application.workflows.heartbeat import (
    LeaseLostError,
    heartbeat_scope,
)
from omweb.automation.domain.execution.graph_run_state import (
    GraphRunState,
    NodeStatus,
)
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.ports.execution_scheduler import (
    ExecutionSchedulerPort,
)
from omweb.automation.ports.node_executor import (
    ExecutionContext,
    NodeExecutor,
    NodeResult,
)
from omweb.automation.shared.errors import (
    ConcurrencyError,
    ValidationError,
)


logger = logging.getLogger("omweb.automation.graph_executor")


# ---------------------------------------------------------------------------
# State persistence abstraction
# ---------------------------------------------------------------------------


class GraphStateStore:
    """Persistence contract for ``GraphRunState``.

    Implementations: in-memory (tests), SQL (production). The
    executor calls ``save`` after every node completes. Recovery
    calls ``load`` before resuming.
    """

    async def load(self, run_id: str) -> GraphRunState | None:
        """Return the persisted state for ``run_id``, or None."""
        raise NotImplementedError

    async def save(self, state: GraphRunState) -> None:
        """Persist the current state. Must be durable before return."""
        raise NotImplementedError


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------


@dataclass
class GraphExecutor:
    """Executes a CompiledGraph to completion.

    The executor is stateless between runs — all state lives in the
    ``GraphRunState`` passed in. This makes it safe to instantiate
    per-run in a worker.

    Attributes:
        catalog: NodeCatalog for resolving NodeDefinition → executor.
        state_store: Durable store for GraphRunState.
        scheduler: Optional ExecutionSchedulerPort for heartbeat
            renewal. When None (tests), heartbeat is skipped.
        max_concurrency: Maximum nodes executed per batch. Defaults
            to 1 for safety; increase once merge semantics are
            proven.
    """

    catalog: NodeCatalog
    state_store: GraphStateStore
    scheduler: ExecutionSchedulerPort | None = None
    max_concurrency: int = 1

    async def execute(
        self,
        *,
        graph: CompiledGraph,
        run_id: str,
        initial_data: dict[str, Any],
        queue_item_id: str | None = None,
        worker_id: str | None = None,
        now_fn: Callable[[], str],
        cancel_event: asyncio.Event | None = None,
        services: Any | None = None,
    ) -> GraphRunState:
        """Execute ``graph`` to a terminal state.

        Args:
            graph: The compiled graph. Never mutated.
            run_id: Owning run.
            initial_data: Trigger payload exposed as
                ``data_context["trigger"]``.
            queue_item_id: Required for heartbeat. If None, no
                heartbeat is performed (tests only).
            worker_id: Required with ``queue_item_id``.
            now_fn: Returns the current ISO 8601 UTC timestamp.
            cancel_event: When set, the executor aborts and marks
                the run CANCELLED.

        Returns:
            The final GraphRunState (in memory; also persisted via
            ``state_store.save``).
        """
        # 1. Load or initialize state.
        state = await self.state_store.load(run_id)
        if state is None:
            state = self._init_state(
                graph=graph,
                run_id=run_id,
                now_iso=now_fn(),
                initial_data=initial_data,
            )
            await self.state_store.save(state)

        # 2. Reconcile any half-finished edges (crash recovery).
        #    If a node is SUCCEEDED but has pending outgoing edges,
        #    finish resolving them from its persisted selected_outputs.
        await self._reconcile_pending_edges(
            graph=graph, state=state, now_iso=now_fn()
        )

        # 3. Main loop.
        while not state.is_terminal:
            if cancel_event is not None and cancel_event.is_set():
                state.mark_run_cancelled(now_iso=now_fn())
                await self.state_store.save(state)
                return state

            ready = get_ready_nodes(state)
            if not ready:
                if is_stalled(state):
                    pending = list(state.pending_nodes())
                    state.mark_run_stalled(
                        now_iso=now_fn(),
                        message=(
                            f"Execution stalled. Pending nodes: "
                            f"{pending}."
                        ),
                    )
                    await self.state_store.save(state)
                    return state
                # No ready, no stall → all nodes terminal.
                # Success requires: no node in FAILED that reached
                # us without error routing (handled above), no
                # PENDING.
                state.mark_run_succeeded(now_iso=now_fn())
                await self.state_store.save(state)
                return state

            batch = ready[: self.max_concurrency]
            for node_id in batch:
                if state.is_terminal:
                    break
                await self._execute_node(
                    node_id=node_id,
                    graph=graph,
                    state=state,
                    initial_data=initial_data,
                    queue_item_id=queue_item_id,
                    worker_id=worker_id,
                    now_fn=now_fn,
                    services=services,
                )
                await self.state_store.save(state)

            # If any node in the batch failed and could not be
            # routed, state is already terminal — break out.
            if state.is_terminal:
                break

        return state

    # ------------------------------------------------------------------
    # Node execution
    # ------------------------------------------------------------------

    async def _execute_node(
        self,
        *,
        node_id: str,
        graph: CompiledGraph,
        state: GraphRunState,
        initial_data: dict[str, Any],
        queue_item_id: str | None,
        worker_id: str | None,
        now_fn: Callable[[], str],
        services: Any | None = None,
    ) -> None:
        node = graph.get_node(node_id)
        definition = graph.get_definition(node_id)
        executor = self.catalog.resolve_executor(definition)

        state.mark_node_running(node_id, now_iso=now_fn())
        await self.state_store.save(state)

        # Build the execution context. Credentials would be resolved
        # here via the Credential Store — left as a stub for the
        # credential integration phase (ST-004).
        context = ExecutionContext(
            run_id=state.run_id,
            node_id=node_id,
            attempt=state.node_states[node_id].attempt,
            data_context=self._build_data_context(
                state=state, initial_data=initial_data
            ),
            credentials={},
            now_iso=now_fn(),
            services=services,
        )

        # Heartbeat-wrapped execution.
        try:
            if queue_item_id and worker_id and self.scheduler:
                async with heartbeat_scope(
                    scheduler=self.scheduler,
                    queue_item_id=queue_item_id,
                    worker_id=worker_id,
                    now_fn=now_fn,
                ):
                    result = await executor.execute(
                        node=node,
                        definition=definition,
                        context=context,
                    )
            else:
                result = await executor.execute(
                    node=node,
                    definition=definition,
                    context=context,
                )
        except LeaseLostError:
            # The worker no longer owns the queue item. Do NOT
            # touch state — another worker owns it now.
            logger.error(
                "executor.lease_lost",
                extra={"run_id": state.run_id, "node_id": node_id},
            )
            raise
        except asyncio.CancelledError:
            # External cancellation. Leave the node in RUNNING —
            # another worker will resume it if appropriate.
            raise
        except Exception as exc:
            await self._handle_node_failure(
                node_id=node_id,
                graph=graph,
                state=state,
                exc=exc,
                now_fn=now_fn,
            )
            return

        # Success path.
        state.mark_node_succeeded(
            node_id=node_id,
            output=result.output,
            selected_outputs=result.selected_outputs,
            now_iso=now_fn(),
        )
        resolve_outgoing_edges(
            node_id=node_id,
            selected_outputs=result.selected_outputs,
            graph=graph,
            state=state,
            now_iso=now_fn(),
        )

    async def _handle_node_failure(
        self,
        *,
        node_id: str,
        graph: CompiledGraph,
        state: GraphRunState,
        exc: Exception,
        now_fn: Callable[[], str],
    ) -> None:
        error = {
            "code": "node_execution_failed",
            "message": str(exc),
            "node_id": node_id,
            "type": type(exc).__name__,
        }
        state.mark_node_failed(
            node_id=node_id, error=error, now_iso=now_fn()
        )
        routed = resolve_failure_routing(
            node_id=node_id,
            graph=graph,
            state=state,
            now_iso=now_fn(),
        )
        if not routed:
            state.mark_run_failed(
                code="unrecoverable_node_failure",
                message=(
                    f"Node {node_id!r} failed and has no error route. "
                    f"Cause: {exc}"
                ),
                now_iso=now_fn(),
            )

    # ------------------------------------------------------------------
    # Recovery helpers
    # ------------------------------------------------------------------

    async def _reconcile_pending_edges(
        self,
        *,
        graph: CompiledGraph,
        state: GraphRunState,
        now_iso: str,
    ) -> None:
        """Resolve edges of SUCCEEDED nodes whose edges are still
        PENDING (crash between success and edge activation).

        The scheduler will not return these nodes as ready, but
        their outgoing edges must be resolved for downstream nodes
        to progress.
        """
        for node_id, node_state in state.node_states.items():
            if node_state.status is not NodeStatus.SUCCEEDED:
                continue
            outgoing = graph.outgoing.get(node_id, ())
            if not outgoing:
                continue
            has_pending = any(
                state.edge_state(e.id).value == "pending"
                for e in outgoing
            )
            if not has_pending:
                continue
            resolve_outgoing_edges(
                node_id=node_id,
                selected_outputs=node_state.selected_outputs,
                graph=graph,
                state=state,
                now_iso=now_iso,
            )

    # ------------------------------------------------------------------
    # Context building
    # ------------------------------------------------------------------

    def _build_data_context(
        self,
        *,
        state: GraphRunState,
        initial_data: dict[str, Any],
    ) -> dict[str, Any]:
        """Assemble the template substitution bag.

        Shape: ``{"trigger": <initial_data>, "<node_id>": <output>,
        ...}``. Every node that has produced an output is included,
        regardless of whether its outgoing edges activated — this
        matches n8n's behavior and lets error handlers reference
        the failed node's output.
        """
        bag: dict[str, Any] = {"trigger": dict(initial_data or {})}
        bag.update(state.succeeded_node_outputs())
        return bag

    # ------------------------------------------------------------------
    # State initialization
    # ------------------------------------------------------------------

    def _init_state(
        self,
        *,
        graph: CompiledGraph,
        run_id: str,
        now_iso: str,
        initial_data: dict[str, Any],
    ) -> GraphRunState:
        from omweb.automation.domain.execution.graph_run_state import (
            initial_state,
        )

        return initial_state(
            run_id=run_id,
            graph=graph.graph,
            entry_node_id=graph.entry_node_id,
            now_iso=now_iso,
        )


# ---------------------------------------------------------------------------
# In-memory state store (for tests + initial rollout)
# ---------------------------------------------------------------------------


class InMemoryGraphStateStore(GraphStateStore):
    """Trivial in-memory store. For tests and single-worker trials.

    Not durable — a process restart loses all state. Production
    MUST use the SQL-backed store (added in a follow-up file).
    """

    def __init__(self) -> None:
        self._states: dict[str, GraphRunState] = {}

    async def load(self, run_id: str) -> GraphRunState | None:
        return self._states.get(run_id)

    async def save(self, state: GraphRunState) -> None:
        self._states[state.run_id] = state


__all__ = [
    "GraphExecutor",
    "GraphStateStore",
    "InMemoryGraphStateStore",
]
