# backend/omweb/automation/application/connections/create.py

"""Use case: create a new ``connections`` row."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.connector_repo import (
    Connection,
    SqlConnectorRepository,
)


async def create_connection(
    *,
    session: AsyncSession,
    package_id: str,
    scope_type: str,
    project_id: str | None,
    name: str,
    config: dict[str, Any],
    rate_limit: dict[str, Any] | None,
    now_iso: str,
) -> Connection:
    """Validate input, persist a new connection row, return its DTO.

    Responsibilities:

      * Delegate validation and persistence to
        ``SqlConnectorRepository.add_connection`` -- the single
        source of truth for the connection shape. Every rule
        (``scope_type`` values, ``project_id`` requirement, FK
        to an ``active`` package) is enforced there, so this
        use case stays a thin orchestration layer.

      * Do NOT commit. The caller owns the transaction boundary
        (see HANDOFF §7.1: ``SqlConnectorRepository`` uses
        ``flush`` only; the wrapping session commits).

    Args:
        session: Open ``AsyncSession`` bound to the caller's
            transaction. The caller MUST ``commit`` or
            ``rollback`` before the ``async with`` block exits,
            or the insert is silently discarded.
        package_id: FK into ``connector_packages``. The repo
            rejects it when the package does not exist or is
            not ``active``.
        scope_type: ``"global"`` or ``"project"``. Any other
            value raises ``ValidationError``.
        project_id: Required when ``scope_type="project"``,
            must be ``None`` when ``scope_type="global"``.
        name: Non-empty human-readable label.
        config: Channel-specific configuration. Persisted as
            canonical JSON (``sort_keys=True``,
            ``ensure_ascii=False``). Not interpreted here.
        rate_limit: Optional dict. ``None`` is stored as ``{}``.
        now_iso: ISO-8601 UTC timestamp for ``created_at`` and
            ``updated_at``.

    Returns:
        The persisted ``Connection`` DTO (revision=1,
        status="active", health="unknown").

    Raises:
        ValidationError: bad input, missing package, or package
            is not active.
        ConcurrencyError: (unlikely for connections, but
            propagated) if the package_id collides during the
            insert; not expected in practice.
    """
    repo = SqlConnectorRepository(session)
    return await repo.add_connection(
        package_id=package_id,
        scope_type=scope_type,
        project_id=project_id,
        name=name,
        config=config,
        rate_limit=rate_limit,
        now_iso=now_iso,
    )


__all__ = ["create_connection"]
