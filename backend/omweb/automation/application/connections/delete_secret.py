# backend/omweb/automation/application/connections/delete_secret.py

"""Use case: delete one secret for a connection.

Deletion is best-effort on the OS keyring side and exhaustive
on the DB side: a row that says ``backend='keyring'`` has its
DB row removed even if the keyring delete fails (the entry may
linger in Credential Manager, but the platform no longer reads
it, so the practical security state is "gone"). See
``SecretStore.delete_secret`` for the full contract.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.connector_repo import (
    SqlConnectorRepository,
)
from omweb.automation.ports.secret_store import (
    SecretStore,
    SecretStoreError,
)
from omweb.automation.shared.errors import (
    NotFoundError,
    ValidationError,
)
from omweb.automation.shared.logging import get_logger


logger = get_logger(__name__)


async def delete_connection_secret(
    *,
    session: AsyncSession,
    store: SecretStore,
    connection_id: str,
    secret_key: str,
) -> bool:
    """Remove ``(connection_id, secret_key)`` from the store.

    Returns:
        ``True`` when a row existed and was removed; ``False``
        when nothing matched. Idempotent: a second call for the
        same key returns ``False`` and succeeds.

    Raises:
        ValidationError: empty inputs.
        NotFoundError: the connection itself does not exist.
        SecretStoreError: the store cannot reach the keyring /
            cannot read the row for a keyring-backed secret.
    """
    if not connection_id or not connection_id.strip():
        raise ValidationError("connection_id must be non-empty.")
    if not secret_key or not secret_key.strip():
        raise ValidationError("secret_key must be non-empty.")

    repo = SqlConnectorRepository(session)
    connection = await repo.get_connection(connection_id)
    if connection is None:
        raise NotFoundError(
            f"Connection {connection_id!r} not found.",
            extra={"connection_id": connection_id},
        )

    try:
        removed = await store.delete_secret(
            connection_id=connection_id,
            secret_key=secret_key.strip(),
        )
    except SecretStoreError:
        logger.exception(
            "connection_secrets.delete_failed",
            extra={
                "connection_id": connection_id,
                "secret_key": secret_key,
            },
        )
        raise

    logger.info(
        "connection_secrets.delete",
        extra={
            "connection_id": connection_id,
            "secret_key": secret_key.strip(),
            "removed": removed,
        },
    )
    return removed


__all__ = ["delete_connection_secret"]
