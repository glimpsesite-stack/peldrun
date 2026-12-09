# backend/omweb/automation/ports/node_executor.py

"""NodeExecutor port — the runtime contract for executing a single node.

Every node type (built-in, connector-backed, or plugin) MUST provide
an executor that satisfies this Protocol. The Graph Runtime resolves
executors by ``NodeDefinition.executor_key`` against the Node Catalog;
it never imports user-supplied module names directly (see ADR-006).

Design rules (Blueprint ADR-003, ADR-006, §11.4, §11.5, §26):
  * The executor receives an immutable ``ExecutionContext``; it MUST
    NOT reach for any ambient state (DB session, global clock,
    environment variables). Everything it needs is in the context.
  * The executor returns a ``NodeResult`` describing which output
    handles are active. It does NOT decide which downstream node
    runs next — that is the Graph Scheduler's job.
  * The executor MUST be idempotent with respect to its own output
    when given the same context and parameters. Side effects are
    permitted but must be idempotency-keyed (see ADR-005).

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.shared.errors import ValidationError


# ---------------------------------------------------------------------------
# Execution context
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ExecutionContext:
    """Immutable snapshot of a run's state visible to a node executor.

    Attributes:
        run_id: Owning run.
        node_id: The graph node being executed. Redundant with
            ``GraphNode.id`` but explicit so executors that only
            receive a context (e.g. retries) can log correctly.
        attempt: 1-indexed attempt number for this (run, node) pair.
            Stable per attempt; changes on retry.
        data_context: Resolved data bag for ``{{path}}`` template
            substitution. Shape: ``{"trigger": <run.input_payload>,
            "<other_node_id>": <that node's output>, ...}``. Populated
            by the scheduler from the accumulated run state — never
            mutated by executors.
        credentials: Resolved credential values for this node's
            ``credential_refs``. Keyed by the slot name in
            ``GraphNode.credential_refs``. The executor MUST NOT log,
            persist, or return these values. The runtime zeroes the
            dict after the executor returns.
        now_iso: ISO 8601 UTC timestamp of when this attempt started.
            Executors that need "current time" MUST use this value
            rather than calling ``datetime.now()`` — this is what
            makes replay and testing deterministic.
        services: Optional service bag (policy broker, delivery port,
            model gateway, automation scope). Nodes that need these
            services read them from here. Nodes that do not (e.g.
            ``core.transform``) ignore this field entirely. When
            ``None``, executors that need a service will raise a
            clear ``ExecutionError`` — this is the expected behavior
            for runtimes that lack the service (unit tests, the
            ``/test`` endpoint running without a live automation
            context).
    """

    run_id: str
    node_id: str
    attempt: int
    data_context: dict[str, Any] = field(default_factory=dict)
    credentials: dict[str, Any] = field(default_factory=dict)
    now_iso: str = ""
    services: Any | None = None
    upstream_inputs: dict[str, Any] = field(default_factory=dict)
    """Values that flowed into this node's input ports.

    Keyed by ``target_handle`` (the port id on THIS node). For
    every incoming edge that was ACTIVATED in this run, the
    source node's ``output`` is placed under the edge's target
    handle.

    Example: if ``tools_provider`` (output ``{"tools": [...]}``)
    is wired to ``agent.run``'s ``tools`` input port, then
    ``upstream_inputs["tools"] == {"tools": [...]}``.

    Populated by ``GraphExecutor._execute_node`` from
    ``graph.incoming``. Absent for edges that were NOT activated
    (branch not taken) or whose source node failed.

    Executors that consume port-based inputs (``agent.run``,
    ``tool.run``, etc.) read this dict FIRST; they fall back to
    ``node.parameters`` when the port has no incoming edge.
    """
    """Optional ``ExecutionServices`` instance. Typed as ``Any`` to
    avoid a circular import (ports.execution_services imports the
    PolicyBrokerPort, DeliveryPort, and ModelGateway protocols,
    which in turn import from domain modules). Executors that need
    the services import ``ExecutionServices`` and check
    ``isinstance(context.services, ExecutionServices)`` before use."""

    def __post_init__(self) -> None:
        if not self.run_id:
            raise ValidationError(
                "ExecutionContext.run_id must be non-empty."
            )
        if not self.node_id:
            raise ValidationError(
                "ExecutionContext.node_id must be non-empty."
            )
        if self.attempt < 1:
            raise ValidationError(
                "ExecutionContext.attempt must be >= 1."
            )


# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NodeResult:
    """Outcome of executing a single node once.

    Attributes:
        output: The node's output payload. Feeds the run's
            ``data_context`` under the node's id so downstream nodes
            can reference it via ``{{<node_id>.<field>}}``.
        selected_outputs: Tuple of output handle ids that are ACTIVE
            for this execution. Must be a subset of the NodeDefinition's
            declared output ports. A node with a single ``"main"``
            output typically returns ``("main",)``. A Condition returns
            exactly one of ``("true",)`` or ``("false",)``.
            An End node returns ``()``.
        metadata: Optional opaque metadata (durations, provider
            response ids, token usage). Never used by the runtime for
            routing decisions — purely for observability.
    """

    output: dict[str, Any]
    selected_outputs: tuple[str, ...]
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.output, dict):
            raise ValidationError(
                "NodeResult.output must be a dict."
            )
        for handle in self.selected_outputs:
            if not isinstance(handle, str) or not handle.strip():
                raise ValidationError(
                    f"NodeResult.selected_outputs contains an empty "
                    f"or non-string handle: {handle!r}."
                )


# ---------------------------------------------------------------------------
# Executor protocol
# ---------------------------------------------------------------------------


@runtime_checkable
class NodeExecutor(Protocol):
    """Runtime contract for executing a single node.

    Implementations MUST be:
      * **Stateless.** All state comes from ``context`` and ``node``.
        Nothing may be cached across invocations.
      * **Deterministic given identical inputs.** Use
        ``context.now_iso`` instead of ``datetime.now()``; avoid
        random values unless seeded from deterministic inputs.
      * **Side-effect-aware.** External side effects must be keyed by
        ``(context.run_id, context.node_id, item_identity)`` so that
        retries are idempotent (see ADR-005).

    Implementations MUST NOT:
      * Log the values in ``context.credentials``.
      * Persist ``context.credentials`` anywhere.
      * Return ``context.credentials`` (or any subset) inside
        ``NodeResult.output`` or ``NodeResult.metadata``.
      * Raise ``RunPausedForApproval`` for nodes that are not
        approval-gate nodes; the runtime catches this signal only
        for the ``core.approval`` node type.
    """

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult: ...


__all__ = ["ExecutionContext", "NodeExecutor", "NodeResult"]
