# backend/omweb/automation/adapters/persistence/models/workflow_graph.py

"""SQLAlchemy models for V2 workflow graphs (nodes and edges).

These tables supplement the V1 model, they do NOT replace it. A V1
``workflow_versions`` row continues to store its step list in
``workflow_steps``. A V2 ``workflow_versions`` row stores its graph
in ``workflow_nodes`` and ``workflow_edges``, and sets
``schema_version = 2``.

The discriminator column ``workflow_versions.schema_version`` is
added by the same Alembic migration that creates these two tables.
Existing V1 rows receive ``schema_version = 1`` via the column's
``server_default``, so the migration is additive and non-destructive.

Design rules (ADR-010, Blueprint §18.2):
  * Immutable children: nodes and edges are append-only descendants
    of an immutable version row. No UPDATE path is modelled.
  * No FK from a node to its target node. Transitions are edges, and
    edges reference node ids via ``node_id`` (a domain identifier
    scoped to the version), not the row PK. This keeps deletion of a
    node row and its incoming edges atomic per version.
  * ``order_index`` preserves the authoring order for stable UI
    rendering. The runtime derives execution order from edges, not
    from ``order_index``.
  * JSON columns carry fully-typed data that never touches the SQL
    layer as anything but an opaque string. Passwords, tokens, and
    other secrets are forbidden — see ``GraphNode.credential_refs``
    for the allowed shape.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from sqlalchemy import (
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from omweb.automation.shared.db.base import (
    Base,
    IdMixin,
    JSON_TEXT,
    UUID_STR,
)


# ---------------------------------------------------------------------------
# workflow_nodes
# ---------------------------------------------------------------------------


class WorkflowNodeModel(Base, IdMixin):
    """One row per node in a V2 workflow graph.

    V1 steps are NOT mirrored here. A workflow version is either V1
    (steps in ``workflow_steps``) or V2 (nodes in ``workflow_nodes``,
    edges in ``workflow_edges``). The ``schema_version`` column on
    ``workflow_versions`` is the sole discriminator.

    Column semantics:
        workflow_version_id: FK to ``workflow_versions.id``. ON DELETE
            CASCADE because nodes are children of a version.
        node_id: Domain identifier (e.g. ``"trigger_1"``). Unique
            within the version. This is what edges reference, not
            the row PK.
        type_id: V2 node type (e.g. ``"core.condition"``). Matches
            ``NodeDefinition.type_id``.
        node_version: Pinned ``NodeDefinition.version``. A row pins
            one specific definition, never floats.
        position_x / position_y: Canvas position. UI-only.
        parameters_json: Node configuration. Never contains secrets.
        credential_refs_json: Mapping of credential slot -> connection
            id. Example: ``{"telegram": "conn_abc123"}``.
        retry_json: Optional per-node retry policy. Shape matches the
            strict ``RetryPolicy`` domain contract (Phase 4); unknown
            keys are rejected at compile time, not here.
        timeout_seconds: Per-attempt timeout. Zero means "use the
            node type's default"; the compiler validates against
            ``NodeDefinition.supports_timeout``.
        disabled: When True, the node is bypassed at runtime (data
            flows through without executing the node's logic).
        order_index: Authoring order for stable UI rendering. Does
            NOT define execution order.
    """

    __tablename__ = "workflow_nodes"

    workflow_version_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("workflow_versions.id", ondelete="CASCADE"),
        nullable=False,
    )

    node_id: Mapped[str] = mapped_column(
        String(120), nullable=False
    )
    type_id: Mapped[str] = mapped_column(
        String(120), nullable=False
    )
    node_version: Mapped[int] = mapped_column(
        Integer, nullable=False
    )

    position_x: Mapped[float] = mapped_column(
        # SQLite stores float via REAL; SQLAlchemy maps this to
        # FLOAT which works across SQLite, Postgres, and MySQL.
        nullable=False,
    )
    position_y: Mapped[float] = mapped_column(
        nullable=False,
    )

    parameters_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False, default="{}"
    )
    credential_refs_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False, default="{}"
    )
    retry_json: Mapped[str | None] = mapped_column(
        JSON_TEXT, nullable=True
    )
    timeout_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    disabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )

    order_index: Mapped[int] = mapped_column(
        Integer, nullable=False
    )

    __table_args__ = (
        # A node_id must be unique within its version. This is the
        # invariant every edge reference relies on.
        UniqueConstraint(
            "workflow_version_id",
            "node_id",
            name="uq_workflow_nodes_version_node_id",
        ),
        # The single query the loader runs on every graph fetch:
        # "load all nodes for this version in display order".
        Index(
            "ix_workflow_nodes_version_order",
            "workflow_version_id",
            "order_index",
        ),
        # "Find all nodes of a given type across the workspace" —
        # used by analytics and future admin tooling.
        Index(
            "ix_workflow_nodes_type_id",
            "type_id",
        ),
    )


# ---------------------------------------------------------------------------
# workflow_edges
# ---------------------------------------------------------------------------


class WorkflowEdgeModel(Base, IdMixin):
    """One row per directed edge in a V2 workflow graph.

    Column semantics:
        workflow_version_id: FK to ``workflow_versions.id``. ON DELETE
            CASCADE because edges are children of a version.
        edge_id: Domain identifier (e.g. ``"trigger_1__main__edge"``).
            Unique within the version. Referenced by execution events
            so activations can be attributed to specific transitions.
        source_node_id: Domain id of the source node (matches
            ``workflow_nodes.node_id``, NOT ``workflow_nodes.id``).
        source_handle: Output port id on the source node. Must match
            a declared output port on the source's NodeDefinition.
        target_node_id: Domain id of the target node.
        target_handle: Input port id on the target node. Must match
            a declared input port on the target's NodeDefinition.
        label: Optional human-readable label. UI-only.
        order_index: Authoring order. UI-only.

    Referential integrity note:
        ``source_node_id`` and ``target_node_id`` are NOT foreign keys
        to ``workflow_nodes.node_id``. SQLite cannot express a
        composite FK on a non-PK column without a subquery workaround,
        and enforcing it at the DB level would prevent atomic version
        replacement. Integrity is enforced by
        ``WorkflowGraph.__post_init__`` (all edge endpoints exist)
        and by ``validate_graph`` (all handles resolve to real ports).
    """

    __tablename__ = "workflow_edges"

    workflow_version_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("workflow_versions.id", ondelete="CASCADE"),
        nullable=False,
    )

    edge_id: Mapped[str] = mapped_column(
        String(160), nullable=False
    )

    source_node_id: Mapped[str] = mapped_column(
        String(120), nullable=False
    )
    source_handle: Mapped[str] = mapped_column(
        String(120), nullable=False
    )
    target_node_id: Mapped[str] = mapped_column(
        String(120), nullable=False
    )
    target_handle: Mapped[str] = mapped_column(
        String(120), nullable=False
    )

    label: Mapped[str] = mapped_column(
        String(200), nullable=False, default=""
    )
    order_index: Mapped[int] = mapped_column(
        Integer, nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "workflow_version_id",
            "edge_id",
            name="uq_workflow_edges_version_edge_id",
        ),
        Index(
            "ix_workflow_edges_version_order",
            "workflow_version_id",
            "order_index",
        ),
        Index(
            "ix_workflow_edges_source",
            "workflow_version_id",
            "source_node_id",
        ),
        Index(
            "ix_workflow_edges_target",
            "workflow_version_id",
            "target_node_id",
        ),
    )


__all__ = ["WorkflowEdgeModel", "WorkflowNodeModel"]
