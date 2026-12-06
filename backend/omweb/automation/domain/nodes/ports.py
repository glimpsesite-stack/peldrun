# backend/omweb/automation/domain/nodes/ports.py

"""Port definitions for node input/output contracts.

A Port is the typed connection point between two nodes in a workflow
graph. Every node type declares its ports statically; they are the only
mechanism by which the Graph Compiler can validate that an edge is
legitimate.

Design rules (Blueprint ADR-007):
  * A port is a frozen value object — no identity beyond its fields.
  * Ports belong to the Node Definition, not to a Node instance.
  * Two ports on the same Node Definition MUST have distinct ids.
  * An INPUT port with ``multiple=True`` accepts more than one incoming
    edge (the Merge pattern). An OUTPUT port with ``multiple=True``
    permits fan-out to more than one downstream node.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from omweb.automation.shared.errors import ValidationError


class PortDirection(StrEnum):
    """Direction of a Port relative to its owning node."""

    INPUT = "input"
    OUTPUT = "output"


class DataType(StrEnum):
    """Canonical data types permitted on a port connection.

    The list is deliberately small. Richer typing (e.g. an "AI Message"
    with role/content structure, or "binary/stream") is deferred until
    a concrete node requires it. A shared, restrictive vocabulary lets
    the UI validate connections at design time and the compiler reject
    incompatible edges deterministically.
    """

    JSON = "json"
    STRING = "string"
    NUMBER = "number"
    BOOLEAN = "boolean"
    OBJECT = "object"
    ARRAY = "array"
    FILE = "file"    # A reference to object storage, never raw bytes.
    NULL = "null"    # Explicitly-empty; used by Skip-style nodes.


@dataclass(frozen=True, slots=True)
class PortDefinition:
    """A single typed connection point on a node type.

    Attributes:
        id: Identifier unique within the owning NodeDefinition. This
            value appears verbatim as ``source_handle`` or
            ``target_handle`` in ``GraphEdge`` records.
        direction: Whether the port accepts or produces data.
        data_type: Canonical type of values flowing through this port.
        required: For INPUT ports, whether the node requires at least
            one incoming edge to be considered valid by the Graph
            Compiler. OUTPUT ports are always considered "not required"
            because a node may legitimately not exercise every output
            on every run (Condition selects exactly one branch).
        multiple: Whether the port accepts/produces multiple edges.
            INPUT+multiple is the Merge pattern. OUTPUT+multiple is
            normal fan-out and is safe by default.
        description: Human-readable hint shown in the UI.
    """

    id: str
    direction: PortDirection
    data_type: DataType = DataType.JSON
    required: bool = False
    multiple: bool = False
    description: str = ""

    def __post_init__(self) -> None:
        if not self.id or not self.id.strip():
            raise ValidationError("PortDefinition.id must be non-empty.")
        if any(ch.isspace() for ch in self.id):
            raise ValidationError(
                f"PortDefinition.id must not contain whitespace: "
                f"{self.id!r}."
            )
        if self.direction == PortDirection.OUTPUT and self.required:
            raise ValidationError(
                f"Output port {self.id!r} cannot be required. A node "
                f"may legitimately skip an output on a given run."
            )

    @property
    def is_input(self) -> bool:
        return self.direction == PortDirection.INPUT

    @property
    def is_output(self) -> bool:
        return self.direction == PortDirection.OUTPUT


# ---------------------------------------------------------------------------
# Convenience constructors
# ---------------------------------------------------------------------------


def input_port(
    id: str,
    data_type: DataType = DataType.JSON,
    *,
    required: bool = False,
    multiple: bool = False,
    description: str = "",
) -> PortDefinition:
    """Build an INPUT PortDefinition with sensible defaults."""
    return PortDefinition(
        id=id,
        direction=PortDirection.INPUT,
        data_type=data_type,
        required=required,
        multiple=multiple,
        description=description,
    )


def output_port(
    id: str,
    data_type: DataType = DataType.JSON,
    *,
    multiple: bool = False,
    description: str = "",
) -> PortDefinition:
    """Build an OUTPUT PortDefinition. ``required`` is always False."""
    return PortDefinition(
        id=id,
        direction=PortDirection.OUTPUT,
        data_type=data_type,
        required=False,
        multiple=multiple,
        description=description,
    )


# ---------------------------------------------------------------------------
# Port collection validation
# ---------------------------------------------------------------------------


def validate_ports(
    ports: tuple[PortDefinition, ...],
    *,
    allow_no_input: bool = False,
) -> None:
    """Validate a full port collection for a single node type.

    Enforced rules:
      * The collection is non-empty.
      * Every port id is unique within the collection.
      * At least one INPUT port exists UNLESS ``allow_no_input`` is
        True. Triggers legitimately have no inputs — they receive
        their data from outside the graph.

    The check does NOT enforce "exactly one input port" — nodes with
    multiple typed inputs (e.g. "message" and "context") are valid.
    Duplicate ids catch accidental copy-paste of the same logical port.

    Args:
        ports: The combined input + output port collection.
        allow_no_input: When True, permits zero INPUT ports. Set to
            True for trigger node definitions only.

    Raises:
        ValidationError: on any violation.
    """
    if not ports:
        raise ValidationError(
            "A node definition must declare at least one port."
        )

    seen: set[str] = set()
    has_input = False
    for port in ports:
        if port.id in seen:
            raise ValidationError(
                f"Duplicate port id in node definition: {port.id!r}."
            )
        seen.add(port.id)
        if port.is_input:
            has_input = True

    if not has_input and not allow_no_input:
        raise ValidationError(
            "A node definition must declare at least one INPUT port."
        )


__all__ = [
    "DataType",
    "PortDefinition",
    "PortDirection",
    "input_port",
    "output_port",
    "validate_ports",
]
