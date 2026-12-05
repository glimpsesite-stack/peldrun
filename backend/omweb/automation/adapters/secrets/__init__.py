# backend/omweb/automation/adapters/secrets/__init__.py

"""Concrete secret-store adapters.

Exports the class that implements ``ports/secret_store.SecretStore``
and a factory (``build_default_secret_store``) that decides
between the keyring backend and the encrypted-DB backend based on
the environment.
"""

from omweb.automation.adapters.secrets.os_keyring import (
    OsKeyringSecretStore,
    build_default_secret_store,
)
from omweb.automation.ports.secret_store import (
    SecretStore,
    SecretStoreError,
)


__all__ = [
    "OsKeyringSecretStore",
    "SecretStore",
    "SecretStoreError",
    "build_default_secret_store",
]
