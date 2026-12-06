# backend/omweb/automation/domain/workflow/graph_edge.py

"""GraphEdge — a directed, handle-typed connection between two nodes.

The edge is the single most important structural element of a V2
workflow graph. It carries the identity of *which* output of the
source node feeds *which* input of the target node, via the
``source_handle`` and ``target_handle`` fields.

Design rules (Blueprint §7.2, §11.3, ADR-002):
  * An edge is a frozen value object with a stable ``id``.
  * ``source_handle`` and ``target_handle`` MUST match a port id
    declared by the corresponding NodeDefinition. The Graph
    Compiler enforces this at compile time; the entity itself
    only enforces non-empty strings.
  * The edge does NOT carry a condition or a weight. Conditional
    routing is expressed by declaring multiple outputs on the
    source node (e.g. Condition exposes ``true`` and ``false``);
    the runtime activates exactly one of them per run.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from dataclasses import dataclass

from omweb.automation.shared.errors import ValidationError


@dataclass(frozen=True, slots=True)
class GraphEdge:
    """A single directed edge between two graph nodes.

    Attributes:
        id: Unique identifier within the owning graph. Used by the
            runtime's execution-event log to attribute edge activation
            to specific transitions.
        source: Id of the source ``GraphNode``. Must exist in the graph.
        source_handle: Port id on the source node that drives this
            edge. Matches ``NodeDefinition.output_ports[*].id``.
            Examples: ``"success"``, ``"error"``, ``"true"``, ``"false"``,
            ``"case_1"``, ``"default"``.
        target: Id of the target ``GraphNode``. Must exist in the graph.
        target_handle: Port id on the target node that receives this
            edge. Matches ``NodeDefinition.input_ports[*].id``. Often
            ``"input"`` but may be ``"context"``, ``"error_input"``,
            etc., for multi-input nodes.
        label: Optional human-readable label shown on the canvas.
            Purely cosmetic.

    Validation:
        * Every field except ``label`` is non-empty after strip.
        * ``source != target`` — self-edges are forbidden in V1. Loops
          are expressed via the explicit ``core.loop`` node type, not
          by graph-level cycles. This keeps cycle detection simple
          and makes the DAG invariant enforceable at compile time.
    """

    id: str
    source: str
    source_handle: str
    target: str
    target_handle: str
    label: str = ""

    def __post_init__(self) -> None:
        for field_name in (
            "id",
            "source",
            "source_handle",
            "target",
            "target_handle",
        ):
            value = getattr(self, field_name)
            if not value or not value.strip():
                raise ValidationError(
                    f"GraphEdge.{field_name} must be non-empty."
                )

        if self.source == self.target:
            raise ValidationError(
                f"GraphEdge {self.id!r} is a self-edge "
                f"(source == target == {self.source!r}). Self-edges "
                f"are forbidden; use a core.loop node for iteration."
            )


__all__ = ["GraphEdge"]
