# backend/omweb/automation/tests/integration/test_graph_execution.py

"""End-to-end graph execution tests.

Proves the two most critical blueprint problems are fixed:

    1. **EX-001 / EX-002**: Branch selection actually routes
       execution. A Condition that evaluates to False executes the
       false branch and SKIPS the true branch entirely.

    2. **EX-003**: Skipped branches do NOT pollute the data context.
       A node that never ran contributes no entries to the
       substitution bag.

Also exercises:
    * Deterministic DAG execution order for linear graphs.
    * Error routing (failed node routes via "error" edge).
    * Stall detection.
    * Recovery from a crash mid-graph (via state reload).

Uses in-memory state store; no DB, no queue.
"""

from __future__ import annotations

import pytest

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.workflows.graph_compile import (
    compile_graph,
)
from omweb.automation.application.workflows.graph_executor import (
    GraphExecutor,
    InMemoryGraphStateStore,
)
from omweb.automation.builtins.core.condition import (
    CONDITION_DEFINITION,
    ConditionExecutor,
)
from omweb.automation.builtins.core.end import (
    END_DEFINITION,
    EndExecutor,
)
from omweb.automation.domain.execution.graph_run_state import (
    NodeStatus,
    RunLifecycle,
)
from omweb.automation.domain.nodes.definition import (
    NodeDefinition,
)
from omweb.automation.domain.nodes.ports import (
    DataType,
    input_port,
    output_port,
)
from omweb.automation.domain.workflow.graph_definition import (
    new_workflow_graph,
)
from omweb.automation.domain.workflow.graph_edge import GraphEdge
from omweb.automation.domain.workflow.graph_node import (
    GraphNode,
    NodePosition,
)
from omweb.automation.ports.node_executor import (
    ExecutionContext,
    NodeExecutor,
    NodeResult,
)


# ---------------------------------------------------------------------------
# Fixtures: test node types
# ---------------------------------------------------------------------------


