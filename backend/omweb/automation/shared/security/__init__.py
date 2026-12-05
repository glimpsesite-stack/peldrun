# backend/omweb/automation/shared/security/__init__.py

"""Security primitives shared across the automation service.

Only pure-computational helpers live here. Anything that touches
the filesystem, the OS keyring, or the network is in
``adapters/secrets/`` -- keeping this package side-effect-free
means tests can import it without touching the operator's
machine.
"""

from omweb.automation.shared.security.crypto import (
    FORMAT_VERSION,
    MASTER_KEY_ENV,
    CryptoError,
    EncryptedBlob,
    decrypt_secret,
    encrypt_secret,
    generate_master_key,
    load_master_key,
)


__all__ = [
    "FORMAT_VERSION",
    "MASTER_KEY_ENV",
    "CryptoError",
    "EncryptedBlob",
    "decrypt_secret",
    "encrypt_secret",
    "generate_master_key",
    "load_master_key",
]
