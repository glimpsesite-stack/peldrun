# backend/omweb/automation/adapters/persistence/models/execution.py

"""SQLAlchemy models for the Execution bounded context.

Tables:
  * ``runs``      -- one row per Run attempt.
  * ``run_steps`` -- one row per StepRun (a step attempt within a run).

Design notes
------------

1. **No RevisionMixin on runs.**

   The Run domain entity has no ``revision`` field, and Run lifecycle
   is owned by the queue (single-writer via lease). Adding a revision
   column that no code reads would be dead weight and would create an
   illusion of optimistic concurrency where none exists. If a future
   phase needs multi-writer safety on runs, add RevisionMixin in a
   follow-up migration AND add the revision field to the domain
   entity -- both changes together, not one.

2. **No SoftDeleteMixin on runs.**

   Runs are purged by retention policy, not soft-deleted. A
   soft-deleted run would still occupy the idempotency_key UNIQUE
   slot and still count against token budgets unless every query is
   modified to filter ``deleted_at IS NULL``. That complexity is not
   justified -- when retention expires a run, the row is deleted
   outright (cascading to run_steps).

3. **automation_id is RESTRICT, not CASCADE.**

   Hard-deleting an automation MUST NOT silently orphan historical
   runs. The retention sweep is required to purge runs BEFORE
   deleting the automation row. RESTRICT makes that ordering
   enforceable by the DB itself, not by hope.

4. **run_id is CASCADE.**

   Deleting a run (retention policy) MUST cascade to its run_steps.
   Orphaned step rows would leak forever otherwise and would
   violate the "step rows are children of the run" invariant that
   the mapper relies on.

5. **idempotency_key is UNIQUE per table.**

   Both ``runs`` and ``run_steps`` enforce global uniqueness on
   ``idempotency_key``. This is the DB-level guarantee that the
   idempotency-key derivation logic actually prevents duplicates.
   If the derivation ever returns a key that collides with an
   existing row, INSERT fails loudly -- which is the correct
   behavior. A silent UPDATE-on-conflict would mask the bug.

6. **context_references stored as JSON, not a separate table.**

   The StepRun domain entity carries ``context_references:
   tuple[dict, ...]`` inline. Persisting it as JSON on the
   run_steps row keeps the mapper 1:1 and makes round-trip tests
   trivial. The plan's ``run_context_refs`` table is deferred to
   Phase 7 (Context Resolver) where "which chunks did this run
   retrieve?" becomes a real query. At that point, a migration
   will: (a) add the refs table, (b) backfill from this JSON
   column, (c) update the mapper to load refs from the table. Until
   then, no table is created that nothing queries.

7. **workflow_version is an int, not an FK.**

   The Run pins a version NUMBER, not a version row ID. To resolve
   the actual workflow at execution time, the worker does:
       run.automation_id
         -> workflow_definitions (UNIQUE on automation_id)
         -> workflow_definitions.id + run.workflow_version
         -> workflow_versions row
   This is a two-hop lookup but it matches the domain exactly and
   survives workflow version rows being pruned by retention. An FK
   on ``workflow_version`` (composite with definition) would create
   a RESTRICT that blocks version pruning unnecessarily.
"""

from __future__ import annotations

