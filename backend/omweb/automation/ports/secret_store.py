# backend/omweb/automation/ports/secret_store.py

"""Port: read/write secrets for connections.

A "secret" is a value the connector needs at runtime (bot token,
IMAP password, OAuth client secret, ...) but that the rest of the
platform must never see. The port abstracts *where* the secret is
stored:

  * ``keyring``      -- the OS keyring (Windows Credential Manager,
                        macOS Keychain, Linux Secret Service). The
                        plaintext is stored in the OS, and the DB
                        holds only a reference.
  * ``encrypted_db`` -- AES-256-GCM ciphertext stored in
                        ``connection_secrets``. The key lives in
                        ``shared/security/crypto.load_master_key``.

Both backends live behind one port so callers (the connections
API and the channel adapters) never have to know which one is
active. The concrete implementation
(``adapters/secrets/os_keyring.py``) chooses per write: prefer
the OS keyring when available, fall back to encrypted_db
otherwise. Reads dispatch on the stored ``backend`` field.

Contract points every implementation MUST honor:

1. **Plaintext never touches the DB row.** For the keyring
   backend, only ``storage_ref`` is stored. For the encrypted_db
   backend, only ``ciphertext`` / ``nonce`` / ``algorithm``. The
   full plaintext is only ever produced by ``get_secret``.

2. **AAD binds ciphertext to its row.** ``encrypted_db`` secrets
   are encrypted with AAD = ``f"{project_id or 'global'}|{connection_id}|{secret_key}"``
   so copying the ciphertext column to another row fails
   authentication instead of decrypting silently. Implementations
   must use ``shared/security/crypto.encrypt_secret`` /
   ``decrypt_secret`` for this.

3. **Idempotent writes.** Re-setting the same secret is fine --
   it overwrites in place. The port does not enforce "set once."

4. **Delete is best-effort on the storage side, exhaustive on
   the DB side.** If the keyring is unavailable, ``delete_secret``
   still removes the DB row. The plaintext (if it ever existed in
   the OS keyring) is the OS's responsibility to garbage-collect;
   the DB row is ours.

5. **Fail loudly on backend mismatch.** If a row says
   ``backend="keyring"`` and the keyring is unavailable at read
   time, raise ``SecretStoreError``. Do NOT silently fall back to
   ``encrypted_db`` -- that would produce a wrong "success" when
   the real problem is a broken environment.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omweb.automation.adapters.persistence.repositories.connector_repo import (
    ConnectionSecret,
)


class SecretStoreError(Exception):
    """Raised when a secret operation fails for a reason the
    caller cannot ignore (missing backend, authentication failure,
    corrupted ciphertext)."""

    def __init__(self, message: str, *, extra: dict | None = None):
        super().__init__(message)
        self.extra = extra or {}


@runtime_checkable
class SecretStore(Protocol):
    """Read/write/delete one secret at a time."""

    async def set_secret(
        self,
        *,
        connection_id: str,
        secret_key: str,
        plaintext: str,
        project_id: str | None = None,
        now_iso: str,
    ) -> ConnectionSecret:
        """Persist ``plaintext`` under ``(connection_id, secret_key)``.

        Returns the ``ConnectionSecret`` DTO with the storage
        metadata filled in (``backend`` and either ``storage_ref``
        for keyring or ``ciphertext`` / ``nonce`` / ``algorithm``
        for encrypted_db).

        Raises:
            SecretStoreError: neither backend could accept the
                value (e.g. keyring is broken AND the master key
                could not be loaded).
        """
        ...

    async def get_secret(
        self,
        *,
        connection_id: str,
        secret_key: str,
        project_id: str | None = None,
    ) -> str | None:
        """Return the plaintext secret, or ``None`` if absent.

        Raises:
            SecretStoreError: the row exists but cannot be
                decrypted (wrong master key, AAD mismatch,
                corrupted row), or a keyring-backed row was
                requested while the keyring is unavailable.
        """
        ...

    async def delete_secret(
        self,
        *,
        connection_id: str,
        secret_key: str,
    ) -> bool:
        """Remove the DB row and, when present, the OS keyring entry.

        Returns ``True`` when a row was removed, ``False`` when
        nothing matched.
        """
        ...


__all__ = [
    "SecretStore",
    "SecretStoreError",
]
