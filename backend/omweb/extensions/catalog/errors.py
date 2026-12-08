# backend\omweb\extensions\catalog\errors.py
"""
Structured errors for the Extension Catalog subsystem.

Mirrors the error contract used by ``omweb.provider_packages.errors`` and
``omweb.skills.errors``: every failure carries a machine-readable ``code``
and a ``details`` mapping, and serializes to ``{error, code, details}`` so
the HTTP layer can render precise banners without parsing free text.

Only CATALOG-level failures are raised as ``ExtensionCatalogError``.
Errors from the install pipeline itself (``McpBundleError``) propagate
unchanged, exactly like ``ProviderPackageError`` does in the provider
catalog -- the router maps both families.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

# -- Error codes ------------------------------------------------------

CATALOG_ERROR = "EXTENSION_CATALOG_ERROR"
ITEM_NOT_FOUND = "EXTENSION_CATALOG_ITEM_NOT_FOUND"
NOT_INSTALLABLE = "EXTENSION_CATALOG_NOT_INSTALLABLE"
INVALID_ITEM = "EXTENSION_CATALOG_INVALID_ITEM"
UNSAFE_URL = "EXTENSION_CATALOG_UNSAFE_URL"
DOWNLOAD_FAILED = "EXTENSION_CATALOG_DOWNLOAD_FAILED"
DOWNLOAD_TIMEOUT = "EXTENSION_CATALOG_TIMEOUT"
DOWNLOAD_HTTP_ERROR = "EXTENSION_CATALOG_HTTP_ERROR"
DOWNLOAD_TOO_LARGE = "EXTENSION_CATALOG_TOO_LARGE"
DOWNLOAD_EMPTY_BODY = "EXTENSION_CATALOG_EMPTY_BODY"
CHECKSUM_MISMATCH = "EXTENSION_CATALOG_CHECKSUM_MISMATCH"
BUILTIN_CONFLICT = "EXTENSION_CATALOG_BUILTIN_CONFLICT"
INSTALL_IN_PROGRESS = "EXTENSION_CATALOG_INSTALL_IN_PROGRESS"


class ExtensionCatalogError(Exception):
    """
    A structured, user-facing catalog failure.

    Parameters
    ----------
    message:
        Human-readable explanation, safe to display in the UI.
    code:
        Stable machine-readable identifier (see constants above).
    details:
        JSON-serializable context (item id, expected/actual checksum, ...).
    """

    def __init__(
        self,
        message: str,
        *,
        code: str = CATALOG_ERROR,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.details: Dict[str, Any] = dict(details or {})

    def to_dict(self) -> Dict[str, Any]:
        """Return the canonical ``{error, code, details}`` payload."""
        return {
            "error": self.message,
            "code": self.code,
            "details": self.details,
        }


# -- HTTP mapping (consumed by the Phase 2 router) ---------------------

HTTP_STATUS_BY_CODE: Dict[str, int] = {
    ITEM_NOT_FOUND: 404,
    BUILTIN_CONFLICT: 409,
    INSTALL_IN_PROGRESS: 409,
    NOT_INSTALLABLE: 400,
    INVALID_ITEM: 400,
    UNSAFE_URL: 400,
    CHECKSUM_MISMATCH: 400,
    DOWNLOAD_TOO_LARGE: 400,
    DOWNLOAD_EMPTY_BODY: 502,
    DOWNLOAD_TIMEOUT: 504,
    DOWNLOAD_HTTP_ERROR: 502,
    DOWNLOAD_FAILED: 502,
    CATALOG_ERROR: 500,
}


def http_status_for(exc: ExtensionCatalogError) -> int:
    """Return the recommended HTTP status for a catalog error."""
    return HTTP_STATUS_BY_CODE.get(exc.code, 500)


__all__ = [
    "CATALOG_ERROR",
    "ITEM_NOT_FOUND",
    "NOT_INSTALLABLE",
    "INVALID_ITEM",
    "UNSAFE_URL",
    "DOWNLOAD_FAILED",
    "DOWNLOAD_TIMEOUT",
    "DOWNLOAD_HTTP_ERROR",
    "DOWNLOAD_TOO_LARGE",
    "DOWNLOAD_EMPTY_BODY",
    "CHECKSUM_MISMATCH",
    "BUILTIN_CONFLICT",
    "INSTALL_IN_PROGRESS",
    "ExtensionCatalogError",
    "HTTP_STATUS_BY_CODE",
    "http_status_for",
]
