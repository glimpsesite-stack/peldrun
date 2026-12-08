#backend/omweb/extensions/catalog/schema.py
"""
Pydantic schemas for the Extension Catalog subsystem.

A catalog item describes an MCP extension available for one-click install
from a remote source (e.g. GitHub Pages). It mirrors ``SkillCatalogItem``
and ``ProviderPackageCatalogItem`` so the frontend can render catalog
cards uniformly across all subsystems.

Design invariants
=================
1. ``download_url`` + ``checksum_sha256`` presence is the ONLY gate for
   installability. There is no "trust the server" mode.
2. Every catalog item installs through the SAME pipeline as a manual
   bundle upload: download ZIP -> verify SHA-256 -> delegate to
   ``McpBundleManager.install_bundle``. Config-only servers (remote URL
   or npx/uvx command) are published as manifest-only ZIPs, so there is
   exactly ONE install code path. ``install_kind`` is UI metadata only.
3. Item IDs are normalized to the canonical bundle-ID character set
   (``[a-z0-9_-]``) so that ``catalogItem.id === installedExtension.id``
   on the frontend and the "Installed" badge joins correctly.
4. Extra fields are allowed (``extra="allow"``) so future catalog
   metadata additions do not require a schema bump.
"""

from __future__ import annotations

import re
from typing import Any, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Canonical extension ID: filesystem-safe, URL-safe, and a fixed point of
# ``McpBundleManager._sanitize_bundle_id`` (which keeps alphanumerics,
# "-" and "_"). 2-64 chars, must start with an alphanumeric character.
_EXTENSION_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")

# SHA-256 hex digest validation (64 lowercase hex chars).
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

# Semver with optional prerelease / build metadata (same rule as the
# Provider Package manifest). Ordered, unique versions are required for
# update detection in the Store UI.
_VERSION_RE = re.compile(
    r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$"
)


def normalize_extension_id(raw: str) -> str:
    """
    Normalize a catalog ID to PELDRUN's canonical extension-ID form.

    Rules (idempotent):
        * lowercase;
        * every character outside ``[a-z0-9_-]`` becomes ``_``;
        * consecutive underscores collapse to one;
        * leading/trailing ``_`` and ``-`` are trimmed.

    The result is always a fixed point of
    ``McpBundleManager._sanitize_bundle_id``, guaranteeing that the
    catalog ID, the on-disk bundle directory, and the registry key are
    identical.

    Examples
    --------
    >>> normalize_extension_id("DeepWiki MCP")
    'deepwiki_mcp'
    >>> normalize_extension_id("brave-search")
    'brave-search'
    >>> normalize_extension_id("  PDF__Toolkit!  ")
    'pdf_toolkit'
    """
    text = str(raw or "").strip().lower()
    text = re.sub(r"[^a-z0-9_-]+", "_", text)
    text = re.sub(r"_{2,}", "_", text)
    return text.strip("_-")


class DeveloperInfo(BaseModel):
    """Structured publisher metadata for a catalog item."""

    model_config = ConfigDict(extra="allow")

    name: str = Field(..., min_length=1)
    url: Optional[str] = None
    email: Optional[str] = None
    avatar_url: Optional[str] = None
    github_username: Optional[str] = None
    verified: bool = False


