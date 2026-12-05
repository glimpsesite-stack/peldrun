# backend/omweb/automation/application/connections/list.py

"""Use case: list connections with optional filters."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.connector_repo import (
    Connection,
    SqlConnectorRepository,
)


async def list_connections(
    *,
    session: AsyncSession,
    scope_type: str | None = None,
    project_id: str | None = None,
    status: str | None = "active",
) -> list[Connection]:
    """Return connections matching the supplied filters.

    Read-only. The caller is responsible for closing / rolling
    back the session -- no writes are performed, but the read
    still holds a snapshot until the ``async with`` block exits.

    Filters:

        scope_type: ``"global"`` or ``"project"``; ``None``
            returns both. Unknown values are NOT validated here
            -- the repo's WHERE clause simply matches nothing,
            which surfaces as an empty list (a deliberate
            "filter-not-found" semantics, not an error).

        project_id: Restrict to connections scoped to one
            project. Has no effect on rows where
            ``scope_type="global"`` (globals carry no project_id
            by contract -- see ADR/connector_repo validation).

        status: ``"active"`` (default) or ``"disabled"``;
            ``None`` returns both. Soft-deleted rows are always
            excluded (the repo enforces ``deleted_at IS NULL``
            unconditionally for this read path).

    Ordering: ``created_at DESC`` -- newest first. The Phase 11
    UI relies on this for its "recently added" panel.

    Note on pagination: Phase 11.1 returns the full filtered
    set. Cursor pagination lands in a follow-up batch once the
    ``shared/pagination.py`` codec is wired into the list
    endpoints. The frontend is expected to request
    ``?limit=N`` for now; ``limit`` is applied client-side
    from the returned array (acceptable for the small expected
    connection counts -- 10s, not 1000s, per project).
    """
    repo = SqlConnectorRepository(session)
    return await repo.list_connections(
        scope_type=scope_type,
        project_id=project_id,
        status=status,
    )


__all__ = ["list_connections"]
