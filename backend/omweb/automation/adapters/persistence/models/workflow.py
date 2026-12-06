# backend/omweb/automation/adapters/persistence/models/workflow.py

"""SQLAlchemy models for the Workflow bounded context.

Tables:
  * ``workflow_definitions`` -- one row per logical workflow, owned
                                 1:1 by an automation.
  * ``workflow_versions``    -- immutable snapshots of a definition at
                                 each version number.
  * ``workflow_steps``       -- one row per step within a version, in
                                 execution order.

Design notes
------------

1. **Why three tables, not one JSON blob.**

   ``WorkflowVersion.steps`` is a tuple of ``WorkflowStep`` entities
   in the domain, but persisting it as a single JSON document would
   make it impossible to (a) validate FK integrity per step, (b)
   index step_type for analytics ("how often does ACTION fail"), and
   (c) later attach per-step execution statistics without
   denormalising. Three tables with a proper FK chain are the plan's
   explicit choice (v2.0 §47) and the right trade for a schema that
   will grow.

2. **Why workflow_definitions is UNIQUE on automation_id.**

   The ``Automation`` domain entity carries ``workflow_version: int``
   but no ``workflow_definition_id``. That only makes sense if each
   automation owns exactly ONE definition -- otherwise "which
   definition does version=3 refer to?" is ambiguous. The UNIQUE
   constraint encodes that invariant at the DB level so a bug in the
   application layer cannot produce an ambiguous state. A future
   "workflow template library" use case would need to relax this,
   which is a coordinated migration + domain change -- not a silent
   widening.

3. **Why workflow_versions has no updated_at.**

   Versions are append-only by design (plan §4.4 rule 7: a Run must
   never be affected by later edits). There is no UPDATE path for a
   version row, so an ``updated_at`` column would always equal
   ``created_at`` and mislead readers. We omit it deliberately rather
   than rely on the TimestampMixin's ``onupdate`` which would never
   fire.

4. **Why workflow_steps.id is a UUIDv7 while step_id is a slug.**

   ``WorkflowStep.id`` in the domain is a stable logical identifier
   (e.g. ``"classify"``) that references itself in ``next_on_success``
   / ``branches`` / etc. It is unique WITHIN a version, not globally.
   So we need:
     * a globally unique row PK (``id``, from IdMixin),
     * a per-version unique logical identifier (``step_id``).
   The uniqueness constraint is ``(workflow_version_id, step_id)``.

5. **No relationships yet.**

   FK columns exist but ``relationship()`` is deferred to Phase 2G
   (repositories). Reason: the mapper and repository need to control
   eager-loading strategy explicitly; auto-loaded lazy relationships
   would silently trigger extra queries on every load. Phase 2G
   will add ``relationship(..., lazy="raise")`` or ``lazy="selectin"``
   as appropriate per access pattern.
"""

from __future__ import annotations

from sqlalchemy import (
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from omweb.automation.shared.db.base import (
    Base,
    IdMixin,
    ISO_TS,
    JSON_TEXT,
    TimestampMixin,
    UUID_STR,
)


# ---------------------------------------------------------------------------
# workflow_definitions
# ---------------------------------------------------------------------------


class WorkflowDefinitionModel(Base, IdMixin, TimestampMixin):
    """One row per logical workflow owned by an automation.

    The 1:1 relationship with ``automations`` is enforced by UNIQUE
    on ``automation_id`` (see module docstring point 2). The
    ``current_version`` column is the version NUMBER, not an FK; the
    actual row is located via ``(definition_id, version)``.
    """

    __tablename__ = "workflow_definitions"

    automation_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("automations.id", ondelete="CASCADE"),
        nullable=False,
    )

    name: Mapped[str] = mapped_column(String(200), nullable=False)

    # Active version number. Reader flow:
    #   1. Load this row, read current_version.
    #   2. Query workflow_versions WHERE definition_id = ? AND version = ?.
    # The two-step fetch is intentional: it lets the definition row
    # carry the "pointer" without a circular FK (version -> definition
    # and definition -> version cannot both be NOT NULL FKs).
    current_version: Mapped[int] = mapped_column(
        Integer, nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "automation_id",
            name="uq_workflow_definitions_automation_id",
        ),
        Index(
            "ix_workflow_definitions_automation_id",
            "automation_id",
        ),
    )


# ---------------------------------------------------------------------------
# workflow_versions
# ---------------------------------------------------------------------------


