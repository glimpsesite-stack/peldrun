# backend/omweb/automation/application/connections/set_secret.py

"""Use case: set one secret for an existing connection.

A "secret" is any value the channel adapter needs at runtime
(bot token, IMAP password, OAuth client secret) but that must
never land in ``connections.config_json``. The store encrypts it
via ``SecretStore`` and returns only metadata.

Design notes
------------

1. **Connection must exist before we touch secrets.**

   Orphaned secrets are a bug magnet: an operator fixes a typo
   in the connection name, deletes and re-creates the
   connection, and finds the old secrets silently attached to a
   stale row. Requiring the connection to exist first prevents
   that.

2. **project_id comes from the connection, not the caller.**

   The AAD that binds the ciphertext to its row is
   ``(project_id | global, connection_id, secret_key)``. Taking
   ``project_id`` from the caller opens a subtle attack: a
   project-scoped connection could be given a secret encrypted
   with a different project's AAD, then decrypted under the
   real scope. The connection row is authoritative; use it.

3. **Idempotent by construction.**

   ``SecretStore.set_secret`` upserts on
   ``(connection_id, secret_key)``. Two calls with different
   plaintext both succeed, the second overwriting the first.
   This matches operator expectations -- "update the token"
   should not require a delete first.

4. **No plaintext in the response.**

   The returned DTO carries storage metadata
   (``backend``, ``algorithm``) but never ``ciphertext``,
   ``nonce``, or ``plaintext``.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.connector_repo import (
    ConnectionSecret,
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


async def set_connection_secret(
    *,
    session: AsyncSession,
    store: SecretStore,
    connection_id: str,
    secret_key: str,
    plaintext: str,
    now_iso: str,
) -> ConnectionSecret:
    """Encrypt ``plaintext`` under ``(connection_id, secret_key)``.

    Args:
        session: Open ``AsyncSession``. The caller commits.
        store: A configured ``SecretStore`` (keyring or
            encrypted-DB backend -- the store decides per write).
        connection_id: Existing connection row.
        secret_key: Logical secret name (e.g. ``"bot_token"``).
            Must match the key the manifest's ``secret: true``
            field uses -- a mismatch means the channel adapter
            will not find the secret at runtime.
        plaintext: The raw secret value.
        now_iso: ISO 8601 UTC timestamp.

    Returns:
        The ``ConnectionSecret`` DTO with storage metadata.

    Raises:
        ValidationError: empty inputs.
        NotFoundError: connection_id does not exist.
        SecretStoreError: encryption failed or neither backend
            is available.
    """
    if not connection_id or not connection_id.strip():
        raise ValidationError("connection_id must be non-empty.")
    if not secret_key or not secret_key.strip():
        raise ValidationError("secret_key must be non-empty.")
    if plaintext is None:
        raise ValidationError("plaintext must not be None.")

    repo = SqlConnectorRepository(session)
    connection = await repo.get_connection(connection_id)
    if connection is None:
        raise NotFoundError(
            f"Connection {connection_id!r} not found.",
            extra={"connection_id": connection_id},
        )

    # Project_id for AAD comes from the connection itself --
    # global connections have no project_id (the store maps that
    # to ``"global"`` in the AAD).
    project_id = (
        connection.project_id
        if connection.scope_type == "project"
        else None
    )

    try:
        secret = await store.set_secret(
            connection_id=connection_id,
            secret_key=secret_key.strip(),
            plaintext=plaintext,
            project_id=project_id,
            now_iso=now_iso,
        )
    except SecretStoreError:
        # Propagate with a log line so operations can see the
        # store backend failing without grepping the traceback.
        logger.exception(
            "connection_secrets.set_failed",
            extra={
                "connection_id": connection_id,
                "secret_key": secret_key,
            },
        )
        raise

    logger.info(
        "connection_secrets.set",
        extra={
            "connection_id": connection_id,
            "secret_key": secret_key.strip(),
            "backend": secret.backend,
        },
    )
    return secret


__all__ = ["set_connection_secret"]
