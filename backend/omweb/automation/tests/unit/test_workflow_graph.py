# backend/omweb/automation/tests/unit/test_workflow_graph.py

"""Unit tests for WorkflowGraph / GraphNode / GraphEdge.

Covers the structural invariants declared in ``__post_init__`` and
the helper methods (``node_by_id``, ``outgoing_edges``, etc.). These
tests do NOT touch the Node Catalog or the validation layer — they
verify only the entities themselves.
"""

from __future__ import annotations

import pytest

from omweb.automation.domain.workflow.graph_definition import (
    CURRENT_SCHEMA_VERSION,
    WorkflowGraph,
    new_workflow_graph,
)
from omweb.automation.domain.workflow.graph_edge import GraphEdge
from omweb.automation.domain.workflow.graph_node import (
    GraphNode,
    NodePosition,
)
from omweb.automation.shared.errors import ValidationError


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


def _node(
    id: str,
    *,
    type_id: str = "core.end",
    version: int = 1,
    x: float = 0.0,
    y: float = 0.0,
    parameters: dict | None = None,
    credential_refs: dict | None = None,
) -> GraphNode:
    return GraphNode(
        id=id,
        type_id=type_id,
        version=version,
        position=NodePosition(x=x, y=y),
        parameters=parameters or {},
        credential_refs=credential_refs or {},
    )


def _edge(
    id: str,
    source: str,
    target: str,
    *,
    source_handle: str = "main",
    target_handle: str = "input",
) -> GraphEdge:
    return GraphEdge(
        id=id,
        source=source,
        source_handle=source_handle,
        target=target,
        target_handle=target_handle,
    )


# ---------------------------------------------------------------------------
# GraphNode validation
# ---------------------------------------------------------------------------


def test_node_rejects_empty_id():
    with pytest.raises(ValidationError):
        GraphNode(
            id="",
            type_id="core.end",
            version=1,
            position=NodePosition(x=0.0, y=0.0),
        )


def test_node_rejects_invalid_id_characters():
    with pytest.raises(ValidationError):
        _node("node with spaces")


def test_node_accepts_dash_in_id():
    _node("trigger-1")  # Should not raise.


def test_node_rejects_unnamespaced_type_id():
    with pytest.raises(ValidationError):
        _node("n1", type_id="condition")  # No dot.


def test_node_rejects_zero_version():
    with pytest.raises(ValidationError):
        _node("n1", version=0)


def test_node_rejects_blank_credential_ref_value():
    with pytest.raises(ValidationError):
        _node("n1", credential_refs={"telegram": ""})


def test_node_with_disabled_flag_copies_correctly():
    node = _node("n1")
    disabled = node.with_disabled(True)
    assert disabled.disabled is True
    assert node.disabled is False


# ---------------------------------------------------------------------------
# GraphEdge validation
# ---------------------------------------------------------------------------


def test_edge_rejects_empty_id():
    with pytest.raises(ValidationError):
        GraphEdge(
            id="",
            source="a",
            source_handle="main",
            target="b",
            target_handle="input",
        )


def test_edge_rejects_empty_handle():
    with pytest.raises(ValidationError):
        GraphEdge(
            id="e1",
            source="a",
            source_handle="",
            target="b",
            target_handle="input",
        )


def test_edge_rejects_self_edge():
    with pytest.raises(ValidationError):
        _edge("e1", source="a", target="a")


# ---------------------------------------------------------------------------
# WorkflowGraph structure
# ---------------------------------------------------------------------------


def test_graph_rejects_duplicate_node_ids():
    with pytest.raises(ValidationError):
        WorkflowGraph(
            id="g1",
            definition_id="def1",
            version=1,
            schema_version=CURRENT_SCHEMA_VERSION,
            nodes=(_node("n1"), _node("n1")),
            edges=(),
            created_by="test",
            created_at="2026-12-06T10:00:00Z",
        )


