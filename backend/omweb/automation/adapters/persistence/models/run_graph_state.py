# backend/omweb/automation/adapters/persistence/models/run_graph_state.py

"""SQLAlchemy model for durable graph run state.

``run_graph_states`` stores the complete ``GraphRunState`` of a run
as an opaque JSON blob. The runtime treats this table as a
write-through checkpoint: every node transition updates the row so
that a worker crash mid-run can be recovered by re-loading the state
and resuming the executor loop (ADR-005).

Design rules (ADR-005, Blueprint §12.2, §18.2):
  * One row per run. Uniqueness on ``run_id``.
  * ``state_json`` is fully opaque to the runtime — only the
    ``GraphStateStore`` adapter (de)serializes it. This keeps the
    SQL shape stable as ``GraphRunState`` evolves.
  * ``lifecycle`` is denormalized as a plain string so monitoring
    queries ("how many runs are RUNNING right now?") do not need
    to parse JSON.
  * ``graph_id`` pins the exact ``WorkflowGraph`` this state belongs
    to. On recovery, the executor MUST verify it matches the graph
    loaded for the run — otherwise the state is corrupt and the run
    must be failed explicitly rather than silently resumed.
  * Cascade delete with the run: state is a child of the run.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from sqlalchemy import (
    ForeignKey,
    Index,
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


class RunGraphStateModel(Base, IdMixin, TimestampMixin):
    """One row per graph run — the durable checkpoint.

    Column semantics:
        run_id: Owning run. UNIQUE — one state per run. CASCADE
            delete follows the run into retention cleanup.
        graph_id: Id of the ``WorkflowGraph`` this state belongs to.
            Used as a sanity check on recovery.
        lifecycle: Denormalized ``RunLifecycle`` value for querying.
            Also present inside ``state_json`` — kept in sync by
            the repository.
        state_json: Full serialized ``GraphRunState``. Opaque to
            SQL. Never queried by anything except the state store.
    """

    __tablename__ = "run_graph_states"

    run_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("runs.id", ondelete="CASCADE"),
        nullable=False,
    )

    graph_id: Mapped[str] = mapped_column(
        UUID_STR, nullable=False
    )

    lifecycle: Mapped[str] = mapped_column(
        String(30), nullable=False
    )

    state_json: Mapped[str] = mapped_column(
        JSON_TEXT, nullable=False, default="{}"
    )

    __table_args__ = (
        UniqueConstraint(
            "run_id",
            name="uq_run_graph_states_run_id",
        ),
        # "Show me all running/stalled runs" — monitoring query.
        Index(
            "ix_run_graph_states_lifecycle",
            "lifecycle",
            "updated_at",
        ),
    )


__all__ = ["RunGraphStateModel"]
