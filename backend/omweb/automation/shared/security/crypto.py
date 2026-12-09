# backend/omweb/automation/shared/security/crypto.py

"""AES-256-GCM authenticated encryption for secrets at rest.

The automation service stores secrets in one of two backends:

  * ``keyring``      -- the OS keyring holds the plaintext; the DB
                        stores only a reference. Nothing to encrypt
                        here.
  * ``encrypted_db`` -- the ciphertext lives in
                        ``connection_secrets.ciphertext``. This
                        module is the ONLY producer or consumer of
                        that ciphertext.

Design notes
------------

1. **AES-256-GCM, never AES-CBC.** GCM authenticates the
   ciphertext, so a tampered row fails loudly on decrypt instead
   of returning garbage. The tag is appended to the ciphertext
   (``nonce || ciphertext || tag``), which is what most AES-GCM
   APIs return.

2. **Per-row nonce, never reused.** A 96-bit random nonce drawn
   from ``secrets.token_bytes(12)``. Reusing a nonce under the
   same key is catastrophic for GCM; the 2^32 birthday bound on
   random 96-bit nonces is far beyond any plausible number of
   secret rotations in this service.

3. **AAD binds the ciphertext to its row.**
   ``Additional Authenticated Data`` is
   ``f"{project_id or 'global'}|{connection_id}|{secret_key}"``.
   Copying a ciphertext from one row to another (or from one
   project to another) fails authentication because the AAD no
   longer matches.

4. **Format is versioned.** Every ciphertext starts with
   ``v1:`` so a future key rotation can decrypt old rows with
   the old key and re-encrypt under the new one without
   ambiguity. ``cryptography.fernet``-style multi-key handling
   is overkill for a single local operator -- the version
   prefix is enough.

5. **Master key never lives in the DB.** ``load_master_key()``
   reads from ``AUTOMATION_MASTER_KEY`` (base64url-encoded 32
   bytes) or falls back to a file under
   ``<data_dir>/secrets/master.key`` created on first use with
   POSIX mode 0600.
"""

from __future__ import annotations

import base64
import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


#: Version prefix on every ciphertext produced by this module.
FORMAT_VERSION: Final[str] = "v1"

#: AES-GCM nonce length (96 bits per NIST SP 800-38D).
_NONCE_LEN: Final[int] = 12

#: AES-256 key length.
_KEY_LEN: Final[int] = 32

#: Environment variable that holds the base64url-encoded master key.
MASTER_KEY_ENV: Final[str] = "AUTOMATION_MASTER_KEY"

#: File name under ``<data_dir>/secrets/`` when the env var is unset.
_MASTER_KEY_FILENAME: Final[str] = "master.key"


class CryptoError(Exception):
    """Raised when encryption, decryption, or key handling fails."""
    pass


@dataclass(frozen=True, slots=True)
class EncryptedBlob:
    """One encrypted value, ready to store in ``connection_secrets``.

    Attributes:
        ciphertext: ``v1:base64url(nonce || ciphertext || tag)``
            -- the value for ``connection_secrets.ciphertext``.
        nonce: ``base64url(nonce)`` -- the value for
            ``connection_secrets.nonce``.
        algorithm: Identifier stored in
            ``connection_secrets.algorithm``. Currently
            ``"aes-256-gcm"``.
    """

    ciphertext: str
    nonce: str
    algorithm: str


def generate_master_key() -> bytes:
    """Return a fresh 32-byte AES-256 key.

    Never reuse a key across installations; on the first run,
    ``load_master_key`` calls this and writes the result to
    ``<data_dir>/secrets/master.key``.
    """
    return secrets.token_bytes(_KEY_LEN)


