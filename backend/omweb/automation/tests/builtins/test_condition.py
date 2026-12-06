# backend/omweb/automation/tests/unit/builtins/test_condition.py

"""Unit tests for the core.condition node executor.

Covers:
  * Every supported operator (happy path).
  * Numeric coercion edge cases.
  * Missing field / unresolved placeholder (routes to "false").
  * Invalid parameters (routes to "false" with diagnostic).
  * Handle selection is always exactly one of {"true", "false"}.
  * Output schema shape matches NodeResult expectations.

The executor is pure, so these tests need no DB, no clock, no I/O.
"""

from __future__ import annotations

import pytest

from omweb.automation.builtins.core.condition import (
    CONDITION_DEFINITION,
    ConditionExecutor,
)
from omweb.automation.domain.workflow.graph_node import (
    GraphNode,
    NodePosition,
)
from omweb.automation.ports.node_executor import ExecutionContext


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_node(parameters: dict) -> GraphNode:
    return GraphNode(
        id="cond_1",
        type_id="core.condition",
        version=1,
        position=NodePosition(x=0.0, y=0.0),
        parameters=parameters,
    )


def _make_context(data: dict | None = None) -> ExecutionContext:
    return ExecutionContext(
        run_id="run_test",
        node_id="cond_1",
        attempt=1,
        data_context=data or {},
        credentials={},
        now_iso="2026-12-06T10:00:00Z",
    )


async def _run(node: GraphNode, data: dict | None = None):
    return await ConditionExecutor().execute(
        node=node,
        definition=CONDITION_DEFINITION,
        context=_make_context(data),
    )


# ---------------------------------------------------------------------------
# Equals / not_equals
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_equals_true():
    node = _make_node(
        {
            "field": "{{trigger.status}}",
            "operator": "equals",
            "value": "approved",
        }
    )
    result = await _run(node, {"trigger": {"status": "approved"}})
    assert result.selected_outputs == ("true",)
    assert result.output["matched"] is True
    assert result.output["actual"] == "approved"


@pytest.mark.asyncio
async def test_equals_false():
    node = _make_node(
        {
            "field": "{{trigger.status}}",
            "operator": "equals",
            "value": "approved",
        }
    )
    result = await _run(node, {"trigger": {"status": "rejected"}})
    assert result.selected_outputs == ("false",)
    assert result.output["matched"] is False


@pytest.mark.asyncio
async def test_not_equals_true():
    node = _make_node(
        {
            "field": "{{trigger.status}}",
            "operator": "not_equals",
            "value": "approved",
        }
    )
    result = await _run(node, {"trigger": {"status": "rejected"}})
    assert result.selected_outputs == ("true",)


# ---------------------------------------------------------------------------
# Numeric comparisons
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_greater_than_numeric():
    node = _make_node(
        {
            "field": "{{trigger.amount}}",
            "operator": "greater_than",
            "value": 100,
        }
    )
    result = await _run(node, {"trigger": {"amount": 250}})
    assert result.selected_outputs == ("true",)


@pytest.mark.asyncio
async def test_greater_than_string_numeric():
    """A numeric string should coerce for comparison."""
    node = _make_node(
        {
            "field": "{{trigger.amount}}",
            "operator": "greater_than",
            "value": 100,
        }
    )
    result = await _run(node, {"trigger": {"amount": "250"}})
    assert result.selected_outputs == ("true",)


@pytest.mark.asyncio
async def test_greater_than_non_numeric_coerces_to_neg_inf():
    """A non-numeric string compares as -inf → False."""
    node = _make_node(
        {
            "field": "{{trigger.amount}}",
            "operator": "greater_than",
            "value": 100,
        }
    )
    result = await _run(node, {"trigger": {"amount": "not a number"}})
    assert result.selected_outputs == ("false",)


# ---------------------------------------------------------------------------
# String operators
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_contains_string():
    node = _make_node(
        {
            "field": "{{trigger.message}}",
            "operator": "contains",
            "value": "urgent",
        }
    )
    result = await _run(
        node, {"trigger": {"message": "This is urgent!"}}
    )
    assert result.selected_outputs == ("true",)


@pytest.mark.asyncio
async def test_contains_list():
    node = _make_node(
        {
            "field": "{{trigger.tags}}",
            "operator": "contains",
            "value": "vip",
        }
    )
    result = await _run(
        node, {"trigger": {"tags": ["vip", "paid"]}}
    )
    assert result.selected_outputs == ("true",)


@pytest.mark.asyncio
async def test_starts_with():
    node = _make_node(
        {
            "field": "{{trigger.email}}",
            "operator": "starts_with",
            "value": "admin@",
        }
    )
    result = await _run(
        node, {"trigger": {"email": "admin@example.com"}}
    )
    assert result.selected_outputs == ("true",)


# ---------------------------------------------------------------------------
# Unary operators
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_is_empty_on_none():
    node = _make_node(
        {"field": "{{trigger.x}}", "operator": "is_empty"}
    )
    result = await _run(node, {"trigger": {"x": None}})
    assert result.selected_outputs == ("true",)


@pytest.mark.asyncio
async def test_is_empty_on_empty_string():
    node = _make_node(
        {"field": "{{trigger.x}}", "operator": "is_empty"}
    )
    result = await _run(node, {"trigger": {"x": ""}})
    assert result.selected_outputs == ("true",)


@pytest.mark.asyncio
async def test_is_true_exact():
    node = _make_node(
        {"field": "{{trigger.ok}}", "operator": "is_true"}
    )
    result = await _run(node, {"trigger": {"ok": True}})
    assert result.selected_outputs == ("true",)


@pytest.mark.asyncio
async def test_is_true_rejects_truthy_strings():
    """Only Python's literal True counts as is_true."""
    node = _make_node(
        {"field": "{{trigger.ok}}", "operator": "is_true"}
    )
    result = await _run(node, {"trigger": {"ok": "true"}})
    assert result.selected_outputs == ("false",)


# ---------------------------------------------------------------------------
# Unresolved placeholders
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unresolved_field_routes_to_false_with_metadata():
    node = _make_node(
        {
            "field": "{{trigger.missing}}",
            "operator": "equals",
            "value": "x",
        }
    )
    result = await _run(node, {"trigger": {}})
    assert result.selected_outputs == ("false",)
    assert result.output["matched"] is False
    assert result.metadata.get("reason") == "field_not_resolved"


# ---------------------------------------------------------------------------
# Invalid parameters
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_missing_field_routes_to_false():
    node = _make_node({"operator": "equals", "value": 1})
    result = await _run(node, {})
    assert result.selected_outputs == ("false",)
    assert result.output["error"] == "missing_field"


@pytest.mark.asyncio
async def test_invalid_operator_routes_to_false():
    node = _make_node(
        {
            "field": "{{trigger.x}}",
            "operator": "not_a_real_operator",
        }
    )
    result = await _run(node, {"trigger": {"x": 1}})
    assert result.selected_outputs == ("false",)
    assert result.output["error"] == "invalid_operator"


# ---------------------------------------------------------------------------
# Handle invariant
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_always_exactly_one_output_handle():
    cases = [
        ({"trigger": {"x": 1}}, {"field": "{{trigger.x}}", "operator": "equals", "value": 1}),
        ({"trigger": {"x": 2}}, {"field": "{{trigger.x}}", "operator": "equals", "value": 1}),
        ({}, {"field": "{{trigger.x}}", "operator": "equals", "value": 1}),
        ({}, {}),
    ]
    for data, params in cases:
        result = await _run(_make_node(params), data)
        assert len(result.selected_outputs) == 1
        assert result.selected_outputs[0] in {"true", "false"}
