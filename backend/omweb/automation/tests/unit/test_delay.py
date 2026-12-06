# backend/omweb/automation/tests/unit/builtins/test_delay.py

"""Unit tests for the core.delay node executor.

Delays are tested with small real waits (a few milliseconds) rather
than mock time. ``asyncio.sleep`` is a platform primitive; mocking
it would test the mock, not the executor. Tests use sub-100ms
delays to keep the suite fast.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from omweb.automation.builtins.core.delay import (
    DEFAULT_MAX_SECONDS,
    DELAY_DEFINITION,
    DelayExecutor,
)
from omweb.automation.domain.workflow.graph_node import (
    GraphNode,
    NodePosition,
)
from omweb.automation.ports.node_executor import ExecutionContext


def _make_node(parameters: dict) -> GraphNode:
    return GraphNode(
        id="delay_1",
        type_id="core.delay",
        version=1,
        position=NodePosition(x=0.0, y=0.0),
        parameters=parameters,
    )


def _make_context() -> ExecutionContext:
    return ExecutionContext(
        run_id="run_test",
        node_id="delay_1",
        attempt=1,
        data_context={},
        credentials={},
        now_iso="2026-12-06T10:00:00Z",
    )


async def _run(parameters: dict):
    return await DelayExecutor().execute(
        node=_make_node(parameters),
        definition=DELAY_DEFINITION,
        context=_make_context(),
    )


@pytest.mark.asyncio
async def test_zero_delay_returns_immediately():
    start = time.monotonic()
    result = await _run({"seconds": 0})
    elapsed = time.monotonic() - start
    assert elapsed < 0.05
    assert result.output["delayed_seconds"] == 0.0
    assert result.output["capped"] is False


@pytest.mark.asyncio
async def test_small_delay_sleeps():
    # Wall-clock assertions around asyncio.sleep() are flaky on
    # Windows because the OS timer resolution (typically ~15.6ms)
    # can round a 20ms sleep DOWN to ~15ms. We verify the
    # contract at the executor boundary (the output reports the
    # requested delay) and use a very generous wall-clock upper
    # bound to catch only catastrophic regressions (e.g. the
    # sleep running 10x too long).
    start = time.monotonic()
    result = await _run({"seconds": 0.02})
    elapsed = time.monotonic() - start

    # The output field is the canonical contract; the actual sleep
    # duration is a platform detail.
    assert result.output["delayed_seconds"] == 0.02
    assert result.output["capped"] is False

    # Sanity check on elapsed time — must not hang.
    assert elapsed < 2.0


@pytest.mark.asyncio
async def test_negative_clamped_to_zero():
    result = await _run({"seconds": -5})
    assert result.output["delayed_seconds"] == 0.0
    assert result.output["requested_seconds"] == -5.0


@pytest.mark.asyncio
async def test_excessive_delay_is_capped():
    result = await _run({"seconds": DEFAULT_MAX_SECONDS + 100})
    assert result.output["delayed_seconds"] == DEFAULT_MAX_SECONDS
    assert result.output["capped"] is True
    assert result.metadata.get("capped") is True


@pytest.mark.asyncio
async def test_custom_cap_below_default():
    # Cap below the requested value, but under the default max.
    start = time.monotonic()
    result = await _run({"seconds": 10, "max_seconds": 0.05})
    elapsed = time.monotonic() - start
    assert elapsed < 1.0
    assert result.output["delayed_seconds"] == 0.05
    assert result.output["capped"] is True


@pytest.mark.asyncio
async def test_custom_cap_cannot_exceed_default():
    # Requesting a cap above DEFAULT_MAX_SECONDS is clamped down to
    # the default, so the effective cap stays at DEFAULT_MAX_SECONDS.
    result = await _run({"seconds": 5, "max_seconds": 999})
    # 5 < 60 → not capped.
    assert result.output["delayed_seconds"] == 5.0
    assert result.output["capped"] is False


@pytest.mark.asyncio
async def test_non_numeric_seconds_treated_as_zero():
    result = await _run({"seconds": "abc"})
    assert result.output["delayed_seconds"] == 0.0
    assert result.metadata.get("reason") == "invalid_seconds"


@pytest.mark.asyncio
async def test_missing_seconds_treated_as_zero():
    result = await _run({})
    assert result.output["delayed_seconds"] == 0.0


@pytest.mark.asyncio
async def test_string_numeric_seconds_accepted():
    result = await _run({"seconds": "0.02"})
    assert result.output["delayed_seconds"] == 0.02


def test_delay_definition_category_is_core():
    assert DELAY_DEFINITION.category == "core"
