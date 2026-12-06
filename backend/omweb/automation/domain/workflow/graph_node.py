# backend/omweb/automation/domain/workflow/graph_node.py

"""GraphNode — a single node instance within a workflow graph.

A ``GraphNode`` is the runtime counterpart of ``NodeDefinition``: the
definition declares what a *type* of node looks like; the graph node
is one *instance* with concrete parameter values, credentials, and a
position on the canvas.

Design rules (Blueprint §7.1, ADR-002, ADR-004):
  * The node is a frozen value object with a stable ``id`` that is
    unique within its owning graph.
  * Its ``type_id`` and ``version`` pin the NodeDefinition it was
    authored against. Later definition updates do not affect this
    node — the graph carries the version it was built with.
  * ``position`` is UI-only. It never influences execution ordering;
    the Graph Scheduler derives that from edges.
  * ``parameters`` NEVER contains secrets. Credentials travel as
    ``credential_refs`` (opaque connection ids resolved at runtime by
    the Credential Store).

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from omweb.automation.shared.errors import ValidationError


# ---------------------------------------------------------------------------
# Position
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NodePosition:
    """Canvas position of a node.

    Purely presentational — nothing in the runtime reads this. Stored
    so the editor can restore the user's layout across sessions.
    """

    x: float
    y: float

    def __post_init__(self) -> None:
        # Coordinates can be any finite float. We reject NaN and inf
        # because they break JSON serialization in a way that's hard
        # to diagnose later.
        for axis_name, value in (("x", self.x), ("y", self.y)):
            if value != value:  # NaN check
                raise ValidationError(
                    f"NodePosition.{axis_name} cannot be NaN."
                )
            if value in (float("inf"), float("-inf")):
                raise ValidationError(
                    f"NodePosition.{axis_name} cannot be infinite."
                )


# ---------------------------------------------------------------------------
# GraphNode
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GraphNode:
    """One node instance in a workflow graph.

    Attributes:
        id: Unique identifier within the owning graph. Referenced by
            ``GraphEdge.source`` / ``GraphEdge.target``. Must match
            the regex ``^[A-Za-z_][A-Za-z0-9_-]*$`` so it survives
            template substitution without escaping.
        type_id: Node type identifier (matches ``NodeDefinition.type_id``).
        version: Pinned NodeDefinition version. The runtime resolves
            ``(type_id, version)`` against the Node Registry; a
            missing definition fails the graph at publish time.
        position: Canvas position for the editor.
        parameters: Resolved configuration values. NEVER contains
            secrets — those live in ``credential_refs``.
        credential_refs: Mapping of credential slot name -> connection
            id. Example: ``{"telegram": "conn_abc123"}``. The slot
            names correspond to the node type's declared credential
            slots (a future extension of ``NodeDefinition``).
        retry: Optional per-node retry override. Shape matches
            ``domain/execution/retry.RetryPolicy`` once Phase 4 fixes
            the schema drift documented in CP-001. For now, opaque
            dict so callers can express intent without a code change.
        timeout_seconds: Hard timeout for a single execution attempt.
            Zero means "use the node type's default"; the compiler
            validates against the definition's ``supports_timeout``.
        disabled: When True, the node is bypassed at execution time —
            all incoming edges flow through to all outgoing edges
            without executing the node's logic. Useful for
            temporarily disabling a step without deleting it.

    Validation:
        * ``id`` matches the required regex and is non-empty.
        * ``type_id`` is namespaced (contains at least one dot).
        * ``version`` is >= 1.
        * ``timeout_seconds`` is >= 0.
    """

    id: str
    type_id: str
    version: int
    position: NodePosition
    parameters: dict[str, Any] = field(default_factory=dict)
    credential_refs: dict[str, str] = field(default_factory=dict)
    retry: dict[str, Any] | None = None
    timeout_seconds: int = 0
    disabled: bool = False

    def __post_init__(self) -> None:
        if not self.id:
            raise ValidationError("GraphNode.id must be non-empty.")
        if not _is_valid_node_id(self.id):
            raise ValidationError(
                f"GraphNode.id {self.id!r} contains invalid characters. "
                f"Allowed: letters, digits, underscore, dash; must "
                f"start with a letter or underscore."
            )
        if not self.type_id or "." not in self.type_id:
            raise ValidationError(
                f"GraphNode.type_id must be namespaced (contain at "
                f"least one dot): {self.type_id!r}."
            )
        if self.version < 1:
            raise ValidationError("GraphNode.version must be >= 1.")
        if self.timeout_seconds < 0:
            raise ValidationError(
                "GraphNode.timeout_seconds must be >= 0."
            )

        # Credential refs are connection ids, never raw secrets.
        # We cannot detect a secret from a string in general, but we
        # enforce that the VALUES are non-empty strings so that a
        # caller who accidentally stashed a dict gets a clear error.
        for slot, ref in self.credential_refs.items():
            if not isinstance(ref, str) or not ref.strip():
                raise ValidationError(
                    f"GraphNode.credential_refs[{slot!r}] must be a "
                    f"non-empty string (a connection id), never a "
                    f"raw secret or structured value."
                )

    def with_disabled(self, disabled: bool) -> "GraphNode":
        """Return a copy with the ``disabled`` flag replaced."""
        return GraphNode(
            id=self.id,
            type_id=self.type_id,
            version=self.version,
            position=self.position,
            parameters=dict(self.parameters),
            credential_refs=dict(self.credential_refs),
            retry=dict(self.retry) if self.retry is not None else None,
            timeout_seconds=self.timeout_seconds,
            disabled=disabled,
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


_ALLOWED_ID_FIRST = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_")
_ALLOWED_ID_REST = _ALLOWED_ID_FIRST | set("0123456789-")


def _is_valid_node_id(value: str) -> bool:
    """Return True if ``value`` is a legal graph node id."""
    if not value:
        return False
    if value[0] not in _ALLOWED_ID_FIRST:
        return False
    return all(ch in _ALLOWED_ID_REST for ch in value[1:])


__all__ = ["GraphNode", "NodePosition"]
