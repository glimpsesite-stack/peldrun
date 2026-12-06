# backend/omweb/automation/builtins/core/condition.py

"""Core Condition node — evaluates a runtime condition and branches.

This node fixes blueprint audit item SD-001: the V1 dispatcher always
selected the FIRST declared branch and never read the condition
expression. The executor here evaluates an actual condition over a
resolved field value, and returns exactly one of the two output
handles (``"true"`` or ``"false"``).

Design rules (Blueprint §11.3, §11.5, §7.2):
  * Two outputs: ``"true"`` and ``"false"``. Exactly one is active
    per execution.
  * Condition is declared in ``parameters``:
      - ``field`` — a template string like ``"{{trigger.status}}"``.
      - ``operator`` — one of the operators below.
      - ``value`` — the comparison value (ignored for unary operators).
  * The field is resolved against ``context.data_context`` using the
    existing ``template.substitute`` helper. If the field cannot be
    resolved (placeholder survives substitution), the condition
    evaluates to False and the result carries a diagnostic metadata
    entry. It does NOT raise — a missing field should not crash a
    workflow; it should branch to False so error routing handles it.

Supported operators:
    equals / not_equals
    greater_than / greater_than_or_equals
    less_than / less_than_or_equals
    contains / not_contains
    starts_with / ends_with
    is_empty / is_not_empty
    is_true / is_false
    exists / not_exists

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from typing import Any

from omweb.automation.application.workflows.template import substitute
from omweb.automation.domain.nodes.definition import (
    NodeCapability,
    NodeDefinition,
)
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


# ---------------------------------------------------------------------------
# Definition
# ---------------------------------------------------------------------------


CONDITION_DEFINITION = NodeDefinition(
    type_id="core.condition",
    version=1,
    name="Condition",
    category="core",
    description=(
        "Evaluate a condition over a resolved field and route the "
        "execution to the true or false branch."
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
            "true",
            data_type=DataType.JSON,
            description="Selected when the condition evaluates to true.",
        ),
        output_port(
            "false",
            data_type=DataType.JSON,
            description="Selected when the condition evaluates to false.",
        ),
    ),
    input_schema={
        "type": "object",
        "properties": {
            "field": {
                "type": "string",
                "description": (
                    "Template expression resolving to the value to "
                    "test (e.g. '{{trigger.status}}')."
                ),
            },
            "operator": {
                "type": "string",
                "enum": [
                    "equals",
                    "not_equals",
                    "greater_than",
                    "greater_than_or_equals",
                    "less_than",
                    "less_than_or_equals",
                    "contains",
                    "not_contains",
                    "starts_with",
                    "ends_with",
                    "is_empty",
                    "is_not_empty",
                    "is_true",
                    "is_false",
                    "exists",
                    "not_exists",
                ],
            },
            "value": {
                "description": (
                    "Comparison value. Ignored by unary operators "
                    "(is_empty, exists, is_true, etc.)."
                ),
            },
        },
        "required": ["field", "operator"],
    },
    output_schema={
        "type": "object",
        "properties": {
            "matched": {"type": "boolean"},
            "field": {"type": "string"},
            "operator": {"type": "string"},
            "actual": {},
            "expected": {},
        },
    },
    ui_schema={
        "fields": [
            {
                "name": "field",
                "type": "expression",
                "label": "Field",
                "required": True,
            },
            {
                "name": "operator",
                "type": "select",
                "label": "Operator",
                "required": True,
            },
            {
                "name": "value",
                "type": "text",
                "label": "Value",
                "required": False,
            },
        ],
    },
    executor_key="core.condition.executor",
    capabilities=(),
    supports_retry=True,
    supports_timeout=True,
    requires_credentials=False,
)


# ---------------------------------------------------------------------------
# Operator evaluation
# ---------------------------------------------------------------------------


_UNARY_OPERATORS = frozenset(
    {
        "is_empty",
        "is_not_empty",
        "is_true",
        "is_false",
        "exists",
        "not_exists",
    }
)


def _evaluate(
    actual: Any,
    operator: str,
    expected: Any,
) -> bool:
    """Evaluate ``actual <operator> expected``, safely.

    Comparison failures (e.g. comparing a dict to a number with
    ``greater_than``) return False rather than raising. A condition
    that cannot be evaluated should branch to False so the graph's
    error routing can handle it. This is the same policy the
    frontend uses to preview conditions.
    """
    if operator == "equals":
        return actual == expected
    if operator == "not_equals":
        return actual != expected
    if operator == "greater_than":
        return _coerce_number(actual) > _coerce_number(expected)
    if operator == "greater_than_or_equals":
        return _coerce_number(actual) >= _coerce_number(expected)
    if operator == "less_than":
        return _coerce_number(actual) < _coerce_number(expected)
    if operator == "less_than_or_equals":
        return _coerce_number(actual) <= _coerce_number(expected)
    if operator == "contains":
        if isinstance(actual, str):
            return str(expected) in actual
        if isinstance(actual, (list, tuple, set)):
            return expected in actual
        if isinstance(actual, dict):
            return expected in actual
        return False
    if operator == "not_contains":
        if isinstance(actual, str):
            return str(expected) not in actual
        if isinstance(actual, (list, tuple, set)):
            return expected not in actual
        if isinstance(actual, dict):
            return expected not in actual
        return True
    if operator == "starts_with":
        return isinstance(actual, str) and actual.startswith(str(expected))
    if operator == "ends_with":
        return isinstance(actual, str) and actual.endswith(str(expected))
    if operator == "is_empty":
        return _is_empty(actual)
    if operator == "is_not_empty":
        return not _is_empty(actual)
    # ``substitute`` renders whole-string placeholders via ``str()``
    # for backward compatibility with V1 templates, so a Python
    # ``True`` arrives here as the string ``"True"``. Accept both
    # forms so ``is_true`` works regardless of whether the field was
    # templated or passed raw.
    if operator == "is_true":
        return actual is True or actual == "True"
    if operator == "is_false":
        return actual is False or actual == "False"
    if operator == "exists":
        return actual is not None
    if operator == "not_exists":
        return actual is None
    # Unknown operator — never silently succeed.
    raise ValueError(
        f"Condition operator {operator!r} is not supported. "
        f"This should have been caught by input_schema validation."
    )


def _coerce_number(value: Any) -> float:
    """Coerce a value to float for numeric comparison; else -inf."""
    if isinstance(value, bool):
        # Booleans are ints in Python; treat them as numbers.
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return float("-inf")
    return float("-inf")


def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value == ""
    if isinstance(value, (list, tuple, dict, set)):
        return len(value) == 0
    return False


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------


_UNRESOLVED_PREFIX = "{{"


class ConditionExecutor:
    """Evaluates the condition declared on a ``core.condition`` node."""

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        parameters = node.parameters or {}
        raw_field = parameters.get("field")
        operator = parameters.get("operator")
        expected = parameters.get("value")

        # Structural validation should have caught these, but the
        # executor defends against bad data reaching it (e.g. from a
        # legacy-migrated graph that bypassed schema validation).
        if not isinstance(raw_field, str) or not raw_field.strip():
            return self._fail(
                reason="missing_field",
                detail=(
                    "Condition node requires a non-empty 'field' "
                    "parameter."
                ),
            )
        if not isinstance(operator, str) or operator not in _UNARY_OPERATORS and operator not in {
            "equals",
            "not_equals",
            "greater_than",
            "greater_than_or_equals",
            "less_than",
            "less_than_or_equals",
            "contains",
            "not_contains",
            "starts_with",
            "ends_with",
        }:
            return self._fail(
                reason="invalid_operator",
                detail=(
                    f"Condition node requires a supported 'operator'; "
                    f"got {operator!r}."
                ),
            )

        # Resolve the field against the data context.
        # ``substitute`` returns the placeholder string itself when the
        # path cannot be resolved. We use that as our "not resolved"
        # signal, matching the policy used by the Transform node.
        resolved = substitute(raw_field, context.data_context)

        if (
            isinstance(resolved, str)
            and resolved == raw_field
            and raw_field.lstrip().startswith(_UNRESOLVED_PREFIX)
        ):
            # Placeholder survived — the referenced path does not exist
            # in the current data context. Treat as False so the graph
            # can route to an error branch, but include a diagnostic.
            return NodeResult(
                output={
                    "matched": False,
                    "field": raw_field,
                    "operator": operator,
                    "actual": None,
                    "expected": expected,
                },
                selected_outputs=("false",),
                metadata={
                    "reason": "field_not_resolved",
                    "field": raw_field,
                },
            )

        matched = _evaluate(resolved, operator, expected)

        return NodeResult(
            output={
                "matched": matched,
                "field": raw_field,
                "operator": operator,
                "actual": resolved,
                "expected": expected,
            },
            selected_outputs=("true",) if matched else ("false",),
            metadata={},
        )

    @staticmethod
    def _fail(*, reason: str, detail: str) -> NodeResult:
        """Route to the false branch with a diagnostic."""
        return NodeResult(
            output={
                "matched": False,
                "error": reason,
                "detail": detail,
            },
            selected_outputs=("false",),
            metadata={"reason": reason},
        )


__all__ = [
    "CONDITION_DEFINITION",
    "ConditionExecutor",
]
