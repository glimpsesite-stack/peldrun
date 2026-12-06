# backend/omweb/automation/tests/unit/builtins/test_trigger.py

"""Unit tests for the core.trigger.start node executor."""

from __future__ import annotations

import pytest

from omweb.automation.builtins.core.trigger import (
    TRIGGER_DEFINITION,
    TriggerExecutor,
)
from omweb.automation.domain.workflow.graph_node import (
    GraphNode,
    NodePosition,
)
from omweb.automation.ports.node_executor import ExecutionContext


def _make_node() -> GraphNode:
    return GraphNode(
        id="trigger_1",
        type_id="core.trigger.start",
        version=1,
        position=NodePosition(x=0.0, y=0.0),
        parameters={},
    )


def _make_context(data: dict | None = None) -> ExecutionContext:
    return ExecutionContext(
        run_id="run_test",
        node_id="trigger_1",
        attempt=1,
        data_context=data or {},
        credentials={},
        now_iso="2026-12-06T10:00:00Z",
    )


@pytest.mark.asyncio
async def test_trigger_echoes_initial_payload():
    ctx = _make_context(
        {"trigger": {"user": "alice", "action": "signup"}}
    )
    result = await TriggerExecutor().execute(
        node=_make_node(),
        definition=TRIGGER_DEFINITION,
        context=ctx,
    )
    assert result.output == {"user": "alice", "action": "signup"}
    assert result.selected_outputs == ("main",)


@pytest.mark.asyncio
async def test_trigger_empty_payload():
    ctx = _make_context({"trigger": {}})
    result = await TriggerExecutor().execute(
        node=_make_node(),
        definition=TRIGGER_DEFINITION,
        context=ctx,
    )
    assert result.output == {}
    assert result.selected_outputs == ("main",)


@pytest.mark.asyncio
async def test_trigger_missing_trigger_key_yields_empty():
    """Defensive: data_context without 'trigger' key."""
    ctx = _make_context({})
    result = await TriggerExecutor().execute(
        node=_make_node(),
        definition=TRIGGER_DEFINITION,
        context=ctx,
    )
    assert result.output == {}
    assert result.selected_outputs == ("main",)


@pytest.mark.asyncio
async def test_trigger_does_not_share_dict_reference():
    """The output is a copy — downstream mutation must not leak."""
    original = {"x": 1}
    ctx = _make_context({"trigger": original})
    result = await TriggerExecutor().execute(
        node=_make_node(),
        definition=TRIGGER_DEFINITION,
        context=ctx,
    )
    result.output["injected"] = "value"
    assert "injected" not in original


def test_trigger_definition_category_is_trigger():
    """Compiler relies on category == 'trigger' to find the entry."""
    assert TRIGGER_DEFINITION.category == "trigger"


def test_trigger_definition_has_no_input_ports():
    assert TRIGGER_DEFINITION.input_ports == ()