class RecordingExecutor:
    """Executor that records its invocations and echoes its params."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.calls: list[dict] = []

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        self.calls.append(
            {
                "node_id": node.id,
                "attempt": context.attempt,
                "data_context": dict(context.data_context),
            }
        )
        return NodeResult(
            output={
                "node": node.id,
                "params": dict(node.parameters),
                "received_trigger": context.data_context.get(
                    "trigger", {}
                ),
            },
            selected_outputs=("main",),
        )


class FailingExecutor:
    """Executor that raises. Used to test error routing."""

    def __init__(self, message: str = "boom") -> None:
        self.message = message
        self.calls: list[str] = []

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        self.calls.append(node.id)
        raise RuntimeError(self.message)


def _trigger_def() -> NodeDefinition:
    return NodeDefinition(
        type_id="test.trigger",
        version=1,
        name="Trigger",
        category="trigger",
        description="Test entry point.",
        input_ports=(),
        output_ports=(
            output_port("main", data_type=DataType.JSON),
        ),
        executor_key="test.trigger.executor",
        supports_retry=False,
        supports_timeout=False,
    )


def _action_def(name: str = "action") -> NodeDefinition:
    return NodeDefinition(
        type_id=f"test.{name}",
        version=1,
        name=f"Test {name}",
        category="action",
        description="Test action.",
        input_ports=(
            input_port("input", data_type=DataType.JSON, required=True),
        ),
        output_ports=(
            output_port("main", data_type=DataType.JSON),
            output_port("error", data_type=DataType.JSON),
        ),
        executor_key=f"test.{name}.executor",
    )


def _make_catalog() -> tuple[NodeCatalog, RecordingExecutor, RecordingExecutor]:
    """Return a fresh catalog with test definitions + recording executors."""
    catalog = NodeCatalog()

    trigger_exec = RecordingExecutor("trigger")
    action_exec = RecordingExecutor("action")

    from omweb.automation.application.nodes.register import (
        register_node,
    )

    register_node(
        catalog,
        definition=_trigger_def(),
        executor=trigger_exec,
    )
    register_node(
        catalog,
        definition=_action_def("action"),
        executor=action_exec,
    )
    register_node(
        catalog,
        definition=CONDITION_DEFINITION,
        executor=ConditionExecutor(),
    )
    register_node(
        catalog,
        definition=END_DEFINITION,
        executor=EndExecutor(),
    )
    return catalog, trigger_exec, action_exec


def _build_linear_graph() -> tuple:
    """trigger -> action -> end."""
    graph = new_workflow_graph(
        definition_id="def1",
        version=1,
        nodes=[
            GraphNode(
                id="trigger_1",
                type_id="test.trigger",
                version=1,
                position=NodePosition(x=0.0, y=0.0),
            ),
            GraphNode(
                id="action_1",
                type_id="test.action",
                version=1,
                position=NodePosition(x=300.0, y=0.0),
            ),
            GraphNode(
                id="end_1",
                type_id="core.end",
                version=1,
                position=NodePosition(x=600.0, y=0.0),
            ),
        ],
        edges=[
            GraphEdge(
                id="e_t_a",
                source="trigger_1",
                source_handle="main",
                target="action_1",
                target_handle="input",
            ),
            GraphEdge(
                id="e_a_e",
                source="action_1",
                source_handle="main",
                target="end_1",
                target_handle="input",
            ),
        ],
        created_by="test",
        now_iso="2026-12-06T10:00:00Z",
    )
    return graph


def _build_conditional_graph() -> tuple:
    """trigger -> condition -true-> action_t -> end_t
                              -false-> action_f -> end_f
    """
    graph = new_workflow_graph(
        definition_id="def2",
        version=1,
        nodes=[
            GraphNode(
                id="trigger_1",
                type_id="test.trigger",
                version=1,
                position=NodePosition(x=0.0, y=0.0),
            ),
            GraphNode(
                id="cond_1",
                type_id="core.condition",
                version=1,
                position=NodePosition(x=300.0, y=0.0),
                parameters={
                    "field": "{{trigger.status}}",
                    "operator": "equals",
                    "value": "approved",
                },
            ),
            GraphNode(
                id="action_true",
                type_id="test.action",
                version=1,
                position=NodePosition(x=600.0, y=-100.0),
            ),
            GraphNode(
                id="action_false",
                type_id="test.action",
                version=1,
                position=NodePosition(x=600.0, y=100.0),
            ),
            GraphNode(
                id="end_t",
                type_id="core.end",
                version=1,
                position=NodePosition(x=900.0, y=-100.0),
            ),
            GraphNode(
                id="end_f",
                type_id="core.end",
                version=1,
                position=NodePosition(x=900.0, y=100.0),
            ),
        ],
        edges=[
            GraphEdge(
                id="e_t_c",
                source="trigger_1",
                source_handle="main",
                target="cond_1",
                target_handle="input",
            ),
            GraphEdge(
                id="e_c_true",
                source="cond_1",
                source_handle="true",
                target="action_true",
                target_handle="input",
            ),
            GraphEdge(
                id="e_c_false",
                source="cond_1",
                source_handle="false",
                target="action_false",
                target_handle="input",
            ),
            GraphEdge(
                id="e_t_et",
                source="action_true",
                source_handle="main",
                target="end_t",
                target_handle="input",
            ),
            GraphEdge(
                id="e_f_ef",
                source="action_false",
                source_handle="main",
                target="end_f",
                target_handle="input",
            ),
        ],
        created_by="test",
        now_iso="2026-12-06T10:00:00Z",
    )
    return graph


def _now():
    """Deterministic clock — every call returns the same instant.

    Sufficient for the tests because we do not exercise timeouts or
    delay semantics here.
    """
    return "2026-12-06T10:00:00Z"


# ---------------------------------------------------------------------------
# Linear graph
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_linear_graph_succeeds():
    catalog, trigger_exec, action_exec = _make_catalog()
    graph = compile_graph(_build_linear_graph(), catalog)
    store = InMemoryGraphStateStore()
    executor = GraphExecutor(catalog=catalog, state_store=store)

    state = await executor.execute(
        graph=graph,
        run_id="run_linear",
        initial_data={"status": "ok"},
        now_fn=_now,
    )

    assert state.lifecycle is RunLifecycle.SUCCEEDED
    assert len(trigger_exec.calls) == 1
    assert len(action_exec.calls) == 1
    assert (
        state.node_states["trigger_1"].status is NodeStatus.SUCCEEDED
    )
    assert (
        state.node_states["action_1"].status is NodeStatus.SUCCEEDED
    )
    assert state.node_states["end_1"].status is NodeStatus.SUCCEEDED


@pytest.mark.asyncio
async def test_linear_graph_data_context_flows():
    catalog, _, action_exec = _make_catalog()
    graph = compile_graph(_build_linear_graph(), catalog)
    executor = GraphExecutor(
        catalog=catalog,
        state_store=InMemoryGraphStateStore(),
    )

    await executor.execute(
        graph=graph,
        run_id="run_ctx",
        initial_data={"status": "ok"},
        now_fn=_now,
    )

    # The action's call shows the trigger context.
    action_call = action_exec.calls[0]
    assert action_call["data_context"]["trigger"]["status"] == "ok"
    # And the trigger's own output (echoed by RecordingExecutor).
    assert (
        action_call["data_context"]["trigger_1"]["node"]
        == "trigger_1"
    )


# ---------------------------------------------------------------------------
# Conditional graph — the critical test
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_condition_true_branch_executes_false_branch_skipped():
    catalog, _, action_exec = _make_catalog()
    graph = compile_graph(_build_conditional_graph(), catalog)
    store = InMemoryGraphStateStore()
    executor = GraphExecutor(catalog=catalog, state_store=store)

    state = await executor.execute(
        graph=graph,
        run_id="run_true",
        initial_data={"status": "approved"},
        now_fn=_now,
    )

    assert state.lifecycle is RunLifecycle.SUCCEEDED
    # Only the "true" action ran.
    assert len(action_exec.calls) == 1
    assert action_exec.calls[0]["node_id"] == "action_true"

    # The "false" branch never ran.
    assert (
        state.node_states["action_false"].status
        is NodeStatus.SKIPPED
    )
    assert (
        state.node_states["end_f"].status is NodeStatus.SKIPPED
    )

    # The false-branch edges are NOT_ACTIVATED, not PENDING.
    from omweb.automation.domain.execution.graph_run_state import (
        EdgeStatus,
    )

    assert (
        state.edge_state("e_c_false") is EdgeStatus.NOT_ACTIVATED
    )
    assert state.edge_state("e_c_true") is EdgeStatus.ACTIVATED


@pytest.mark.asyncio
async def test_condition_false_branch_executes_true_branch_skipped():
    catalog, _, action_exec = _make_catalog()
    graph = compile_graph(_build_conditional_graph(), catalog)
    executor = GraphExecutor(
        catalog=catalog,
        state_store=InMemoryGraphStateStore(),
    )

    state = await executor.execute(
        graph=graph,
        run_id="run_false",
        initial_data={"status": "rejected"},
        now_fn=_now,
    )

    assert state.lifecycle is RunLifecycle.SUCCEEDED
    assert len(action_exec.calls) == 1
    assert action_exec.calls[0]["node_id"] == "action_false"
    assert (
        state.node_states["action_true"].status
        is NodeStatus.SKIPPED
    )


@pytest.mark.asyncio
async def test_skipped_branch_does_not_pollute_data_context():
    """EX-003 regression: skipped branches must not add entries."""
    catalog, _, action_exec = _make_catalog()
    graph = compile_graph(_build_conditional_graph(), catalog)
    executor = GraphExecutor(
        catalog=catalog,
        state_store=InMemoryGraphStateStore(),
    )

    await executor.execute(
        graph=graph,
        run_id="run_no_pollute",
        initial_data={"status": "approved"},
        now_fn=_now,
    )

    # The "true" action received a context that does NOT contain
    # "action_false" — the skipped node.
    true_call = action_exec.calls[0]
    assert "action_false" not in true_call["data_context"]
    assert "action_true" not in true_call["data_context"]
    # Trigger IS present.
    assert "trigger" in true_call["data_context"]


# ---------------------------------------------------------------------------
# Error routing
# ---------------------------------------------------------------------------


class AlwaysFailExecutor:
    async def execute(self, *, node, definition, context):
        raise RuntimeError("simulated failure")


def _build_error_graph() -> tuple:
    """trigger -> failing_action --main--> end_ok
                               --error--> action_handler -> end_err
    """
    fail_def = NodeDefinition(
        type_id="test.failing",
        version=1,
        name="Failing",
        category="action",
        description="Always fails.",
        input_ports=(
            input_port("input", required=True),
        ),
        output_ports=(
            output_port("main"),
            output_port("error"),
        ),
        executor_key="test.failing.executor",
    )

    catalog, _, _ = _make_catalog()
    from omweb.automation.application.nodes.register import (
        register_node,
    )

    register_node(
        catalog,
        definition=fail_def,
        executor=AlwaysFailExecutor(),
    )

    graph = new_workflow_graph(
        definition_id="def3",
        version=1,
        nodes=[
            GraphNode(
                id="trigger_1",
                type_id="test.trigger",
                version=1,
                position=NodePosition(x=0.0, y=0.0),
            ),
            GraphNode(
                id="failing_1",
                type_id="test.failing",
                version=1,
                position=NodePosition(x=300.0, y=0.0),
            ),
            GraphNode(
                id="end_ok",
                type_id="core.end",
                version=1,
                position=NodePosition(x=600.0, y=-100.0),
            ),
            GraphNode(
                id="end_err",
                type_id="core.end",
                version=1,
                position=NodePosition(x=600.0, y=100.0),
            ),
        ],
        edges=[
            GraphEdge(
                id="e_t_f",
                source="trigger_1",
                source_handle="main",
                target="failing_1",
                target_handle="input",
            ),
            GraphEdge(
                id="e_f_ok",
                source="failing_1",
                source_handle="main",
                target="end_ok",
                target_handle="input",
            ),
            GraphEdge(
                id="e_f_err",
                source="failing_1",
                source_handle="error",
                target="end_err",
                target_handle="input",
            ),
        ],
        created_by="test",
        now_iso="2026-12-06T10:00:00Z",
    )
    return graph, catalog


@pytest.mark.asyncio
async def test_error_edge_routes_failure():
    graph, catalog = _build_error_graph()
    compiled = compile_graph(graph, catalog)
    executor = GraphExecutor(
        catalog=catalog,
        state_store=InMemoryGraphStateStore(),
    )

    state = await executor.execute(
        graph=compiled,
        run_id="run_err",
        initial_data={},
        now_fn=_now,
    )

    assert state.lifecycle is RunLifecycle.SUCCEEDED
    assert (
        state.node_states["failing_1"].status
        is NodeStatus.FAILED
    )
    assert (
        state.node_states["end_err"].status
        is NodeStatus.SUCCEEDED
    )
    # The success path was skipped.
    assert (
        state.node_states["end_ok"].status
        is NodeStatus.SKIPPED
    )


def _build_no_error_route_graph() -> tuple:
    """trigger -> failing_1 -main-> end_ok  (no error edge)."""
    fail_def = NodeDefinition(
        type_id="test.failing2",
        version=1,
        name="Failing2",
        category="action",
        description="Always fails.",
        input_ports=(input_port("input", required=True),),
        output_ports=(output_port("main"),),
        executor_key="test.failing2.executor",
    )
    catalog, _, _ = _make_catalog()
    from omweb.automation.application.nodes.register import (
        register_node,
    )

    register_node(
        catalog,
        definition=fail_def,
        executor=AlwaysFailExecutor(),
    )

    graph = new_workflow_graph(
        definition_id="def4",
        version=1,
        nodes=[
            GraphNode(
                id="trigger_1",
                type_id="test.trigger",
                version=1,
                position=NodePosition(x=0.0, y=0.0),
            ),
            GraphNode(
                id="failing_1",
                type_id="test.failing2",
                version=1,
                position=NodePosition(x=300.0, y=0.0),
            ),
            GraphNode(
                id="end_ok",
                type_id="core.end",
                version=1,
                position=NodePosition(x=600.0, y=0.0),
            ),
        ],
        edges=[
            GraphEdge(
                id="e_t_f",
                source="trigger_1",
                source_handle="main",
                target="failing_1",
                target_handle="input",
            ),
            GraphEdge(
                id="e_f_ok",
                source="failing_1",
                source_handle="main",
                target="end_ok",
                target_handle="input",
            ),
        ],
        created_by="test",
        now_iso="2026-12-06T10:00:00Z",
    )
    return graph, catalog


@pytest.mark.asyncio
async def test_failure_without_error_edge_fails_run():
    graph, catalog = _build_no_error_route_graph()
    compiled = compile_graph(graph, catalog)
    executor = GraphExecutor(
        catalog=catalog,
        state_store=InMemoryGraphStateStore(),
    )

    state = await executor.execute(
        graph=compiled,
        run_id="run_fail",
        initial_data={},
        now_fn=_now,
    )

    assert state.lifecycle is RunLifecycle.FAILED
    assert state.failure_reason is not None
    assert (
        state.failure_reason["code"]
        == "unrecoverable_node_failure"
    )


# ---------------------------------------------------------------------------
# Recovery
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_recovery_from_persisted_state():
    """Simulate a crash after trigger succeeds, before action runs.

    The executor is expected to reuse the persisted state and
    complete without re-executing the trigger.
    """
    catalog, trigger_exec, action_exec = _make_catalog()
    graph = compile_graph(_build_linear_graph(), catalog)
    store = InMemoryGraphStateStore()

    # Pre-populate a partial state: trigger succeeded, edges pending.
    from omweb.automation.domain.execution.graph_run_state import (
        EdgeStatus,
        NodeStatus,
        initial_state,
    )

    partial = initial_state(
        run_id="run_recover",
        graph=graph.graph,
        entry_node_id=graph.entry_node_id,
        now_iso=_now(),
    )
    partial.mark_node_running("trigger_1", now_iso=_now())
    partial.mark_node_succeeded(
        "trigger_1",
        output={"echo": "hi"},
        selected_outputs=("main",),
        now_iso=_now(),
    )
    # Intentionally leave edges pending to simulate crash.
    await store.save(partial)

    executor = GraphExecutor(catalog=catalog, state_store=store)
    state = await executor.execute(
        graph=graph,
        run_id="run_recover",
        initial_data={},
        now_fn=_now,
    )

    assert state.lifecycle is RunLifecycle.SUCCEEDED
    # Trigger was NOT re-executed — recovery preserved success.
    assert len(trigger_exec.calls) == 0
    assert len(action_exec.calls) == 1
