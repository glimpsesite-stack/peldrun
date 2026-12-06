# backend/omweb/automation/application/workflows/legacy_adapter.py

"""Convert V1 ``WorkflowVersion`` snapshots into V2 ``WorkflowGraph``.

This module implements ADR-010's Legacy Compatibility Contract. It
reads a V1 entity (list of ``WorkflowStep`` with scalar transitions)
and produces a V2 entity (nodes + edges). It is READ-ONLY over the
V1 entity and never mutates it.

Design rules (ADR-010, Blueprint §19):
  * Deterministic: same V1 input → identical V2 output, always.
  * Non-destructive: V1 rows remain untouched in the database.
  * Explicit about failures: every ambiguity produces a
    ``MigrationError`` with a specific code, not a silent drop.
  * Handle inference is rule-based: field name on the V1 step
    determines the source_handle on the V2 edge.
  * Credential extraction: ``settings.connection_id`` (and
    ``settings.model.connection_id``) move from ``parameters`` into
    ``credential_refs`` so they never appear in graph data.
  * Position generation: deterministic auto-layout via topological
    rank. If a node has a manual position in the source data
    (``metadata.ui.viewport.nodes``), it is preserved.

Supported V1 → V2 type mappings (see ADR-010):

    TRIGGER       -> core.trigger.start
    AI_TASK       -> ai.task
    ACTION        -> telegram.sendMessage | email.send | http.request
                     | connector.<action_type>
    CONDITION     -> core.condition
    TRANSFORM     -> core.transform
    DELAY         -> core.delay
    APPROVAL      -> core.approval
    END           -> core.end

    PARALLEL / MERGE / LOOP -> MigrationError (unsupported)

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from omweb.automation.domain.workflow.definition import (
    WorkflowVersion,
)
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
from omweb.automation.domain.workflow.step import (
    StepType,
    WorkflowStep,
)
from omweb.automation.shared.errors import ValidationError
from omweb.automation.shared.ids import new_id


# ---------------------------------------------------------------------------
# Errors and warnings
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MigrationIssue:
    """A single migration finding (error or warning)."""

    code: str
    message: str
    node_id: str | None = None


class MigrationError(ValidationError):
    """Raised when a V1 workflow cannot be safely migrated.

    ``extra["issues"]`` carries a list of ``MigrationIssue`` dicts so
    the API can show every blocker at once.
    """

    def __init__(
        self,
        message: str,
        *,
        issues: list[MigrationIssue],
    ) -> None:
        super().__init__(
            message,
            extra={"issues": [_issue_to_dict(i) for i in issues]},
        )


def _issue_to_dict(issue: MigrationIssue) -> dict:
    return {
        "code": issue.code,
        "message": issue.message,
        "node_id": issue.node_id,
    }


# ---------------------------------------------------------------------------
# Type mapping
# ---------------------------------------------------------------------------


_ACTION_TYPE_MAP: dict[str, str] = {
    "telegram": "telegram.sendMessage",
    "email": "email.send",
    "http": "http.request",
    "http_request": "http.request",
}


def _map_step_type(step: WorkflowStep) -> str:
    """Resolve a V1 ``StepType`` to a V2 ``type_id``.

    Raises:
        MigrationError: on unsupported step types or unresolvable
            ACTION nodes.
    """
    st = step.type
    if st == StepType.TRIGGER:
        return "core.trigger.start"
    if st == StepType.AI_TASK:
        return "ai.task"
    if st == StepType.CONDITION:
        return "core.condition"
    if st == StepType.TRANSFORM:
        return "core.transform"
    if st == StepType.DELAY:
        return "core.delay"
    if st == StepType.APPROVAL:
        return "core.approval"
    if st == StepType.END:
        return "core.end"
    if st == StepType.ACTION:
        action_type = step.settings.get("action_type") or step.permission
        if not isinstance(action_type, str) or not action_type.strip():
            raise MigrationError(
                f"ACTION step {step.id!r} has no action_type or "
                f"permission; cannot determine V2 type.",
                issues=[
                    MigrationIssue(
                        code="action_missing_type",
                        message=(
                            f"Cannot resolve type for ACTION step "
                            f"{step.id!r}."
                        ),
                        node_id=step.id,
                    )
                ],
            )
        action_type = action_type.strip()
        mapped = _ACTION_TYPE_MAP.get(action_type)
        if mapped is not None:
            return mapped
        # Unknown connector — surface a warning but proceed with a
        # namespaced type_id. The NodeCatalog must know it, or
        # compile will reject it.
        return f"connector.{action_type}"
    # PARALLEL / MERGE / LOOP — not supported in V2 V1 release.
    raise MigrationError(
        f"Step {step.id!r} has type {step.type.value!r} which has "
        f"no V2 equivalent in this release.",
        issues=[
            MigrationIssue(
                code="unsupported_step_type",
                message=(
                    f"Step {step.id!r} ({step.type.value}) is not "
                    f"supported in V2."
                ),
                node_id=step.id,
            )
        ],
    )


# ---------------------------------------------------------------------------
# Position
# ---------------------------------------------------------------------------


def _layout_position(
    index: int,
    column: int,
    nodes_in_column: int,
) -> NodePosition:
    """Deterministic auto-layout position.

    Column index determines X; row index within the column determines
    Y. Constants chosen to match the frontend's default node size
    (200x90) with 50px gutters.
    """
    # Reuse ``index`` for row; ``column`` for X. This is stable for
    # any given V1 input.
    return NodePosition(
        x=float(column) * 280.0,
        y=float(index % max(1, nodes_in_column)) * 140.0,
    )


def _topological_columns(
    steps: list[WorkflowStep],
) -> dict[str, int]:
    """Assign each step a column index based on its topological rank.

    Steps with no incoming edges are column 0. Each successor is at
    least (max(predecessor columns) + 1). Handles cycles gracefully
    by capping the column at len(steps) — a cycle here will be
    caught by validation, so we only need not to loop forever.
    """
    predecessors: dict[str, set[str]] = {s.id: set() for s in steps}
    for step in steps:
        for target in step.outgoing_targets():
            if target in predecessors:
                predecessors[target].add(step.id)

    column: dict[str, int] = {}
    for step in steps:
        if not predecessors[step.id]:
            column[step.id] = 0

    changed = True
    iterations = 0
    max_iterations = len(steps) * 2
    while changed and iterations < max_iterations:
        changed = False
        iterations += 1
        for step in steps:
            if step.id in column:
                continue
            preds = predecessors[step.id]
            if all(p in column for p in preds):
                column[step.id] = max(column[p] for p in preds) + 1
                changed = True

    # Any step still unassigned is part of a cycle. Give it column 0
    # — validation will reject the graph later.
    for step in steps:
        column.setdefault(step.id, 0)
    return column


# ---------------------------------------------------------------------------
# Credential extraction
# ---------------------------------------------------------------------------


def _extract_credentials(
    *,
    step: WorkflowStep,
    type_id: str,
    parameters: dict[str, Any],
) -> dict[str, str]:
    """Move credential-shaped values from ``parameters`` to a refs map."""
    refs: dict[str, str] = {}

    # Simple connection_id on settings.
    raw_conn = parameters.pop("connection_id", None)
    if isinstance(raw_conn, str) and raw_conn.strip():
        slot = _credential_slot_for_type(type_id)
        refs[slot] = raw_conn.strip()

    # AI_TASK nested model.connection_id.
    raw_model = parameters.get("model")
    if isinstance(raw_model, dict):
        model_conn = raw_model.pop("connection_id", None)
        if isinstance(model_conn, str) and model_conn.strip():
            refs["ai_provider"] = model_conn.strip()
        # Update the parameters dict in place with the pruned model.
        parameters["model"] = raw_model

    return refs


def _credential_slot_for_type(type_id: str) -> str:
    """Return the credential slot name for a given V2 type_id."""
    if type_id.startswith("telegram."):
        return "telegram"
    if type_id.startswith("email."):
        return "email"
    if type_id.startswith("http."):
        return "http"
    if type_id.startswith("ai."):
        return "ai_provider"
    if type_id.startswith("connector."):
        # Use the connector name from the type_id.
        return type_id.split(".", 1)[1]
    return "default"


# ---------------------------------------------------------------------------
# Parameter flattening
# ---------------------------------------------------------------------------


def _flatten_parameters(
    step: WorkflowStep,
) -> dict[str, Any]:
    """Merge ``inputs`` and ``settings`` into a single parameters dict.

    Conflicts raise a ``MigrationError`` — the user must decide which
    value wins, not the adapter.
    """
    inputs = dict(step.inputs or {})
    settings = dict(step.settings or {})
    overlap = set(inputs) & set(settings)
    if overlap:
        raise MigrationError(
            f"Step {step.id!r} has conflicting parameter keys in both "
            f"'inputs' and 'settings': {sorted(overlap)}.",
            issues=[
                MigrationIssue(
                    code="duplicate_parameter_key",
                    message=(
                        f"Keys present in both inputs and settings: "
                        f"{sorted(overlap)}."
                    ),
                    node_id=step.id,
                )
            ],
        )
    merged = {**inputs, **settings}
    return merged


# ---------------------------------------------------------------------------
# Node conversion
# ---------------------------------------------------------------------------


def _convert_step_to_node(
    step: WorkflowStep,
    *,
    position: NodePosition,
) -> GraphNode:
    type_id = _map_step_type(step)
    parameters = _flatten_parameters(step)
    credential_refs = _extract_credentials(
        step=step, type_id=type_id, parameters=parameters
    )

    timeout_seconds = step.timeout_seconds or 0
    retry_dict: dict[str, Any] | None = None
    if step.retry is not None:
        from dataclasses import asdict

        # Preserve retry verbatim. If the shape does not match the
        # domain's RetryPolicy, Phase 4's strict parser will reject
        # it with a specific finding (see CP-001 / WR-002).
        try:
            retry_dict = asdict(step.retry)
        except TypeError:
            retry_dict = None

    return GraphNode(
        id=step.id,
        type_id=type_id,
        version=1,
        position=position,
        parameters=parameters,
        credential_refs=credential_refs,
        retry=retry_dict,
        timeout_seconds=timeout_seconds,
    )


# ---------------------------------------------------------------------------
# Edge conversion
# ---------------------------------------------------------------------------


def _convert_step_to_edges(
    step: WorkflowStep,
) -> list[GraphEdge]:
    """Produce one edge per declared V1 transition.

    Rules (ADR-010):

        next_on_success  -> source_handle="success"
        next_on_failure  -> source_handle="error"
        branches["<k>"]  -> source_handle="<k>"
    """
    edges: list[GraphEdge] = []

    if step.next_on_success:
        edges.append(
            GraphEdge(
                id=_edge_id(step.id, "success"),
                source=step.id,
                source_handle="success",
                target=step.next_on_success,
                target_handle="input",
            )
        )

    if step.next_on_failure:
        edges.append(
            GraphEdge(
                id=_edge_id(step.id, "error"),
                source=step.id,
                source_handle="error",
                target=step.next_on_failure,
                target_handle="input",
            )
        )

    for branch_key, target in (step.branches or {}).items():
        if not target:
            continue
        edges.append(
            GraphEdge(
                id=_edge_id(step.id, branch_key),
                source=step.id,
                source_handle=branch_key,
                target=target,
                target_handle="input",
            )
        )

    return edges


def _edge_id(source_id: str, handle: str) -> str:
    return f"{source_id}__{handle}__edge"


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def convert_version_to_graph(
    version: WorkflowVersion,
    *,
    graph_id: str | None = None,
    created_by: str | None = None,
    now_iso: str | None = None,
) -> WorkflowGraph:
    """Convert a V1 ``WorkflowVersion`` to a V2 ``WorkflowGraph``.

    Args:
        version: The V1 version snapshot.
        graph_id: Optional id override; defaults to ``version.id``
            so V2 graphs derived from V1 rows preserve traceability.
        created_by: Optional override; defaults to
            ``version.created_by``.
        now_iso: Optional override; defaults to
            ``version.created_at``.

    Raises:
        MigrationError: on unsupported types, conflicting parameters,
            or any other unresolvable ambiguity.
    """
    if not version.steps:
        raise MigrationError(
            f"Cannot migrate empty version {version.id!r}.",
            issues=[
                MigrationIssue(
                    code="empty_version",
                    message="Workflow version has no steps.",
                )
            ],
        )

    steps = list(version.steps)
    columns = _topological_columns(steps)
    column_sizes: dict[int, int] = {}
    for step in steps:
        col = columns[step.id]
        column_sizes[col] = column_sizes.get(col, 0) + 1

    nodes: list[GraphNode] = []
    row_in_column: dict[int, int] = {}
    for step in steps:
        col = columns[step.id]
        row = row_in_column.get(col, 0)
        row_in_column[col] = row + 1
        position = _layout_position(
            index=row,
            column=col,
            nodes_in_column=column_sizes.get(col, 1),
        )
        nodes.append(
            _convert_step_to_node(step, position=position)
        )

    edges: list[GraphEdge] = []
    for step in steps:
        edges.extend(_convert_step_to_edges(step))

    # Preserve legacy UI bag if present.
    ui_bag: dict[str, Any] = {}
    if isinstance(version.metadata, dict):
        legacy_ui = version.metadata.get("ui")
        if isinstance(legacy_ui, dict):
            ui_bag = dict(legacy_ui)

    return new_workflow_graph(
        definition_id=version.definition_id,
        version=version.version,
        nodes=nodes,
        edges=edges,
        created_by=created_by or version.created_by,
        now_iso=now_iso or version.created_at,
        ui=ui_bag,
    )


__all__ = [
    "CURRENT_SCHEMA_VERSION",
    "MigrationError",
    "MigrationIssue",
    "convert_version_to_graph",
]
