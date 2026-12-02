# backend/omweb/automation/ports/automation_repository.py

"""Protocol for the Automation repository.

The repository is the only way the application layer touches
persistence. Adapters (``adapters/persistence/repositories/``) provide
concrete implementations against SQLite via SQLAlchemy; tests may
substitute in-memory fakes.

Contract points that every implementation MUST honor:

1. **Optimistic concurrency.** ``update`` and ``soft_delete`` take an
   ``expected_revision``. Implementations MUST issue an UPDATE with
   ``WHERE id = ? AND revision = ?`` (or equivalent). A zero-row
   result MUST raise ``ConcurrencyError`` -- it is never acceptable
   to silently succeed when the caller's view was stale.

2. **Soft-delete filtering.** ``get`` returns ``None`` for
   soft-deleted rows by default (matching the UI's expectation that
   deleted automations are invisible). Pass ``include_deleted=True``
   only in administrative or historical views.

3. **Insert-only for versions.** ``add_version`` never updates an
   existing version row. If the (automation_id, version) pair already
   exists, the DB UNIQUE constraint raises, and the implementation
   translates that into a domain-level error.

4. **Transaction boundaries.** Every method is self-contained: the
   caller is not required to manage a transaction. Implementations
   commit before returning. This makes the repository safe to call
   from background workers that have no request-scoped transaction
   to piggyback on.

5. **Scope discipline.** Read methods return exactly what their
   docstring says -- ``list_global`` never returns project automations
   and ``list_for_project`` never returns global ones. A future
   "combined view" must be an explicit method, not a silent widening
   of the two existing ones.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omweb.automation.domain.automation.entity import Automation
from omweb.automation.domain.automation.status import AutomationStatus


# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------


@runtime_checkable
class AutomationRepository(Protocol):
    """Persistence port for the Automation aggregate.

    Implementations MUST be safe to call concurrently from multiple
    asyncio tasks. SQLite enforces a single writer at a time; the
    repository serialises writes through the session's transaction
    model, and reads may proceed in parallel under WAL mode.
    """

    # -- Reads ----------------------------------------------------

    async def get(
        self,
        automation_id: str,
        *,
        include_deleted: bool = False,
    ) -> Automation | None:
        """Return the automation by ID, or None if absent or deleted.

        Raises:
            ValueError: if ``automation_id`` is empty. This is a
                programming error (a caller passed a bad ID), not a
                "not found" case, so it must not be conflated with
                the None return.
        """
        ...

    async def list_global(
        self,
        *,
        status: AutomationStatus | None = None,
        include_deleted: bool = False,
        limit: int = 50,
    ) -> list[Automation]:
        """Return global-scoped automations, newest first.

        Args:
            status: Optional filter. If provided, only automations
                with the given status are returned.
            include_deleted: If True, soft-deleted rows are included.
            limit: Maximum number of rows. Implementations MUST
                enforce a hard cap (e.g. 200) even if the caller
                requests more, to prevent accidental full-table scans.
        """
        ...

    async def list_for_project(
        self,
        project_id: str,
        *,
        status: AutomationStatus | None = None,
        include_deleted: bool = False,
        limit: int = 50,
    ) -> list[Automation]:
        """Return project-scoped automations for the given project.

        The ``project_id`` MUST match the automation's scope exactly;
        a global automation is NEVER returned from this method. This
        is the boundary that keeps project isolation honest.
        """
        ...

    # -- Writes ---------------------------------------------------

    async def add(self, automation: Automation) -> None:
        """Insert a new automation.

        Raises:
            ConcurrencyError: if a row with the same ``id`` already
                exists (rare -- ids are UUIDv7 -- but possible if a
                caller retries a partially-committed operation).
        """
        ...

    async def update(
        self,
        automation: Automation,
        *,
        expected_revision: int,
    ) -> None:
        """Update an existing automation under optimistic concurrency.

        The caller MUST pass the revision the entity was loaded with
        (``automation.revision - 1`` after an ``with_*`` transition).
        Implementations issue ``UPDATE ... WHERE id = ? AND revision
        = ?`` and check the affected row count.

        Raises:
            ConcurrencyError: if zero rows were updated. This means
                either (a) the row disappeared between load and
                update, or (b) another writer bumped the revision
                first. The caller should re-load and retry, not
                swallow the error.
        """
        ...

    async def soft_delete(
        self,
        automation_id: str,
        *,
        expected_revision: int,
        now_iso: str,
    ) -> None:
        """Mark the automation as soft-deleted.

        The ``deleted_at`` column is set to ``now_iso``. The
        ``revision`` is incremented by one in the same UPDATE so that
        optimistic concurrency stays consistent. The caller passes
        the pre-delete revision as ``expected_revision``.

        Raises:
            ConcurrencyError: on stale revision or missing row.
        """
        ...
