# backend/omweb/automation/connectors/registry.py

"""Filesystem-backed connector package registry.

The registry scans a directory tree for connector manifests,
validates each with ``parse_manifest``, and exposes the results
as read-only views the supervisor and the API layer can consume.

On-disk layout (rooted at ``<automation_data>/connector-packages``):

    bundled/
        <package_key>/
            manifest.json
    installed/
        <package_key>-<version>/
            manifest.json

The distinction between ``bundled`` and ``installed`` mirrors the
``connector_packages.source`` column (values ``"bundled"`` /
``"installed"``). The registry reports the source alongside every
manifest so the caller can decide whether to trust it.

Design invariants:

1. **Only manifests, no code.** The registry knows nothing about
   how a package executes. It never imports, never inspects the
   entry point module. Runtime concerns belong to the supervisor.

2. **``source_hash`` is SHA-256 of the raw manifest file bytes.**
   This is what the ``connector_packages.source_hash`` column
   stores. Editing a manifest without re-installing (a tamper
   scenario) changes the hash and surfaces as a mismatch at
   supervisor launch time.

3. **Broken manifests are reported, not raised.** The registry
   skips invalid manifests and collects them into a
   ``BrokenManifest`` list so the operator sees all problems at
   once, not one at a time.

4. **No caching.** Filesystem scans are cheap (sub-millisecond
   per file on local disks) and always reflect the current
   disk state. If caching becomes necessary, it must be
   invalidated explicitly -- silent stale reads are worse than
   a small scan cost.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from omweb.automation.connectors.manifest import (
    Manifest,
    ManifestValidationError,
    parse_manifest,
)


logger = logging.getLogger(
    "omweb.automation.connectors.registry"
)


# ---------------------------------------------------------------------------
# DTOs
# ---------------------------------------------------------------------------


PackageSource = Literal["bundled", "installed"]


@dataclass(frozen=True, slots=True)
class RegisteredManifest:
    """One manifest discovered on disk.

    Attributes:
        manifest: Parsed, validated manifest.
        source: ``"bundled"`` or ``"installed"``.
        source_hash: SHA-256 of the raw manifest file bytes.
        file_path: Absolute path to the manifest file.
    """

    manifest: Manifest
    source: PackageSource
    source_hash: str
    file_path: Path


@dataclass(frozen=True, slots=True)
class BrokenManifest:
    """One manifest that failed to parse or validate."""

    file_path: Path
    source: PackageSource
    reason: str


@dataclass(frozen=True, slots=True)
class ScanResult:
    """Complete result of one registry scan."""

    valid: tuple[RegisteredManifest, ...]
    broken: tuple[BrokenManifest, ...]


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


class ConnectorRegistry:
    """Filesystem scanner for connector manifests."""

    _BUNDLED_DIR = "bundled"
    _INSTALLED_DIR = "installed"
    _MANIFEST_FILE = "manifest.json"

    def __init__(self, packages_root: Path) -> None:
        self._root = Path(packages_root)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def scan(self) -> ScanResult:
        """Scan the whole packages root and return a complete result."""
        valid: list[RegisteredManifest] = []
        broken: list[BrokenManifest] = []

        for source, base in (
            ("bundled", self._root / self._BUNDLED_DIR),
            ("installed", self._root / self._INSTALLED_DIR),
        ):
            if not base.is_dir():
                continue
            for child in sorted(base.iterdir()):
                if not child.is_dir():
                    continue
                manifest_path = child / self._MANIFEST_FILE
                if not manifest_path.is_file():
                    continue
                outcome = self._load_one(
                    manifest_path=manifest_path,
                    source=source,
                )
                if isinstance(outcome, BrokenManifest):
                    broken.append(outcome)
                    logger.warning(
                        "connector.manifest.broken",
                        extra={
                            "file": str(manifest_path),
                            "reason": outcome.reason,
                        },
                    )
                else:
                    valid.append(outcome)

        return ScanResult(
            valid=tuple(valid),
            broken=tuple(broken),
        )

    async def list_manifests(self) -> list[RegisteredManifest]:
        """Return every valid manifest (broken ones are logged and skipped)."""
        result = await self.scan()
        return list(result.valid)

    async def find(
        self, *, package_key: str, version: str
    ) -> RegisteredManifest | None:
        """Return the manifest matching ``(package_key, version)`` or ``None``.

        Matching is exact string equality. ``1.0.0`` does not match
        ``1.0.0-rc1``. Callers that need version ranges must
        resolve them before calling.
        """
        if not package_key or not version:
            return None
        result = await self.scan()
        for entry in result.valid:
            if (
                entry.manifest.package_key == package_key
                and entry.manifest.version == version
            ):
                return entry
        return None

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _load_one(
        self,
        *,
        manifest_path: Path,
        source: PackageSource,
    ) -> RegisteredManifest | BrokenManifest:
        try:
            raw_bytes = manifest_path.read_bytes()
        except OSError as exc:
            return BrokenManifest(
                file_path=manifest_path,
                source=source,
                reason=f"cannot read file: {exc}",
            )

        source_hash = hashlib.sha256(raw_bytes).hexdigest()

        try:
            text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            return BrokenManifest(
                file_path=manifest_path,
                source=source,
                reason=f"manifest is not valid UTF-8: {exc}",
            )

        import json

        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            return BrokenManifest(
                file_path=manifest_path,
                source=source,
                reason=f"manifest is not valid JSON: {exc}",
            )

        try:
            manifest = parse_manifest(raw)
        except ManifestValidationError as exc:
            return BrokenManifest(
                file_path=manifest_path,
                source=source,
                reason=f"{exc.field}: {exc.reason}",
            )

        return RegisteredManifest(
            manifest=manifest,
            source=source,
            source_hash=source_hash,
            file_path=manifest_path,
        )


__all__ = [
    "BrokenManifest",
    "ConnectorRegistry",
    "PackageSource",
    "RegisteredManifest",
    "ScanResult",
]
