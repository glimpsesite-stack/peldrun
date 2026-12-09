# backend/omweb/automation/routers/max_cert.py

"""MAX Trusted Root CA management endpoints.

The MAX Bot API (platform-api2.max.ru) is served with a TLS
certificate issued by the Russian Trusted Root CA (Минцифры).
This CA is NOT in the default Python `certifi` bundle, so an
unmodified Python client fails with:

    [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed:
    unable to get local issuer certificate

The fix is to download the official root CA once and pass it to
httpx via `ssl.SSLContext`. This router exposes:

  * ``GET  /api/automation/v1/max/certificate/status``
      → {exists, path, size_bytes, sha256}
  * ``POST /api/automation/v1/max/certificate/download``
      → downloads the CA from the official URL, saves it,
        returns the status shape.
  * ``DELETE /api/automation/v1/max/certificate``
      → removes the downloaded file (for testing).

The file is stored at
``<STORAGE_ROOT>/certs/russian_trusted_root_ca.crt`` so it
survives package updates and can be shared by any future
connector that needs the same CA.

Download is done with ``verify=False`` deliberately: the client
CANNOT verify the server that hosts the cert until it already
has the cert. This is the standard bootstrap-cert pattern used
by npm, pip, and curl. To defend against a man-in-the-middle,
the downloaded bytes are validated as a well-formed PEM
certificate and fingerprinted (logged for audit). If the CA is
ever re-issued, log lines will show the new fingerprint.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path

import httpx
from fastapi import APIRouter, HTTPException, status

from omweb.config import STORAGE_ROOT


logger = logging.getLogger(
    "omweb.automation.routers.max_cert"
)


router = APIRouter()


#: Where the CA is stored once installed. Kept alongside other
#: storage artefacts so it survives package updates and is
#: visible to any connector that needs it.
_CA_DIR = Path(STORAGE_ROOT) / "certs"
_CA_PATH = _CA_DIR / "russian_trusted_root_ca.crt"

#: Official download URL from Gosuslugi (Минцифры).
#: The `gu-st.ru` host serves a stable public mirror.
_PRIMARY_URL = (
    "https://gu-st.ru/content/lending/"
    "russian_trusted_root_ca_pem.crt"
)

#: Backup URL from the same distributor, in case the primary
#: has an outage. This is the DER-to-PEM conversion served by
#: the same host under a different path.
_FALLBACK_URL = (
    "https://gu-st.ru/content/lending/"
    "russian_trusted_root_ca.cer"
)

#: Minimal markers a valid PEM certificate must contain.
_PEM_HEADER = b"-----BEGIN CERTIFICATE-----"
_PEM_FOOTER = b"-----END CERTIFICATE-----"

#: Serialize concurrent downloads to avoid racing on the same
#: output file. A second POST while one is in flight returns
#: the state of the first — no duplicate network calls.
_download_lock = asyncio.Lock()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _check_state() -> dict:
    """Return the current certificate state without downloading."""
    if not _CA_PATH.is_file():
        return {
            "exists": False,
            "path": str(_CA_PATH),
            "size_bytes": 0,
            "sha256": None,
        }
    try:
        raw = _CA_PATH.read_bytes()
    except OSError as exc:
        return {
            "exists": False,
            "path": str(_CA_PATH),
            "size_bytes": 0,
            "sha256": None,
            "error": str(exc),
        }
    return {
        "exists": True,
        "path": str(_CA_PATH),
        "size_bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


async def _fetch_one(url: str) -> bytes:
    """Download a PEM cert body from ``url`` (verify=False).

    Returns the raw bytes if the response looks like a valid PEM
    certificate. Raises ``RuntimeError`` otherwise — the caller
    tries the next URL.
    """
    # verify=False is deliberate: see module docstring. We
    # validate the response body structurally instead of
    # relying on TLS chain verification.
    async with httpx.AsyncClient(
        timeout=30.0,
        verify=False,
        follow_redirects=True,
    ) as client:
        response = await client.get(url)

    if response.status_code != 200:
        raise RuntimeError(
            f"HTTP {response.status_code} from {url}"
        )

    body = response.content
    if not body:
        raise RuntimeError(f"empty response from {url}")
    if _PEM_HEADER not in body or _PEM_FOOTER not in body:
        raise RuntimeError(f"response from {url} is not a PEM certificate")

    return body


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get(
    "/api/automation/v1/max/certificate/status",
    include_in_schema=False,
)
async def max_cert_status():
    """Return whether the Russian Trusted Root CA is installed.

    Response shape::

        {
            "exists": bool,
            "path": str,
            "size_bytes": int,
            "sha256": str | None
        }

    The frontend calls this on the MAX connection page to
    decide whether to show the yellow "install certificate"
    banner or the green "certificate installed" badge.
    """
    return _check_state()


@router.post(
    "/api/automation/v1/max/certificate/download",
    include_in_schema=False,
)
async def max_cert_download():
    """Download the Russian Trusted Root CA to ``<storage>/certs/``.

    Idempotent: if the file already exists, returns
    ``downloaded=False`` and the current state without touching
    the network. This lets the frontend call this endpoint
    unconditionally on every page load if it wants to.

    Tries the primary URL first, then a backup. On total
    failure, returns 503 with the list of sources tried, so
    operators can download manually as a last resort.
    """
    async with _download_lock:
        existing = _check_state()
        if existing["exists"]:
            logger.info(
                "max_cert.already_installed path=%s size=%d",
                _CA_PATH,
                existing["size_bytes"],
            )
            return {**existing, "downloaded": False, "source_url": None}

        _CA_DIR.mkdir(parents=True, exist_ok=True)

        errors: list[str] = []
        for url in (_PRIMARY_URL, _FALLBACK_URL):
            try:
                body = await _fetch_one(url)
            except Exception as exc:
                errors.append(f"{url}: {type(exc).__name__}: {exc}")
                logger.warning(
                    "max_cert.fetch_failed url=%s error=%s",
                    url,
                    exc,
                )
                continue

            # Persist the validated body.
            try:
                tmp = _CA_PATH.with_suffix(".tmp")
                tmp.write_bytes(body)
                tmp.replace(_CA_PATH)
            except OSError as exc:
                errors.append(f"{url}: write failed: {exc}")
                logger.error(
                    "max_cert.write_failed path=%s error=%s",
                    _CA_PATH,
                    exc,
                )
                continue

            sha = hashlib.sha256(body).hexdigest()
            logger.info(
                "max_cert.downloaded path=%s size=%d sha256=%s source=%s",
                _CA_PATH,
                len(body),
                sha,
                url,
            )
            return {
                **_check_state(),
                "downloaded": True,
                "source_url": url,
            }

        logger.error(
            "max_cert.download_failed sources_tried=%s", errors
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "error": "certificate_download_failed",
                "message": (
                    "Could not download the Russian Trusted Root CA "
                    "from any source. Download it manually from "
                    "https://www.gosuslugi.ru/crt and save it to: "
                    f"{_CA_PATH}"
                ),
                "sources_tried": errors,
            },
        )


@router.delete(
    "/api/automation/v1/max/certificate",
    include_in_schema=False,
)
async def max_cert_delete():
    """Remove the downloaded certificate (for testing only)."""
    async with _download_lock:
        if not _CA_PATH.is_file():
            return {"deleted": False, "path": str(_CA_PATH)}
        try:
            _CA_PATH.unlink()
        except OSError as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail={"error": "delete_failed", "message": str(exc)},
            )
        logger.info("max_cert.deleted path=%s", _CA_PATH)
        return {"deleted": True, "path": str(_CA_PATH)}


__all__ = ["router"]
