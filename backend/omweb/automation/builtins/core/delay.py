# backend/omweb/automation/builtins/core/delay.py

"""Core Delay node — pause the branch for a bounded duration.

The delay node is useful for rate-limiting, spacing out messages in
a loop, or pausing before a retry. It uses ``asyncio.sleep()`` for
the pause.

**Phase limit — not yet durable.** Blueprint §12.5 requires durable
waits (checkpoint the wake time, release the worker, re-enqueue on
wake). The current implementation blocks the worker's event-loop
task for the delay duration. This is acceptable for short delays
(seconds to a few minutes) but consumes worker capacity.

A future phase will add a durable delay:
  1. Persist ``wake_at`` in the run graph state.
  2. Return a special ``NodeResult`` with
     ``selected_outputs=()``, signalling "no forward progress".
  3. The scheduler re-enqueues the run at ``wake_at``.
  4. On wake, the executor resumes from the checkpoint.

Until then, ``MAX_SECONDS`` caps the delay at 60s. Longer delays are
clamped to the cap and metadata records the clamp so an operator
can see the truncation in the execution log.

Design notes
------------
* Non-numeric ``seconds`` (e.g. ``"abc"``) is treated as 0 with a
  diagnostic — never as an error. Delay is a convenience node, not
  a correctness-critical one.
* Negative values are clamped to 0.
* ``max_seconds`` parameter (optional) lets a workflow author lower
  the cap below the default 60s, but never raise it above.
"""

from __future__ import annotations

import asyncio

from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.nodes.ports import (
    DataType,
    input_port,
    output_port,
)
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.ports.node_executor import (
    ExecutionContext,
    NodeResult,
)


#: Hard cap on delay duration. See module docstring for rationale.
DEFAULT_MAX_SECONDS = 60.0


# ---------------------------------------------------------------------------
# Definition
# ---------------------------------------------------------------------------


DELAY_DEFINITION = NodeDefinition(
    type_id="core.delay",
    version=1,
    name="Delay",
    category="core",
    description=(
        "Pause the branch for a bounded duration. Currently capped "
        "at 60 seconds; durable long delays are a future phase."
    ),
    input_ports=(
        input_port(
            "input",
            data_type=DataType.JSON,
            required=True,
            description="Data from the upstream node.",
        ),
    ),
    output_ports=(
        output_port(
            "main",
            data_type=DataType.JSON,
            description="Pass-through of the input after the pause.",
        ),
    ),
    input_schema={
        "type": "object",
        "properties": {
            "seconds": {
                "type": "number",
                "description": (
                    "Duration to pause, in seconds. Must be >= 0. "
                    "Values above 60 are clamped to 60 in this "
                    "phase (durable delays are a future feature)."
                ),
                "minimum": 0,
            },
            "max_seconds": {
                "type": "number",
                "description": (
                    "Optional lower cap. Cannot exceed 60. "
                    "Useful for keeping test runs short."
                ),
                "minimum": 0,
                "maximum": DEFAULT_MAX_SECONDS,
            },
        },
        "required": ["seconds"],
    },
    output_schema={
        "type": "object",
        "properties": {
            "delayed_seconds": {"type": "number"},
            "requested_seconds": {"type": "number"},
            "capped": {"type": "boolean"},
        },
    },
    ui_schema={
        "fields": [
            {
                "name": "seconds",
                "type": "number",
                "label": "Delay (seconds)",
                "required": True,
                "placeholder": "1",
            },
            {
                "name": "max_seconds",
                "type": "number",
                "label": "Max cap (optional)",
                "required": False,
                "placeholder": "60",
            },
        ],
    },
    executor_key="core.delay.executor",
    capabilities=(),
    supports_retry=False,
    supports_timeout=False,
    requires_credentials=False,
)


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------


class DelayExecutor:
    """Pause for the configured duration (bounded by the cap)."""

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        parameters = node.parameters or {}

        requested = _coerce_seconds(parameters.get("seconds"))
        if requested is None:
            return NodeResult(
                output={
                    "delayed_seconds": 0.0,
                    "requested_seconds": 0.0,
                    "capped": False,
                },
                selected_outputs=("main",),
                metadata={"reason": "invalid_seconds"},
            )

        cap = _resolve_cap(parameters.get("max_seconds"))
        effective = max(0.0, min(requested, cap))
        capped = effective < requested

        if effective > 0:
            await asyncio.sleep(effective)

        return NodeResult(
            output={
                "delayed_seconds": effective,
                "requested_seconds": requested,
                "capped": capped,
            },
            selected_outputs=("main",),
            metadata={"capped": capped} if capped else {},
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _coerce_seconds(value: object) -> float | None:
    """Convert a raw parameter to seconds, or None on invalid input."""
    if value is None:
        return 0.0
    if isinstance(value, bool):
        # Booleans are ints in Python; treat as invalid for a delay.
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _resolve_cap(raw_max: object) -> float:
    """Determine the effective cap, defaulting to ``DEFAULT_MAX_SECONDS``."""
    parsed = _coerce_seconds(raw_max)
    if parsed is None or parsed <= 0:
        return DEFAULT_MAX_SECONDS
    return min(parsed, DEFAULT_MAX_SECONDS)


__all__ = ["DEFAULT_MAX_SECONDS", "DELAY_DEFINITION", "DelayExecutor"]