class WorkflowVersionModel(Base, IdMixin):
    """Immutable snapshot of a workflow at a specific version number.

    No ``updated_at`` and no ``RevisionMixin`` -- rows are INSERT-only.
    No ``SoftDeleteMixin`` -- deletion of a version is a cascading
    side-effect of hard-deleting the definition (retention policy
    may also purge old versions explicitly, which is an out-of-band
    job and not modeled here).

    The ``(definition_id, version)`` UNIQUE constraint is the
    invariant the domain relies on: a Run pinning ``workflow_version
    = 3`` must resolve to exactly one snapshot.
    """

    __tablename__ = "workflow_versions"

    definition_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("workflow_definitions.id", ondelete="CASCADE"),
        nullable=False,
    )

    version: Mapped[int] = mapped_column(Integer, nullable=False)

    created_by: Mapped[str] = mapped_column(
        String(200), nullable=False
    )

    created_at: Mapped[str] = mapped_column(
        ISO_TS, nullable=False
    )

    # Schema discriminator: 1 = V1 (steps in workflow_steps),
    # 2 = V2 (nodes in workflow_nodes, edges in workflow_edges).
    # Added by migration 20261206_add_graph_v2_schema. Existing
    # rows received server_default="1"; new V2 rows are inserted
    # with an explicit value of CURRENT_SCHEMA_VERSION.
    schema_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default="1",
    )

    # Opaque metadata bag (author, notes, tags, ...) as defined by
    # WorkflowVersion.metadata in the domain. Serialised by the mapper.
    metadata_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False, default="{}"
    )

    __table_args__ = (
        UniqueConstraint(
            "definition_id",
            "version",
            name="uq_workflow_versions_definition_version",
        ),
        Index(
            "ix_workflow_versions_definition_id",
            "definition_id",
        ),
    )


# ---------------------------------------------------------------------------
# workflow_steps
# ---------------------------------------------------------------------------


class WorkflowStepModel(Base, IdMixin):
    """One row per step within a workflow version.

    Fields whose values reference other step_ids (``next_on_success``,
    ``next_on_failure``, ``branches_json``) are NOT FK-constrained.
    Reason: they reference ``step_id`` on the SAME workflow_version_id,
    and SQLite cannot express a self-referencing FK on a partial key
    without a subquery. Referential integrity for transitions is
    enforced by the domain validator (``domain/workflow/validator.py``)
    at compile time -- which is where the plan requires it (§4.4 rule
    2 "no infinite cycles").

    No timestamps: steps are immutable children of an immutable
    version; the parent's ``created_at`` is the only relevant time.
    """

    __tablename__ = "workflow_steps"

    workflow_version_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("workflow_versions.id", ondelete="CASCADE"),
        nullable=False,
    )

    # The domain-level identifier (e.g. "classify"). Unique within a
    # version. Distinct from the row PK ``id`` above -- see module
    # docstring point 4.
    step_id: Mapped[str] = mapped_column(
        String(120), nullable=False
    )

    # Position in the execution graph. Matches the ordering of the
    # domain tuple ``WorkflowVersion.steps`` exactly, so a plain
    # ``ORDER BY order_index`` reconstructs the tuple.
    order_index: Mapped[int] = mapped_column(
        Integer, nullable=False
    )

    # StepType.value -- string for forward compatibility (adding a
    # new step type in V2 does not require a schema migration).
    type: Mapped[str] = mapped_column(String(30), nullable=False)

    # -- Step body -------------------------------------------------
    inputs_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False, default="{}"
    )
    settings_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False, default="{}"
    )
    # NULL when the step does not declare an output schema (only
    # AI_TASK requires one per the domain validator).
    output_schema_json: Mapped[str | None] = mapped_column(
        JSON_TEXT, nullable=True
    )

    # -- Transitions -----------------------------------------------
    next_on_success: Mapped[str | None] = mapped_column(
        String(120), nullable=True
    )
    next_on_failure: Mapped[str | None] = mapped_column(
        String(120), nullable=True
    )
    # Condition branches as JSON {branch_key: step_id}. Only CONDITION
    # steps populate this; other types leave it as "{}".
    branches_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False, default="{}"
    )

    # -- Execution settings ----------------------------------------
    # Retry policy as JSON. Serialised from RetryPolicy dataclass;
    # never queried by SQL, only loaded whole and reconstructed.
    retry_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False, default="{}"
    )
    timeout_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False
    )

    # Only ACTION steps require this (validator enforces at domain
    # level); other types store NULL.
    permission: Mapped[str | None] = mapped_column(
        String(120), nullable=True
    )

    __table_args__ = (
        UniqueConstraint(
            "workflow_version_id",
            "step_id",
            name="uq_workflow_steps_version_step_id",
        ),
        # The single query the engine runs on every step dispatch:
        # "load all steps for this version in order".
        Index(
            "ix_workflow_steps_version_order",
            "workflow_version_id",
            "order_index",
        ),
    )