class ExtensionCatalogItem(BaseModel):
    """
    One entry in the extension catalog.

    Mirrors ``SkillCatalogItem`` but specialized for MCP extensions:
    ``transport`` / ``runtime`` / ``auth_strategy`` drive the Store card
    badges, and ``server_url`` / ``command_preview`` / ``required_env_keys``
    feed the install-confirmation dialog so the user sees exactly what
    will run and which credentials will be needed BEFORE installing.
    """

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    # -- Identity -----------------------------------------------------
    id: str
    name: str = Field(..., min_length=1)
    display_name: Optional[str] = None
    description: str = ""
    version: str

    # -- Source (the installability gate) ------------------------------
    download_url: Optional[str] = None
    checksum_sha256: Optional[str] = None

    # -- Branding ------------------------------------------------------
    brand_color: Optional[str] = None
    icon: Optional[str] = None
    icon_type: Literal["name", "svg"] = "name"

    # -- Publisher -----------------------------------------------------
    author: Optional[str] = None
    author_url: Optional[str] = None
    homepage: Optional[str] = None
    developer: Optional[DeveloperInfo] = None
    repository_url: Optional[str] = None
    license: Optional[str] = None
    docs_url: Optional[str] = None

    # -- Extension-specific --------------------------------------------
    # UI metadata only; the install pipeline is identical for both kinds.
    install_kind: Literal["bundle", "config"] = "bundle"
    transport: Literal["stdio", "http", "sse", "streamable-http"] = "stdio"
    runtime: Optional[Literal["python", "node"]] = None
    auth_strategy: Literal["none", "env", "oauth"] = "none"
    required_env_keys: List[str] = Field(default_factory=list)
    server_url: Optional[str] = None
    command_preview: Optional[str] = None
    tools_preview: List[str] = Field(default_factory=list)

    # -- Discovery -----------------------------------------------------
    tags: List[str] = Field(default_factory=list)

    # -- Trust & lifecycle ----------------------------------------------
    trust: Literal["verified", "community", "unverified"] = "unverified"
    stability: Literal["experimental", "beta", "stable", "deprecated"] = (
        "stable"
    )
    release_date: Optional[str] = None
    deprecation_message: Optional[str] = None

    # -- Install-time warnings ------------------------------------------
    # Advisory strings shown in the install confirmation dialog, e.g.
    # "Runs local code via npm" or "Connects to a remote service".
    install_warnings: List[str] = Field(default_factory=list)

    # -- Computed at load time -------------------------------------------
    installable: bool = False
    installability_reason: str = ""

    # -- Validators -------------------------------------------------------

    @field_validator("id", mode="before")
    @classmethod
    def _validate_id(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("id must be a string")
        normalized = normalize_extension_id(value)
        if not _EXTENSION_ID_RE.match(normalized):
            raise ValueError(
                f"id {value!r} is invalid after normalization "
                f"({normalized!r}); expected 2-64 characters of "
                f"[a-z0-9_-], starting with an alphanumeric character"
            )
        return normalized

    @field_validator("version", mode="before")
    @classmethod
    def _validate_version(cls, value: Any) -> str:
        if not isinstance(value, str) or not _VERSION_RE.match(value.strip()):
            raise ValueError(
                "version must be semver, e.g. '1.0.0' or '1.2.3-beta.1'"
            )
        return value.strip()

    @field_validator("install_kind", mode="before")
    @classmethod
    def _validate_install_kind(cls, value: Any) -> str:
        if value is None:
            return "bundle"
        if not isinstance(value, str):
            raise ValueError("install_kind must be 'bundle' or 'config'")
        return value.strip().lower() or "bundle"

    @field_validator("transport", mode="before")
    @classmethod
    def _validate_transport(cls, value: Any) -> str:
        if value is None:
            return "stdio"
        if not isinstance(value, str):
            raise ValueError("transport must be a string")
        # Accept common aliases: 'streamable_http', 'Streamable-HTTP', ...
        return value.strip().lower().replace("_", "-") or "stdio"

    @field_validator("runtime", mode="before")
    @classmethod
    def _validate_runtime(cls, value: Any) -> Optional[str]:
        if value is None:
            return None
        text = str(value).strip().lower()
        if not text:
            return None
        # Mirror McpBundleManager._detect_runtime alias handling.
        if text in ("python", "python3", "py"):
            return "python"
        if text in ("node", "nodejs", "javascript", "js"):
            return "node"
        raise ValueError("runtime must be 'python' or 'node' when declared")

    @field_validator("auth_strategy", mode="before")
    @classmethod
    def _validate_auth_strategy(cls, value: Any) -> str:
        if value is None:
            return "none"
        if not isinstance(value, str):
            raise ValueError("auth_strategy must be 'none', 'env' or 'oauth'")
        return value.strip().lower() or "none"


def is_installable(item: ExtensionCatalogItem) -> bool:
    """
    Return True iff the item has a download_url AND a valid SHA-256.

    Mirrors ``omweb.skills.catalog.schema.is_installable``.
    """
    if not item.download_url:
        return False
    if not item.checksum_sha256:
        return False
    if not _SHA256_RE.match(item.checksum_sha256.strip().lower()):
        return False
    return True


def installability_reason(item: ExtensionCatalogItem) -> str:
    """Human-readable explanation of installability (badge tooltip)."""
    if not item.download_url:
        return "Preview only -- no download URL published yet."
    if not item.checksum_sha256:
        return (
            "Preview only -- no checksum published. PELDRUN requires a "
            "SHA-256 before downloading any extension."
        )
    if not _SHA256_RE.match(item.checksum_sha256.strip().lower()):
        return (
            "Preview only -- the published checksum is not a valid "
            "SHA-256 hex digest."
        )
    return "Installable -- click to download and install."


__all__ = [
    "DeveloperInfo",
    "ExtensionCatalogItem",
    "is_installable",
    "installability_reason",
    "normalize_extension_id",
]
