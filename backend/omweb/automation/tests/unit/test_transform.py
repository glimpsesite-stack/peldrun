# backend/omweb/automation/tests/unit/builtins/test_transform.py

"""Unit tests for the core.transform node executor."""

from __future__ import annotations

import pytest

from omweb.automation.builtins.core.transform import (
    TRANSFORM_DEFINITION,
    TransformExecutor,
)
from omweb.automation.domain.workflow.graph_node import (
    GraphNode,
    NodePosition,
)
from omweb.automation.ports.node_executor import ExecutionContext


def _make_node(parameters: dict) -> GraphNode:
    return GraphNode(
        id="transform_1",
        type_id="core.transform",
        version=1,
        position=NodePosition(x=0.0, y=0.0),
        parameters=parameters,
    )


def _make_context(data: dict | None = None) -> ExecutionContext:
    return ExecutionContext(
        run_id="run_test",
        node_id="transform_1",
        attempt=1,
        data_context=data or {},
        credentials={},
        now_iso="2026-12-06T10:00:00Z",
    )


async def _run(parameters: dict, data: dict | None = None):
    return await TransformExecutor().execute(
        node=_make_node(parameters),
        definition=TRANSFORM_DEFINITION,
        context=_make_context(data),
    )


@pytest.mark.asyncio
async def test_simple_mapping_with_trigger_ref():
    result = await _run(
        {
            "mapping": {
                "greeting": "Hello {{trigger.name}}",
                "name": "{{trigger.name}}",
            }
        },
        {"trigger": {"name": "Alice"}},
    )
    assert result.output == {
        "greeting": "Hello Alice",
        "name": "Alice",
    }
    assert result.selected_outputs == ("main",)


@pytest.mark.asyncio
async def test_nested_mapping_substitutes_recursively():
    result = await _run(
        {
            "mapping": {
                "outer": {
                    "inner": "{{trigger.x}}",
                    "static": "fixed",
                },
            }
        },
        {"trigger": {"x": 42}},
    )
    assert result.output == {
        "outer": {"inner": "42", "static": "fixed"},
    }


@pytest.mark.asyncio
async def test_missing_reference_preserves_placeholder():
    result = await _run(
        {"mapping": {"x": "{{trigger.missing}}"}},
        {"trigger": {}},
    )
    # Placeholder preserved verbatim for debuggability.
    assert result.output == {"x": "{{trigger.missing}}"}


@pytest.mark.asyncio
async def test_nested_list_substitution():
    result = await _run(
        {"mapping": {"items": ["{{trigger.a}}", "{{trigger.b}}"]}},
        {"trigger": {"a": "one", "b": "two"}},
    )
    assert result.output == {"items": ["one", "two"]}


@pytest.mark.asyncio
async def test_missing_mapping_yields_empty_output():
    result = await _run({})
    assert result.output == {}
    assert result.metadata.get("reason") == "no_mapping"


@pytest.mark.asyncio
async def test_non_dict_mapping_yields_empty_output():
    result = await _run({"mapping": "not a dict"})
    assert result.output == {}
    assert result.metadata.get("reason") == "invalid_mapping"


@pytest.mark.asyncio
async def test_empty_mapping_yields_empty_output():
    result = await _run({"mapping": {}})
    assert result.output == {}


def test_transform_definition_category_is_core():
    assert TRANSFORM_DEFINITION.category == "core"