def _normalize_master_key(raw: bytes) -> bytes | None:
    """Return a 32-byte key from ``raw``, or ``None`` if no
    interpretation yields exactly 32 bytes.

    Tolerates common artefacts from hand-editing or writing key
    files on Windows, which otherwise cause every
    ``encrypted_db`` secret to fail with "34 bytes; expected 32":

      * Trailing ``\\r\\n`` (2 bytes) -- ``echo > file``,
        PowerShell ``Out-File``, Notepad CRLF default.
      * Trailing ``\\n`` (1 byte) -- some editors.
      * Trailing spaces / tabs -- hand-editing.
      * 64 hex chars + optional trailing newline -- ``openssl
        rand -hex 32 | Out-File``.
      * 43-44 base64url chars + optional trailing newline --
        ``openssl rand -base64 32``.

    Safety invariant: when ``raw`` starts with a valid 32-byte
    key, the returned bytes are IDENTICAL to ``raw[:32]``. This
    matters for backward compatibility -- any ``encrypted_db``
    row written before this normalization existed was encrypted
    with those first 32 bytes, so a slightly longer file must
    still resolve to the same key. Only when the file does NOT
    start with a raw 32-byte key do we try hex/base64 decoding,
    which can only help (the old code raised in those cases, so
    no existing row was ever encrypted with a hex/base64
    interpretation).
    """
    # 1. Strip trailing whitespace / CRLF / LF / tab / spaces.
    stripped = raw.rstrip(b"\\r\\n\\t ")
    if not stripped:
        return None

    # 2. Direct 32-byte match -- the common case (written by
    #    ``load_master_key`` itself). Preserves the historical
    #    interpretation exactly.
    if len(stripped) == _KEY_LEN:
        return stripped

    # 3. Hex-encoded 32 bytes (64 hex chars).
    if len(stripped) == _KEY_LEN * 2:
        try:
            decoded = bytes.fromhex(stripped.decode("ascii"))
            if len(decoded) == _KEY_LEN:
                return decoded
        except (ValueError, UnicodeDecodeError):
            pass

    # 4. Base64url / base64 of 32 bytes (~43-44 chars).
    if 40 <= len(stripped) <= 48:
        try:
            text = stripped.decode("ascii")
            padded = text + "=" * (-len(text) % 4)
            decoded = base64.urlsafe_b64decode(padded)
            if len(decoded) == _KEY_LEN:
                return decoded
        except Exception:
            pass

    return None


