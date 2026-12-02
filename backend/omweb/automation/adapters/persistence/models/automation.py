# backend/omweb/automation/adapters/persistence/models/automation.py

"""SQLAlchemy models for the Automation bounded context.

Tables:
  * ``automations``          -- one row per automation definition
                                 (global or project-scoped).
  * ``automation_versions``  -- immutable snapshots of the definition
                                 at each version number.

Design notes
------------

1. **JSON columns for nested definition.**

   The nested parts of the definition (triggers, context sources,
   policies, budgets, concurrency, failure policy, retention policy)
   are stored as JSON TEXT columns. Rationale: they are read as
   whole documents by the domain mapper, and the domain layer
   already validates them structurally. Normalising them into seven
   extra tables would add migration churn for no query pattern that
   exists today. If a specific field later needs a targeted SQL
   query (e.g. "list automations with an enabled schedule"), we
   promote it to a dedicated column in a follow-up migration and
   backfill via the mapper.

2. **Denormalised columns vs. snapshot.**

   Both ``automations`` and ``automation_versions.snapshot_json``
   hold definition data. This is intentional:

     * ``automations`` reflects the LATEST definition and is what
       the UI lists and edits.
     * ``automation_versions.snapshot_json`` is the FROZEN record
       that a ``Run`` pins against, per plan section 10 ("a Run must
       remain reproducible against the exact definition that
       existed when it started").

   When a definition is edited, the application layer writes a new
   ``automation_versions`` row (with the incrementing version) AND
   updates ``automations`` in the same unit of work. The two writes
   are always consistent because they commit together.

3. **Foreign keys deferred.**

   ``automations.model_connection_id`` logically references
   ``connections.id``, but that table is owned by the connector
   bounded context and will not exist until Phase 2E batch 4. The
   column is stored as ``UUID_STR`` without a FK constraint for now.
   When the connector module lands, a follow-up migration adds the
   constraint after backfilling. Same reasoning applies to
   ``automations.workflow_version`` -- the workflow context owns
   ``workflow_versions`` and lands in batch 2.

4. **Enum-like string columns.**

   ``scope_type`` and ``status`` hold short string values enforced
   by the domain layer (``domain/automation/status.py``). SQL CHECK
   constraints are deliberately omitted: SQLite cannot alter them
   without a full table rebuild, and the domain already guarantees
   the values. Alembic migrations that need to widen the enum (e.g.
   adding "archived" to status) therefore require no schema change.

5. **Optimistic concurrency.**

   ``RevisionMixin.revision`` carries the version counter for
   UPDATEs. The repository layer (Phase 2G) issues
   ``UPDATE ... WHERE id = ? AND revision = ?`` and raises
   ``ConcurrencyError`` on a zero-row result, then increments the
   counter on success. ``automation_versions`` does NOT include
   RevisionMixin -- version rows are append-only.

6. **Soft delete.**

   ``automations`` includes ``SoftDeleteMixin`` so that "deleting"
   an automation preserves its version history and audit trail. A
   hard delete (when retention policy allows) must first verify that
   no run references the automation; cascading FKs on
   ``automation_versions.automation_id`` handle the child rows.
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
    JSON_TEXT,
    RevisionMixin,
    SoftDeleteMixin,
    TimestampMixin,
    UUID_STR,
)


# ---------------------------------------------------------------------------
# automations
# ---------------------------------------------------------------------------


class AutomationModel(
    Base,
    IdMixin,
    TimestampMixin,
    RevisionMixin,
    SoftDeleteMixin,
):
    """One row per automation definition.

    Column semantics mirror the domain entity ``Automation``. The
    mapper (``mappers/automation.py``, Phase 2E second batch) is the
    only layer allowed to translate between this row and the domain
    object -- no application or domain code touches ``*_json`` columns
    directly.
    """

    __tablename__ = "automations"

    # -- Scope -------------------------------------------------------
    # scope_type: "global" | "project".
    # project_id: NULL for global automations; the owning project UUID
    # otherwise. Enforced by the domain layer, not by a CHECK.
    scope_type: Mapped[str] = mapped_column(
        String(20), nullable=False
    )
    project_id: Mapped[str | None] = mapped_column(
        UUID_STR, nullable=True
    )

    # -- Identity ----------------------------------------------------
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # description mirrors Automation.description (str | None). The
    # domain allows None; the mapper passes it through unchanged.
    # String(2000) is deliberately generous -- the plan treats this
    # as free-form prose, and a stricter limit would force the UI
    # to truncate user intent silently.
    description: Mapped[str | None] = mapped_column(
        String(2000), nullable=True
    )

    # -- Lifecycle ---------------------------------------------------
    # status: "enabled" | "paused" | "disabled".
    status: Mapped[str] = mapped_column(
        String(20), nullable=False
    )

    # -- Active workflow pointer -------------------------------------
    # Points at a specific version number in workflow_versions. FK
    # deferred to Phase 2E batch 2 (workflow context).
    workflow_version: Mapped[int] = mapped_column(
        Integer, nullable=False
    )

    # -- Default model -----------------------------------------------
    model_provider_id: Mapped[str] = mapped_column(
        String(100), nullable=False
    )
    model_model_id: Mapped[str] = mapped_column(
        String(200), nullable=False
    )
    # FK to connections.id is added in Phase 2E batch 4 (connector
    # context). For now the value is an opaque UUID string or NULL.
    model_connection_id: Mapped[str | None] = mapped_column(
        UUID_STR, nullable=True
    )

    # -- Nested definition as JSON -----------------------------------
    # The mapper owns (de)serialisation. Defaults match the "empty
    # valid definition" shape used by the API layer when creating a
    # fresh automation; they are NOT NULL so that every row can be
    # read by the mapper without defensive branches.
    triggers_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False, default="[]"
    )
    context_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False, default="{}"
    )
    policies_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False, default="{}"
    )
    budgets_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False, default="{}"
    )
    concurrency_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False, default="{}"
    )
    failure_policy_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False, default="{}"
    )
    retention_policy_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False, default="{}"
    )

    __table_args__ = (
        # "list project automations" -- the hottest read path.
        Index(
            "ix_automations_scope_project",
            "scope_type",
            "project_id",
        ),
        # "list enabled/paused/disabled automations" -- admin panel.
        Index("ix_automations_status", "status"),
    )


# ---------------------------------------------------------------------------
# automation_versions
# ---------------------------------------------------------------------------


class AutomationVersionModel(Base, IdMixin, TimestampMixin):
    """Immutable snapshot of an automation definition at one version.

    A new row is INSERTed -- never UPDATEd -- every time the
    definition changes. The pair ``(automation_id, version)`` is
    unique. Runs pin against a specific ``version`` so that editing
    the automation later cannot retroactively change what a past run
    executed.

    No ``RevisionMixin``: version rows are append-only. No
    ``SoftDeleteMixin``: they are removed only via cascade when the
    parent automation is hard-deleted, or via an explicit retention
    sweep.
    """

    __tablename__ = "automation_versions"

    automation_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("automations.id", ondelete="CASCADE"),
        nullable=False,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)

    # Actor that produced this version (user id, "system", etc.).
    # Required by domain validation (AutomationVersion.__post_init__
    # rejects empty). The mapper's roundtrip test fails LOUDLY if
    # this column is omitted from the model -- see
    # tests/unit/test_mappers_roundtrip.py::TestAutomationVersionMapper.
    # String(200) matches workflow_versions.created_by so the two
    # snapshot tables expose the same actor namespace.
    created_by: Mapped[str] = mapped_column(
        String(200), nullable=False
    )

    # The COMPLETE definition at snapshot time, serialised as JSON.
    # Includes every field denormalised on `automations` PLUS the
    # nested JSON blobs, so a reader never has to join back to
    # `automations` to reconstruct the definition. The mapper is the
    # single owner of this shape.
    snapshot_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False
    )

    __table_args__ = (
        # Enforces the "one row per (automation, version)" invariant
        # explicitly. Naming is provided so Alembic's autogenerate
        # does not fall back to the abbreviated convention-derived
        # name (`uq_automation_versions_automation_id`, which would
        # be misleading -- the constraint covers two columns).
        UniqueConstraint(
            "automation_id",
            "version",
            name="uq_automation_versions_automation_version",
        ),
        # "load all versions for automation X in order" -- used by
        # the diff view and by the run-resume path that needs the
        # snapshot the run was pinned against.
        Index(
            "ix_automation_versions_automation_id",
            "automation_id",
        ),
    )