def test_graph_rejects_duplicate_edge_ids():
    with pytest.raises(ValidationError):
        WorkflowGraph(
            id="g1",
            definition_id="def1",
            version=1,
            schema_version=CURRENT_SCHEMA_VERSION,
            nodes=(_node("a"), _node("b")),
            edges=(
                _edge("e1", "a", "b"),
                _edge("e1", "a", "b"),
            ),
            created_by="test",
            created_at="2026-12-06T10:00:00Z",
        )


def test_graph_rejects_edge_with_unknown_source():
    with pytest.raises(ValidationError):
        WorkflowGraph(
            id="g1",
            definition_id="def1",
            version=1,
            schema_version=CURRENT_SCHEMA_VERSION,
            nodes=(_node("a"),),
            edges=(_edge("e1", "missing", "a"),),
            created_by="test",
            created_at="2026-12-06T10:00:00Z",
        )


def test_graph_rejects_edge_with_unknown_target():
    with pytest.raises(ValidationError):
        WorkflowGraph(
            id="g1",
            definition_id="def1",
            version=1,
            schema_version=CURRENT_SCHEMA_VERSION,
            nodes=(_node("a"),),
            edges=(_edge("e1", "a", "missing"),),
            created_by="test",
            created_at="2026-12-06T10:00:00Z",
        )


def test_graph_rejects_zero_schema_version():
    with pytest.raises(ValidationError):
        WorkflowGraph(
            id="g1",
            definition_id="def1",
            version=1,
            schema_version=0,
            nodes=(_node("a"),),
            edges=(),
            created_by="test",
            created_at="2026-12-06T10:00:00Z",
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _sample_graph() -> WorkflowGraph:
    return new_workflow_graph(
        definition_id="def1",
        version=1,
        nodes=[
            _node("trigger", type_id="core.trigger.start"),
            _node("cond", type_id="core.condition"),
            _node("end_t", type_id="core.end"),
            _node("end_f", type_id="core.end"),
        ],
        edges=[
            _edge("e1", "trigger", "cond", source_handle="main"),
            _edge("e2", "cond", "end_t", source_handle="true"),
            _edge("e3", "cond", "end_f", source_handle="false"),
        ],
        created_by="test",
        now_iso="2026-12-06T10:00:00Z",
    )


def test_node_by_id_found():
    graph = _sample_graph()
    assert graph.node_by_id("cond") is not None
    assert graph.node_by_id("cond").id == "cond"


def test_node_by_id_missing_returns_none():
    graph = _sample_graph()
    assert graph.node_by_id("missing") is None


def test_edge_by_id_found():
    graph = _sample_graph()
    assert graph.edge_by_id("e2") is not None


def test_outgoing_edges():
    graph = _sample_graph()
    outgoing = graph.outgoing_edges("cond")
    assert {e.id for e in outgoing} == {"e2", "e3"}


def test_incoming_edges():
    graph = _sample_graph()
    incoming = graph.incoming_edges("cond")
    assert {e.id for e in incoming} == {"e1"}


def test_node_ids():
    graph = _sample_graph()
    assert graph.node_ids == frozenset(
        {"trigger", "cond", "end_t", "end_f"}
    )


def test_is_native_v2():
    graph = _sample_graph()
    assert graph.is_native_v2 is True


def test_with_ui_replaces_ui_bag():
    graph = _sample_graph()
    new_ui = {"viewport": {"x": 10, "y": 20, "zoom": 1.5}}
    updated = graph.with_ui(new_ui)
    assert updated.ui == new_ui
    # Original untouched.
    assert graph.ui == {}
    # Identity preserved.
    assert updated.id == graph.id


# ---------------------------------------------------------------------------
# Integration with core.condition definition shape
# ---------------------------------------------------------------------------


def test_sample_graph_uses_condition_handles():
    """Sanity check: the sample graph uses 'true'/'false' handles that
    the core.condition definition declares."""
    from omweb.automation.builtins.core.condition import (
        CONDITION_DEFINITION,
    )

    output_handles = {
        p.id for p in CONDITION_DEFINITION.output_ports
    }
    assert output_handles == {"true", "false"}
