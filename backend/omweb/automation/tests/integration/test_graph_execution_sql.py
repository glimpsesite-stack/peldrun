# backend/omweb/automation/tests/integration/test_graph_execution_sql.py

"""SQL round-trip and execution tests for the graph runtime.

Verifies:
  * ``SqlGraphStateStore.save`` + ``load`` round-trip preserves a
    ``GraphRunState`` exactly.
  * ``SqlGraphStateStore.save`` is idempotent (repeat saves upsert).
  * The ``GraphExecutor`` works with the SQL store end-to-end.
  * Recovery from a persisted state resumes without re-executing
    completed nodes.

Uses an in-memory SQLite database created fresh per test. Only the
tables the store and the runtime require are created — this is
intentionally a narrow integration test, not a full-app boot.
"""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from omweb.automation.adapters.persistence.models.run_graph_state import (
    RunGraphStateModel,
)
from omweb.automation.adapters.persistence.repositories.run_graph_state_repo import (
    SqlGraphStateStore,
)
from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.register import register_node
from omweb.automation.application.workflows.graph_compile import (
    compile_graph,
)
from omweb.automation.application.workflows.graph_executor import (
    GraphExecutor,
)
from omweb.automation.builtins.core.end import (
    END_DEFINITION,
    EndExecutor,
)
from omweb.automation.domain.execution.graph_run_state import (
    GraphRunState,
    NodeStatus,
    RunLifecycle,
)
from omweb.automation.domain.nodes.definition import NodeDefinition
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
    NodeResult,
)
from omweb.automation.shared.db.base import Base


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
async def session_factory():
    """Fresh in-memory SQLite + all models created per test."""
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        future=True,
    )
    # Only create the tables the tests touch. Importing Base from
    # shared ensures all models that inherited from it are visible.
    # We explicitly create just what we need.
    async with engine.begin() as conn:
        await conn.run_sync(
            Base.metadata.create_all,
            tables=[RunGraphStateModel.__table__],
        )
    factory = async_sessionmaker(
        engine, expire_on_commit=False, class_=AsyncSession
    )
    try:
        yield factory
    finally:
        await engine.dispose()


@pytest.fixture
def session(session_factory):
    """Provide a session via async context manager per test."""

    class _SessCtx:
        async def __aenter__(self):
            self._sess = session_factory()
            return await self._sess.__aenter__()

        async def __aexit__(self, *args):
            return await self._sess.__aexit__(*args)

    return _SessCtx


# ---------------------------------------------------------------------------
# Test node types (inlined for isolation)
# ---------------------------------------------------------------------------


class _EchoExecutor:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        self.calls.append(node.id)
        return NodeResult(
            output={"echoed": node.id},
            selected_outputs=("main",),
        )


def _echo_def(name: str) -> NodeDefinition:
    return NodeDefinition(
        type_id=f"test.{name}",
        version=1,
        name=f"Test {name}",
        category="action",
        description="Test action.",
        input_ports=(input_port("input", required=True),),
        output_ports=(output_port("main"),),
        executor_key=f"test.{name}.executor",
    )


def _trigger_def() -> NodeDefinition:
    return NodeDefinition(
        type_id="test.trigger",
        version=1,
        name="Trigger",
        category="trigger",
        description="Entry point.",
        input_ports=(),
        output_ports=(output_port("main"),),
        executor_key="test.trigger.executor",
        supports_retry=False,
        supports_timeout=False,
    )


def _make_catalog() -> tuple[NodeCatalog, _EchoExecutor]:
    catalog = NodeCatalog()
    trig = _EchoExecutor()
    action = _EchoExecutor()
    register_node(
        catalog,
        definition=_trigger_def(),
        executor=trig,
    )
    register_node(
        catalog,
        definition=_echo_def("action"),
        executor=action,
    )
    register_node(
        catalog,
        definition=END_DEFINITION,
        executor=EndExecutor(),
    )
    return catalog, action


def _simple_graph():
    return new_workflow_graph(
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
                id="e1",
                source="trigger_1",
                source_handle="main",
                target="action_1",
                target_handle="input",
            ),
            GraphEdge(
                id="e2",
                source="action_1",
                source_handle="main",
                target="end_1",
                target_handle="input",
            ),
        ],
        created_by="test",
        now_iso="2026-12-06T10:00:00Z",
    )


def _now() -> str:
    return "2026-12-06T10:00:00Z"


