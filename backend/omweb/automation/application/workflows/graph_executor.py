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
    RunLifecycle,
)
from omweb.automation.domain.execution.retry import (
    DEFAULT_NODE_RETRY_POLICY,
    compute_backoff_seconds,
    is_transient_error,
)
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.domain.workflow.step import RetryPolicy
from omweb.automation.shared.signals import RunPausedForApproval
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
# Per-node credential resolution (P0-4)
# ---------------------------------------------------------------------------

CredentialResolver = Callable[
    [tuple[str, ...], "str | None"], Awaitable[dict[str, str]]
]
"""Async resolver for per-node credentials.

Called from ``_execute_node`` when a node's definition declares
``credential_refs``. Receives the tuple of keys (e.g.
``("telegram_bot_token",)``), returns a ``{key: value}`` dict of
resolved secrets.

Any exception here is treated as a node failure and routed
through the same error path as a regular execute() exception
(``_handle_node_failure``), so error edges still apply — a
missing credential is recoverable for graphs that define a
fallback branch.

When ``None`` (tests, legacy compositions), ``_execute_node``
skips resolution and passes ``{}`` to the executor — matching
the pre-P0-4 behavior. Nodes without ``credential_refs`` never
call the resolver.
"""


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
    credential_resolver: CredentialResolver | None = None
    """Per-node credential resolver (P0-4). When None, node
    execution proceeds without credentials — matching legacy
    behavior. Wired in production by ``omweb/main.py``."""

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
        else:
            # Resume handling (P1-1 + crash recovery).
            #
            # Two scenarios both require the same reset:
            #
            #   A. Resume after approval (P1-1): the previous
            #      worker paused here via mark_run_waiting_approval.
            #      We reset lifecycle → RUNNING so the loop
            #      continues, and reset RUNNING nodes → READY so
            #      they re-execute (this time finding the
            #      approved decision via the broker's
            #      find_approved lookup).
            #
            #   B. Crash recovery: a worker died mid-execution,
            #      leaving nodes in RUNNING. The lease has expired,
            #      a fresh worker has leased the run, and this is
            #      the first load after the crash. We MUST reset
            #      those nodes or the loop will see them as
            #      "busy" and mark the run STALLED.
            #
            # Re-executing is correct in both cases: node effects
            # must be idempotent per plan §11.8, and any side
            # effect that fired before the crash was either
            # delivered by the outbox (idempotency_key) or
            # rolled back with the DB transaction.
            _reset_needed = False
            if state.lifecycle is RunLifecycle.WAITING_APPROVAL:
                state.reset_for_resume(now_iso=now_fn())
                _reset_needed = True
            else:
                # Crash recovery: only reset nodes left in
                # RUNNING — do not touch RUNNING lifecycle
                # nodes otherwise.
                _before = state.updated_at
                state.reset_running_nodes(now_iso=now_fn())
                if state.updated_at != _before:
                    _reset_needed = True
            if _reset_needed:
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

        # P0-4: resolve credentials for this node, if it declares
        # any and a resolver is wired. On failure the node is
        # marked FAILED and routed through the same error path as
        # a regular execute() exception — a graph with a fallback
        # branch handles missing credentials gracefully, and a
        # graph without one fails the run with a clear message
        # naming the missing dependency.
        credentials: dict[str, str] = {}
        if definition.credential_refs and self.credential_resolver:
            try:
                # ``automation_id`` is available on services when the
                # run has an automation context. It lets the resolver
                # fall back to "the automation's single enabled
                # connection" when a credential_ref omits the
                # connection_id prefix.
                _automation_id = (
                    getattr(services, "automation_id", None)
                    if services is not None
                    else None
                )
                credentials = await self.credential_resolver(
                    definition.credential_refs,
                    _automation_id,
                )
            except Exception as exc:
                await self._handle_node_failure(
                    node_id=node_id,
                    graph=graph,
                    state=state,
                    exc=exc,
                    now_fn=now_fn,
                )
                return

        context = ExecutionContext(
            run_id=state.run_id,
            node_id=node_id,
            attempt=state.node_states[node_id].attempt,
            data_context=self._build_data_context(
                state=state, initial_data=initial_data
            ),
            credentials=credentials,
            now_iso=now_fn(),
            services=services,
        )

        # Resolve the effective retry policy for this node once
        # (cheap, deterministic) so the retry wrapper can use it
        # without re-inspecting the definition on every attempt.
        retry_policy = self._resolve_retry_policy(definition)

        # Heartbeat-wrapped execution with retry.
        #
        # The retry loop runs INSIDE ``heartbeat_scope`` so that
        # a long backoff sleep (e.g. 30s) does not lose the
        # lease: the heartbeat task keeps renewing while the
        # executor is inside ``asyncio.sleep``. A single lease
        # renewal interval shorter than the max backoff is
        # guaranteed by the queue layer's heartbeat cadence.
        try:
            if queue_item_id and worker_id and self.scheduler:
                async with heartbeat_scope(
                    scheduler=self.scheduler,
                    queue_item_id=queue_item_id,
                    worker_id=worker_id,
                    now_fn=now_fn,
                ):
                    result = await self._execute_with_retry(
                        executor=executor,
                        node=node,
                        definition=definition,
                        context=context,
                        state=state,
                        policy=retry_policy,
                        node_id=node_id,
                        now_fn=now_fn,
                    )
            else:
                result = await self._execute_with_retry(
                    executor=executor,
                    node=node,
                    definition=definition,
                    context=context,
                    state=state,
                    policy=retry_policy,
                    node_id=node_id,
                    now_fn=now_fn,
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
        except RunPausedForApproval as pause_exc:
            # P1-1: a node requested human approval. Persist
            # the pause in the durable state BEFORE re-raising,
            # so that:
            #
            #   * A crash immediately after this point leaves
            #     the state consistent (WAITING_APPROVAL), and
            #     a fresh worker sees it and does NOT re-execute.
            #   * The run_worker can read state.failure_reason
            #     to know which approval_id to record on the
            #     Run row.
            #
            # Do NOT mark the node FAILED — the run is paused,
            # not failed. On resume, reset_for_resume undoes
            # both this state change and the RUNNING node
            # status.
            state.mark_run_waiting_approval(
                approval_id=pause_exc.approval_id,
                now_iso=now_fn(),
            )
            await self.state_store.save(state)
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
    # Retry wrapper (P1-2)
    # ------------------------------------------------------------------

    def _resolve_retry_policy(
        self, definition: Any
    ) -> RetryPolicy:
        """Pick the retry policy for a node definition.

        Priority:
          1. ``supports_retry=False`` on the definition → single
             attempt, regardless of ``default_retry``.
          2. ``definition.default_retry`` → the node's own policy.
          3. ``DEFAULT_NODE_RETRY_POLICY`` → runtime default
             (3 attempts, 1s/2s backoff, 30s cap).

        The resolution is deterministic and side-effect-free, so
        it can be called on every node execution without a
        cache. Policy is not serialized into ``GraphRunState`` —
        a crash mid-retry resumes with whatever the CURRENT
        definition says, matching the plan's "definition is
        authoritative" rule.
        """
        if not getattr(definition, "supports_retry", True):
            return RetryPolicy(max_attempts=1)
        explicit = getattr(definition, "default_retry", None)
        if explicit is not None:
            return explicit
        return DEFAULT_NODE_RETRY_POLICY

    async def _execute_with_retry(
        self,
        *,
        executor: NodeExecutor,
        node: GraphNode,
        definition: Any,
        context: ExecutionContext,
        state: GraphRunState,
        policy: RetryPolicy,
        node_id: str,
        now_fn: Callable[[], str],
    ) -> NodeResult:
        """Execute a node with bounded retries on transient errors.

        Behavior:
          * ``max_attempts <= 1`` → single attempt, no wrapper.
          * Non-transient errors fail immediately (see
            ``is_transient_error`` for the classification).
          * Transient errors trigger a backoff sleep and another
            attempt, up to ``max_attempts``.
          * ``LeaseLostError`` and ``asyncio.CancelledError`` are
            never retried — they signal external ownership
            changes, not node failures.
          * ``RunPausedForApproval`` is never retried — the
            node is waiting, not failing.

        State bookkeeping:
          * ``mark_node_retry`` increments the durable attempt
            counter BEFORE the backoff sleep. A crash during
            sleep leaves ``attempt=N`` persisted, so recovery
            resumes the loop from ``attempt=N+1``.
          * The state remains in ``RUNNING`` between attempts
            (no intermediate ``RETRYING`` state) — the scheduler
            only inspects ``SUCCEEDED``/``FAILED``/``PENDING``,
            so a RUNNING node is treated as "in flight, do not
            touch" across the retry loop.
        """
        if policy.max_attempts <= 1:
            return await executor.execute(
                node=node,
                definition=definition,
                context=context,
            )

        last_exc: BaseException | None = None
        for attempt in range(1, policy.max_attempts + 1):
            try:
                return await executor.execute(
                    node=node,
                    definition=definition,
                    context=context,
                )
            except (LeaseLostError, asyncio.CancelledError):
                # Never retry — external state has changed.
                raise
            except RunPausedForApproval:
                # Paused, not failed. Let the caller persist the
                # pause and release the queue item.
                raise
            except Exception as exc:
                last_exc = exc

                if not is_transient_error(exc):
                    logger.info(
                        "graph_executor.node_permanent_failure",
                        extra={
                            "run_id": state.run_id,
                            "node_id": node_id,
                            "attempt": attempt,
                            "error_type": type(exc).__name__,
                            "error_message": str(exc)[:200],
                        },
                    )
                    raise

                if attempt >= policy.max_attempts:
                    logger.warning(
                        "graph_executor.node_retries_exhausted",
                        extra={
                            "run_id": state.run_id,
                            "node_id": node_id,
                            "attempts_made": attempt,
                            "error_type": type(exc).__name__,
                            "error_message": str(exc)[:200],
                        },
                    )
                    raise

                delay = compute_backoff_seconds(policy, attempt)
                logger.info(
                    "graph_executor.node_retry_scheduled",
                    extra={
                        "run_id": state.run_id,
                        "node_id": node_id,
                        "attempt": attempt,
                        "max_attempts": policy.max_attempts,
                        "backoff_seconds": delay,
                        "error_type": type(exc).__name__,
                        "error_message": str(exc)[:200],
                    },
                )

                # Persist the attempt BEFORE the sleep — a crash
                # during sleep is recoverable: the state shows
                # attempt=N, and the next worker resumes the
                # retry loop from attempt=N+1.
                state.mark_node_retry(
                    node_id, now_iso=now_fn()
                )
                await self.state_store.save(state)

                await asyncio.sleep(delay)

        # Unreachable — the loop either returns or raises.
        # Defensive raise for type narrowing.
        if last_exc is not None:
            raise last_exc
        raise RuntimeError(
            "_execute_with_retry fell through the loop without "
            "raising or returning."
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
    "CredentialResolver",
    "GraphExecutor",
    "GraphStateStore",
    "InMemoryGraphStateStore",
]