def load_master_key(data_dir: Path | str | None = None) -> bytes:
    """Return the master key, creating one on first use.

    Order of resolution:

    1. ``AUTOMATION_MASTER_KEY`` environment variable
       (base64url-encoded 32 bytes).
    2. ``<data_dir>/secrets/master.key`` if it exists.
    3. Generate a new key and write it to
       ``<data_dir>/secrets/master.key`` (POSIX mode 0600).

    ``data_dir`` is required for fallbacks 2 and 3; pass
    ``None`` when only the environment variable is acceptable
    (e.g. tests that want to assert "no fallback happened").
    """
    env_value = os.environ.get(MASTER_KEY_ENV)
    if env_value:
        try:
            padded = env_value + "=" * (-len(env_value) % 4)
            key = base64.urlsafe_b64decode(padded)
        except Exception as exc:
            raise CryptoError(
                f"{MASTER_KEY_ENV} is not valid base64url."
            ) from exc
        if len(key) != _KEY_LEN:
            raise CryptoError(
                f"{MASTER_KEY_ENV} must decode to {_KEY_LEN} "
                f"bytes; got {len(key)}."
            )
        return key

    if data_dir is None:
        raise CryptoError(
            f"No master key available: {MASTER_KEY_ENV} is unset "
            f"and no data_dir was provided for the on-disk "
            f"fallback."
        )

    key_path = Path(data_dir) / "secrets" / _MASTER_KEY_FILENAME
    if key_path.exists():
        raw = key_path.read_bytes()
        normalized = _normalize_master_key(raw)
        if normalized is not None:
            return normalized
        raise CryptoError(
            f"Master key at {key_path} is {len(raw)} bytes; "
            f"expected {_KEY_LEN} after normalizing trailing "
            f"whitespace, CRLF, hex, or base64 encoding. "
            f"Delete the file to generate a fresh key (this "
            f"invalidates any encrypted_db secrets)."
        )

    key = generate_master_key()
    key_path.parent.mkdir(parents=True, exist_ok=True)
    # Write atomically with 0600 on POSIX. ``os.replace`` is the
    # only primitive that guarantees no partial file is observable
    # to a concurrent reader (a crash during write leaves either
    # the tmp file or nothing, never a truncated master.key).
    tmp = key_path.with_suffix(".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, key)
    finally:
        os.close(fd)
    os.replace(tmp, key_path)
    return key


def _build_aad(
    *,
    project_id: str | None,
    connection_id: str,
    secret_key: str,
) -> bytes:
    """Build the Additional Authenticated Data for one row.

    Binding the AAD to the row identity prevents an attacker from
    copying a ciphertext from one row to another and having it
    decrypt successfully.
    """
    scope = project_id if project_id else "global"
    return f"{scope}|{connection_id}|{secret_key}".encode("utf-8")


def encrypt_secret(
    plaintext: str,
    *,
    key: bytes,
    project_id: str | None,
    connection_id: str,
    secret_key: str,
) -> EncryptedBlob:
    """Encrypt one secret and return the three fields to store.

    The output is ``v1:base64url(nonce || ciphertext || tag)``.
    The nonce is returned separately as a base64url string too,
    because ``connection_secrets`` stores it in its own column.
    """
    if len(key) != _KEY_LEN:
        raise CryptoError(
            f"key must be {_KEY_LEN} bytes; got {len(key)}."
        )
    if not connection_id or not secret_key:
        raise CryptoError(
            "connection_id and secret_key must be non-empty."
        )

    nonce = secrets.token_bytes(_NONCE_LEN)
    aad = _build_aad(
        project_id=project_id,
        connection_id=connection_id,
        secret_key=secret_key,
    )
    aes = AESGCM(key)
    ct_and_tag = aes.encrypt(nonce, plaintext.encode("utf-8"), aad)

    payload = base64.urlsafe_b64encode(
        nonce + ct_and_tag
    ).decode("ascii").rstrip("=")
    ciphertext = f"{FORMAT_VERSION}:{payload}"
    nonce_b64 = base64.urlsafe_b64encode(nonce).decode("ascii").rstrip("=")
    return EncryptedBlob(
        ciphertext=ciphertext,
        nonce=nonce_b64,
        algorithm="aes-256-gcm",
    )


def decrypt_secret(
    ciphertext: str,
    *,
    key: bytes,
    project_id: str | None,
    connection_id: str,
    secret_key: str,
) -> str:
    """Reverse of ``encrypt_secret``.

    Raises ``CryptoError`` on any tampering, wrong key, wrong AAD,
    or malformed input. There is no "best effort" path -- a
    failure here means the caller MUST NOT trust the secret.
    """
    if len(key) != _KEY_LEN:
        raise CryptoError(
            f"key must be {_KEY_LEN} bytes; got {len(key)}."
        )
    if not ciphertext:
        raise CryptoError("ciphertext must be non-empty.")

    version, sep, payload = ciphertext.partition(":")
    if not sep or version != FORMAT_VERSION:
        raise CryptoError(
            f"Unsupported ciphertext format: {version!r}."
        )

    try:
        padded = payload + "=" * (-len(payload) % 4)
        blob = base64.urlsafe_b64decode(padded)
    except Exception as exc:
        raise CryptoError("ciphertext is not valid base64url.") from exc

    if len(blob) <= _NONCE_LEN:
        raise CryptoError("ciphertext is shorter than the nonce.")

    nonce = blob[:_NONCE_LEN]
    ct_and_tag = blob[_NONCE_LEN:]

    aad = _build_aad(
        project_id=project_id,
        connection_id=connection_id,
        secret_key=secret_key,
    )
    aes = AESGCM(key)
    try:
        plaintext = aes.decrypt(nonce, ct_and_tag, aad)
    except InvalidTag as exc:
        raise CryptoError(
            "Authentication failed: wrong key, tampered "
            "ciphertext, or AAD mismatch."
        ) from exc
    return plaintext.decode("utf-8")


__all__ = [
    "CryptoError",
    "EncryptedBlob",
    "FORMAT_VERSION",
    "MASTER_KEY_ENV",
    "decrypt_secret",
    "encrypt_secret",
    "generate_master_key",
    "load_master_key",
]
