"""
Extension Catalog subsystem for PELDRUN.

Remote + local catalog for one-click MCP extension installs. Mirrors
``omweb.skills.catalog`` and ``omweb.provider_packages.catalog`` so the
Store frontend can render all catalogs with the same visual pattern.

Public surface:
    * ``ExtensionCatalogItem``  -- one catalog entry (Pydantic model).
    * ``ExtensionCatalog``      -- merged catalog + install orchestration.
    * ``get_extension_catalog`` -- process-wide singleton accessor.
    * ``ExtensionCatalogError`` -- structured error {error, code, details}.
"""

from omweb.extensions.catalog.catalog import (
    ExtensionCatalog,
    get_extension_catalog,
    reset_extension_catalog_for_tests,
)
from omweb.extensions.catalog.errors import ExtensionCatalogError
from omweb.extensions.catalog.schema import (
    DeveloperInfo,
    ExtensionCatalogItem,
    installability_reason,
    is_installable,
    normalize_extension_id,
)

__all__ = [
    "DeveloperInfo",
    "ExtensionCatalog",
    "ExtensionCatalogError",
    "ExtensionCatalogItem",
    "get_extension_catalog",
    "installability_reason",
    "is_installable",
    "normalize_extension_id",
    "reset_extension_catalog_for_tests",
]
