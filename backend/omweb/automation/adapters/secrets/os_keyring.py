# backend/omweb/automation/adapters/secrets/os_keyring.py

"""Secret store backed by the OS keyring with an encrypted-DB fallback.

Per-write decision:

  1. **keyring** -- if the ``keyring`` package is importable AND
     a usable backend is present (Credential Manager on Windows,
     Keychain on macOS, Secret Service on Linux). The plaintext
     goes to the OS; the DB row carries only
     ``backend="keyring"`` and a ``storage_ref`` like
     ``"peldrun-automation:<connection_id>:<secret_key>"``.

  2. **encrypted_db** -- otherwise. The plaintext is AES-256-GCM
     encrypted (see ``shared/security/crypto.py``) and the DB
     row carries the ciphertext, nonce, and algorithm.

Reads dispatch on the stored ``backend`` column -- the adapter
never tries one and then the other, because a row stored under
``keyring`` and read via ``encrypted_db`` (or vice versa) is a
data-integrity problem, not a "try the other backend" situation.

Fallback is explicit and logged. Silent fallback is the classic
"works on my machine" bug: a developer with a working keyring
sees everything succeed, then CI (or a headless server) fails
with a confusing "keyring not found" on read.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.connector_repo import (
    ConnectionSecret,
    SqlConnectorRepository,
)
from omweb.automation.ports.secret_store import (
    SecretStore,
    SecretStoreError,
)
from omweb.automation.shared.security.crypto import (
    CryptoError,
    decrypt_secret,
    encrypt_secret,
    load_master_key,
)


logger = logging.getLogger(
    "omweb.automation.adapters.secrets.os_keyring"
)


#: Service name used to namespace keyring entries. Kept constant
#: so a future migration between machines keeps looking at the
#: same keys.
KEYRING_SERVICE_NAME: str = "peldrun-automation"


class OsKeyringSecretStore:
    """Store secrets in the OS keyring, falling back to encrypted DB.

    The class is responsible for choosing a backend per write, and
    for honouring whatever backend each row already carries on
    read. That asymmetry is deliberate: the write path can decide
    per call, but once a secret lives in a specific backend, the
    read path MUST use that backend or fail loudly.
    """

    def __init__(
        self,
        *,
        session: AsyncSession,
        master_key: bytes,
        keyring_service: Any | None,
        service_name: str = KEYRING_SERVICE_NAME,
    ) -> None:
        if len(master_key) != 32:
            raise ValueError(
                "master_key must be 32 bytes (AES-256)."
            )
        if not service_name:
            raise ValueError("service_name must be non-empty.")
        self._session = session
        self._master_key = master_key
        self._keyring = keyring_service
        self._service_name = service_name

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    async def set_secret(
        self,
        *,
        connection_id: str,
        secret_key: str,
        plaintext: str,
        project_id: str | None = None,
        now_iso: str,
    ) -> ConnectionSecret:
        if not connection_id or not secret_key:
            raise SecretStoreError(
                "connection_id and secret_key must be non-empty."
            )
        if plaintext is None:
            raise SecretStoreError(
                "plaintext must not be None."
            )

        repo = SqlConnectorRepository(self._session)

        # ------------------------------------------------------------
        # Try keyring first.
        # ------------------------------------------------------------
        if self._keyring is not None:
            ref = self._make_storage_ref(
                connection_id=connection_id,
                secret_key=secret_key,
            )
            try:
                self._keyring.set_password(
                    ref, connection_id, plaintext
                )
            except Exception as exc:
                # Log and fall through to encrypted_db. The operator
                # sees the warning in the log, and the write still
                # succeeds -- which is the right trade-off for a
                # local single-user service that may or may not have
                # a working keyring.
                logger.warning(
                    "secret.keyring_set_failed",
                    extra={
                        "connection_id": connection_id,
                        "secret_key": secret_key,
                        "error": str(exc),
                    },
                )
            else:
                return await repo.set_secret(
                    connection_id=connection_id,
                    secret_key=secret_key,
                    backend="keyring",
                    storage_ref=ref,
                    ciphertext=None,
                    nonce=None,
                    algorithm=None,
                    now_iso=now_iso,
                )

        # ------------------------------------------------------------
        # Encrypted-DB fallback.
        # ------------------------------------------------------------
        try:
            blob = encrypt_secret(
                plaintext,
                key=self._master_key,
                project_id=project_id,
                connection_id=connection_id,
                secret_key=secret_key,
            )
        except CryptoError as exc:
            raise SecretStoreError(
                f"Failed to encrypt secret: {exc}",
                extra={
                    "connection_id": connection_id,
                    "secret_key": secret_key,
                },
            ) from exc

        return await repo.set_secret(
            connection_id=connection_id,
            secret_key=secret_key,
            backend="encrypted_db",
            storage_ref=None,
            ciphertext=blob.ciphertext,
            nonce=blob.nonce,
            algorithm=blob.algorithm,
            now_iso=now_iso,
        )

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    async def get_secret(
        self,
        *,
        connection_id: str,
        secret_key: str,
        project_id: str | None = None,
    ) -> str | None:
        if not connection_id or not secret_key:
            raise SecretStoreError(
                "connection_id and secret_key must be non-empty."
            )

        repo = SqlConnectorRepository(self._session)
        secret = await repo.get_secret(
            connection_id=connection_id,
            secret_key=secret_key,
        )
        if secret is None:
            return None

        if secret.backend == "keyring":
            if self._keyring is None:
                raise SecretStoreError(
                    "Secret is stored in the OS keyring but the "
                    "keyring backend is unavailable in this "
                    "process.",
                    extra={
                        "connection_id": connection_id,
                        "secret_key": secret_key,
                    },
                )
            if not secret.storage_ref:
                raise SecretStoreError(
                    "Keyring-backed secret has no storage_ref.",
                    extra={
                        "connection_id": connection_id,
                        "secret_key": secret_key,
                    },
                )
            try:
                return self._keyring.get_password(
                    secret.storage_ref, connection_id
                )
            except Exception as exc:
                raise SecretStoreError(
                    f"Keyring read failed: {exc}",
                    extra={
                        "connection_id": connection_id,
                        "secret_key": secret_key,
                    },
                ) from exc

        if secret.backend == "encrypted_db":
            if (
                not secret.ciphertext
                or not secret.nonce
                or not secret.algorithm
            ):
                raise SecretStoreError(
                    "Encrypted secret is missing ciphertext / "
                    "nonce / algorithm.",
                    extra={
                        "connection_id": connection_id,
                        "secret_key": secret_key,
                    },
                )
            try:
                return decrypt_secret(
                    secret.ciphertext,
                    key=self._master_key,
                    project_id=project_id,
                    connection_id=connection_id,
                    secret_key=secret_key,
                )
            except CryptoError as exc:
                raise SecretStoreError(
                    f"Failed to decrypt secret: {exc}",
                    extra={
                        "connection_id": connection_id,
                        "secret_key": secret_key,
                    },
                ) from exc

        raise SecretStoreError(
            f"Unknown secret backend {secret.backend!r}.",
            extra={
                "connection_id": connection_id,
                "secret_key": secret_key,
                "backend": secret.backend,
            },
        )

    # ------------------------------------------------------------------
    # Delete
    # ------------------------------------------------------------------

    async def delete_secret(
        self,
        *,
        connection_id: str,
        secret_key: str,
    ) -> bool:
        if not connection_id or not secret_key:
            raise SecretStoreError(
                "connection_id and secret_key must be non-empty."
            )

        repo = SqlConnectorRepository(self._session)
        secret = await repo.get_secret(
            connection_id=connection_id,
            secret_key=secret_key,
        )
        if secret is None:
            return False

        # Best-effort keyring cleanup -- the DB row is what matters
        # for the port's contract. A keyring failure here just means
        # the entry lingers in the OS; the platform no longer reads
        # it, and the next write to the same (connection, key) will
        # overwrite it in-place if the keyring is available again.
        if (
            secret.backend == "keyring"
            and self._keyring is not None
            and secret.storage_ref
        ):
            try:
                self._keyring.delete_password(
                    secret.storage_ref, connection_id
                )
            except Exception as exc:
                logger.warning(
                    "secret.keyring_delete_failed",
                    extra={
                        "connection_id": connection_id,
                        "secret_key": secret_key,
                        "error": str(exc),
                    },
                )

        return await repo.delete_secret(
            connection_id=connection_id,
            secret_key=secret_key,
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _make_storage_ref(
        self, *, connection_id: str, secret_key: str
    ) -> str:
        return (
            f"{self._service_name}:{connection_id}:{secret_key}"
        )


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def build_default_secret_store(
    *,
    session: AsyncSession,
    data_dir: Path | str | None = None,
) -> OsKeyringSecretStore:
    """Construct a ``OsKeyringSecretStore`` with sensible defaults.

    Loads the master key from ``AUTOMATION_MASTER_KEY`` (preferred)
    or ``<data_dir>/secrets/master.key`` (fallback). Tries to
    import the ``keyring`` package; when that fails, the store
    still works -- every write uses ``encrypted_db``.

    Args:
        session: Open ``AsyncSession``. The store uses it for its
            lifetime; callers that create one store per request
            do NOT leak sessions because the store never commits
            (the repository inside commits).
        data_dir: Where ``master.key`` lives when the environment
            variable is unset. Pass ``AutomationPaths.root`` (the
            directory) rather than the file path.

    Returns:
        A ready-to-use ``OsKeyringSecretStore``.
    """
    # Master key: mandatory. ``load_master_key`` raises CryptoError
    # if neither source is available; we let that propagate so
    # bootstrap surfaces the missing config immediately rather
    # than failing on the first secret write.
    master_key = load_master_key(data_dir)

    keyring_service = _try_load_keyring()

    if keyring_service is None:
        logger.warning(
            "secret.keyring_unavailable",
            extra={
                "reason": (
                    "keyring package not installed or no usable "
                    "backend on this OS; all secrets will be "
                    "stored encrypted in the DB."
                )
            },
        )
    else:
        logger.info(
            "secret.keyring_available",
            extra={"service": KEYRING_SERVICE_NAME},
        )

    return OsKeyringSecretStore(
        session=session,
        master_key=master_key,
        keyring_service=keyring_service,
    )


def _try_load_keyring() -> Any | None:
    """Return the ``keyring`` module's default keyring, or None.

    A ``None`` return is not an error -- it is the expected state
    on headless systems without a Secret Service, and on systems
    where the operator has deliberately not installed ``keyring``.
    Every write in that state goes to ``encrypted_db``.
    """
    try:
        import keyring  # type: ignore[import-not-found]
    except ImportError:
        return None

    # ``get_keyring()`` returns a backend even when no actual
    # password store is reachable (it returns a "fail" keyring
    # that raises on every call). We therefore probe with a
    # trivial set/get/delete cycle on a name we always clean up.
    try:
        probe_key = "__peldrun_probe__"
        probe_value = "ok"
        keyring.set_password(
            KEYRING_SERVICE_NAME, probe_key, probe_value
        )
        got = keyring.get_password(
            KEYRING_SERVICE_NAME, probe_key
        )
        try:
            keyring.delete_password(
                KEYRING_SERVICE_NAME, probe_key
            )
        except Exception:
            # Deleting the probe is nice-to-have; a failure
            # leaves one junk entry that the next probe will
            # overwrite.
            pass
        if got != probe_value:
            logger.warning(
                "secret.keyring_probe_mismatch",
                extra={
                    "reason": (
                        "keyring set/get returned "
                        f"{got!r} instead of {probe_value!r}"
                    )
                },
            )
            return None
        return keyring
    except Exception as exc:
        logger.warning(
            "secret.keyring_probe_failed",
            extra={"error": str(exc)},
        )
        return None


__all__ = [
    "KEYRING_SERVICE_NAME",
    "OsKeyringSecretStore",
    "build_default_secret_store",
]