# ---------------------------------------------------------------------------
# Store round-trip
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_store_roundtrip_preserves_state(session_factory):
    graph = _simple_graph()
    from omweb.automation.domain.execution.graph_run_state import (
        initial_state,
    )

    state = initial_state(
        run_id="run_rt",
        graph=graph,
        entry_node_id="trigger_1",
        now_iso=_now(),
    )
    state.mark_node_running("trigger_1", now_iso=_now())
    state.mark_node_succeeded(
        "trigger_1",
        output={"x": 1},
        selected_outputs=("main",),
        now_iso=_now(),
    )

    async with session_factory() as sess:
        store = SqlGraphStateStore(sess)
        await store.save(state)
        await sess.commit()

    async with session_factory() as sess:
        store = SqlGraphStateStore(sess)
        loaded = await store.load("run_rt")
        assert loaded is not None
        assert loaded.run_id == "run_rt"
        assert loaded.graph_id == graph.id
        assert loaded.lifecycle is RunLifecycle.RUNNING
        assert (
            loaded.node_states["trigger_1"].status
            is NodeStatus.SUCCEEDED
        )
        assert loaded.node_states["trigger_1"].output == {"x": 1}
        assert loaded.node_states["trigger_1"].selected_outputs == (
            "main",
        )


@pytest.mark.asyncio
async def test_store_save_is_idempotent_upsert(session_factory):
    graph = _simple_graph()
    from omweb.automation.domain.execution.graph_run_state import (
        initial_state,
    )

    state = initial_state(
        run_id="run_upsert",
        graph=graph,
        entry_node_id="trigger_1",
        now_iso=_now(),
    )

    async with session_factory() as sess:
        store = SqlGraphStateStore(sess)
        await store.save(state)
        await sess.commit()

    state.mark_node_running("trigger_1", now_iso=_now())

    async with session_factory() as sess:
        store = SqlGraphStateStore(sess)
        await store.save(state)
        await sess.commit()

    async with session_factory() as sess:
        store = SqlGraphStateStore(sess)
        loaded = await store.load("run_upsert")
        assert loaded is not None
        assert (
            loaded.node_states["trigger_1"].status
            is NodeStatus.RUNNING
        )


@pytest.mark.asyncio
async def test_store_load_missing_returns_none(session_factory):
    async with session_factory() as sess:
        store = SqlGraphStateStore(sess)
        loaded = await store.load("run_nonexistent")
        assert loaded is None


# ---------------------------------------------------------------------------
# End-to-end with SQL store
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_executor_with_sql_store_completes(session_factory):
    catalog, action_exec = _make_catalog()
    graph = compile_graph(_simple_graph(), catalog)

    async with session_factory() as sess:
        store = SqlGraphStateStore(sess)
        executor = GraphExecutor(
            catalog=catalog, state_store=store
        )
        state = await executor.execute(
            graph=graph,
            run_id="run_e2e",
            initial_data={"hello": "world"},
            now_fn=_now,
        )
        await sess.commit()

    assert state.lifecycle is RunLifecycle.SUCCEEDED
    assert len(action_exec.calls) == 1

    # Reload from a new session — persists.
    async with session_factory() as sess:
        store = SqlGraphStateStore(sess)
        loaded = await store.load("run_e2e")
        assert loaded is not None
        assert loaded.lifecycle is RunLifecycle.SUCCEEDED


@pytest.mark.asyncio
async def test_recovery_does_not_rerun_completed_nodes(session_factory):
    """Simulate a crash: action already succeeded, end never ran."""
    catalog, action_exec = _make_catalog()
    graph = compile_graph(_simple_graph(), catalog)
    from omweb.automation.domain.execution.graph_run_state import (
        initial_state,
    )

    # Pre-populate a partial state directly via the store.
    partial = initial_state(
        run_id="run_recover",
        graph=graph.graph,
        entry_node_id=graph.entry_node_id,
        now_iso=_now(),
    )
    partial.mark_node_running("trigger_1", now_iso=_now())
    partial.mark_node_succeeded(
        "trigger_1",
        output={"node": "trigger_1"},
        selected_outputs=("main",),
        now_iso=_now(),
    )
    # Resolve the outgoing edge to make action_1 ready.
    partial.mark_edge_activated("e1", now_iso=_now())
    partial.mark_node_ready("action_1", now_iso=_now())
    partial.mark_node_running("action_1", now_iso=_now())
    partial.mark_node_succeeded(
        "action_1",
        output={"node": "action_1"},
        selected_outputs=("main",),
        now_iso=_now(),
    )
    # Note: edge e2 left pending to simulate crash before activation.

    async with session_factory() as sess:
        store = SqlGraphStateStore(sess)
        await store.save(partial)
        await sess.commit()

    async with session_factory() as sess:
        store = SqlGraphStateStore(sess)
        executor = GraphExecutor(
            catalog=catalog, state_store=store
        )
        final = await executor.execute(
            graph=graph,
            run_id="run_recover",
            initial_data={},
            now_fn=_now,
        )
        await sess.commit()

    assert final.lifecycle is RunLifecycle.SUCCEEDED
    # Trigger + action were NOT re-executed.
    assert "trigger_1" not in action_exec.calls
    assert "action_1" not in action_exec.calls
    # End was executed for the first time.
    assert (
        final.node_states["end_1"].status
        is NodeStatus.SUCCEEDED
    )