from sqlalchemy import (
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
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
# runs
# ---------------------------------------------------------------------------


class RunModel(Base, IdMixin, TimestampMixin):
    """One row per Run attempt.

    Column semantics mirror ``domain/execution/run.py::Run``. The
    mapper (``adapters/persistence/mappers/run_mapper.py``) is the
    only layer allowed to translate between this row and the domain
    object.
    """

    __tablename__ = "runs"

    # -- Ownership ---------------------------------------------------
    # RESTRICT (not CASCADE): hard-deleting an automation must NOT
    # silently take its run history with it. Retention policy is
    # required to purge runs first.
    automation_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("automations.id", ondelete="RESTRICT"),
        nullable=False,
    )

    # Denormalised from automations.scope.project_id at insert time.
    # Stored here so list queries scoped to a project do not need a
    # JOIN to automations (the runs table is much larger). If the
    # automation's scope ever changes (rare; a plan-level operation
    # not supported in Phase 3), the runs retain the scope they were
    # executed under -- which is what audit expects.
    project_id: Mapped[str | None] = mapped_column(
        UUID_STR, nullable=True
    )

    # -- Workflow pin ------------------------------------------------
    # Number only -- see module docstring point 7.
    workflow_version: Mapped[int] = mapped_column(
        Integer, nullable=False
    )

    # -- Lifecycle ---------------------------------------------------
    # RunStatus.value -- string for forward compatibility.
    status: Mapped[str] = mapped_column(
        String(30), nullable=False
    )

    # "manual" | "schedule" | "event" | "condition"
    trigger_kind: Mapped[str] = mapped_column(
        String(20), nullable=False
    )

    # Nullable: manual and some scheduled runs have no source event.
    # FK to inbox_events is deferred to Phase 2E batch 4 (event
    # context); the column stores the UUID either way.
    trigger_event_id: Mapped[str | None] = mapped_column(
        UUID_STR, nullable=True
    )

    # Only set when trigger_kind == "schedule". Stores the ORIGINAL
    # scheduled fire time (not "now" at execution) -- critical for
    # misfire idempotency (plan section 5.3).
    scheduled_for: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )

    # -- Idempotency -------------------------------------------------
    # Globally unique. See module docstring point 5.
    idempotency_key: Mapped[str] = mapped_column(
        String(128), nullable=False
    )

    # -- Payloads ----------------------------------------------------
    input_payload_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False, default="{}"
    )
    output_payload_json: Mapped[str | None] = mapped_column(
        JSON_TEXT, nullable=True
    )
    error_json: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )

    # -- Timing ------------------------------------------------------
    started_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )
    finished_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )

    __table_args__ = (
        # Idempotency: at most one run per idempotency key.
        Index(
            "ix_runs_idempotency_key",
            "idempotency_key",
            unique=True,
        ),
        # "List runs for automation X, newest first, filter by status".
        Index(
            "ix_runs_automation_status_created",
            "automation_id",
            "status",
            "created_at",
        ),
        # "List runs for project X" -- project-scoped UI.
        Index(
            "ix_runs_project_created",
            "project_id",
            "created_at",
        ),
        # "Which runs came from this event?" -- trigger introspection.
        Index(
            "ix_runs_trigger_event",
            "trigger_event_id",
        ),
    )


# ---------------------------------------------------------------------------
# run_steps
# ---------------------------------------------------------------------------


class RunStepModel(Base, IdMixin, TimestampMixin):
    """One row per StepRun -- a step attempt within a run.

    Column semantics mirror ``domain/execution/step_run.py::StepRun``.
    Each (run_id, step_id, attempt) triple produces exactly one row;
    retries increment ``attempt`` and produce a NEW row rather than
    mutating the existing one. The (run_id, step_id, attempt) UNIQUE
    constraint below is what enforces that invariant at the DB level.
    """

    __tablename__ = "run_steps"

    # CASCADE: step rows are children of a run and follow it into
    # deletion (see module docstring point 4).
    run_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("runs.id", ondelete="CASCADE"),
        nullable=False,
    )

    # The logical step identifier within the workflow version.
    # String(120) matches workflow_steps.step_id -- transitions
    # reference this value, not a row PK.
    step_id: Mapped[str] = mapped_column(
        String(120), nullable=False
    )

    # 1-indexed attempt number (retries increment this).
    attempt: Mapped[int] = mapped_column(
        Integer, nullable=False
    )

    # StepRunStatus.value -- "pending" | "running" | "waiting" |
    # "succeeded" | "failed" | "skipped".
    status: Mapped[str] = mapped_column(
        String(30), nullable=False
    )

    # Globally unique. See module docstring point 5.
    idempotency_key: Mapped[str] = mapped_column(
        String(128), nullable=False
    )

    # -- Payloads ----------------------------------------------------
    input_payload_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False, default="{}"
    )
    output_payload_json: Mapped[str | None] = mapped_column(
        JSON_TEXT, nullable=True
    )
    error_json: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )

    # -- Timing ------------------------------------------------------
    started_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )
    finished_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )
    # Wall-clock duration in ms, set by the domain's with_status()
    # when transitioning to a terminal state and started_at exists.
    duration_ms: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )

    # -- Optional per-step accounting -------------------------------
    token_usage_json: Mapped[str | None] = mapped_column(
        JSON_TEXT, nullable=True
    )
    # See module docstring point 6 -- JSON now, normalised table in
    # Phase 7 if needed.
    context_references_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False, default="[]"
    )

    __table_args__ = (
        # One row per (run, step, attempt). This is the DB-level
        # guarantee that retrying a step never silently overwrites
        # a previous attempt's history.
        Index(
            "uq_run_steps_run_step_attempt",
            "run_id",
            "step_id",
            "attempt",
            unique=True,
        ),
        # Idempotency key must be unique -- see module docstring
        # point 5.
        Index(
            "ix_run_steps_idempotency_key",
            "idempotency_key",
            unique=True,
        ),
        # "Load all step runs for a run in attempt order" -- the
        # recovery path and the UI both need this.
        Index(
            "ix_run_steps_run_status",
            "run_id",
            "status",
        ),
    )
