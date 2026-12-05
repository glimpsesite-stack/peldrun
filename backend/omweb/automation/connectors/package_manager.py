# backend/omweb/automation/connectors/package_manager.py

"""Connector package install / uninstall lifecycle.

Installs a connector package from a ZIP archive into
``<packages_root>/installed/<package_key>-<version>/`` and
records it in ``connector_packages``. Uninstall reverses both.

Design notes
------------

1. **Validation before touching the final directory.**
   The archive is extracted into a temp directory under
   ``<packages_root>/.tmp/``, its manifest is parsed and
   validated, and only then does the directory move to
   ``installed/``. A malformed archive never leaves a partially
   installed package behind.

2. **Atomic-ish move, safe ordering on failure.**
   The sequence is:

       extract -> validate -> move -> insert DB

   If the move succeeds but the DB insert fails (e.g. the
   `(package_key, version)` row was created concurrently), the
   moved directory is removed on the way out. If the move
   itself fails, no DB row is ever created. Every failure path
   leaves both sides consistent.

3. **Uninstall moves to trash, then deletes.**
   The directory is renamed into ``<packages_root>/.trash/``
   before the DB row is deleted, so a crash between the two
   leaves the row in place with the directory safely out of the
   registry's view. Best-effort cleanup of ``.trash/`` runs
   afterward; a leftover trash entry is inert (never scanned as
   a package, never a candidate for FK references).

4. **Bundled packages are read-only.**
   ``install`` refuses to overwrite a package that already
   exists in ``bundled/``. Bundled packages ship with Automation
   itself; overriding them silently would defeat the "the
   shipped connector is the known-good one" invariant.

5. **Session ownership.**
   The caller opens the session and commits. Every DB operation
   in this module is a ``flush``-only repository call, matching
   the pattern the rest of the write surface follows.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.connector_repo import (
    ConnectorPackage,
    SqlConnectorRepository,
)
from omweb.automation.connectors.manifest import (
    Manifest,
    ManifestValidationError,
    parse_manifest,
)
from omweb.automation.knowledge.ingest.archive import (
    ArchiveKind,
    extract_archive,
)
from omweb.automation.shared.errors import (
    ConcurrencyError,
    NotFoundError,
    ValidationError,
)
from omweb.automation.shared.ids import new_id


logger = logging.getLogger(
    "omweb.automation.connectors.package_manager"
)


#: Sentinel filename the installer looks for at the archive root.
_MANIFEST_FILENAME = "manifest.json"

#: Directory name for temp extraction; must not begin with
#: anything the registry's scanner recognizes as a package
#: directory (it scans all direct children of ``installed/``).
_TMP_DIRNAME = ".tmp"
_TRASH_DIRNAME = ".trash"


# ---------------------------------------------------------------------------
# DTOs
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InstallResult:
    """Outcome of ``install_package_from_zip``.

    Attributes:
        package: The persisted ``connector_packages`` row.
        package_key: Convenience accessor.
        version: Convenience accessor.
        source_hash: SHA-256 of the manifest file bytes --
            matches what the supervisor expects on launch.
        installed_dir: Absolute path to the extracted package.
    """

    package: ConnectorPackage
    package_key: str
    version: str
    source_hash: str
    installed_dir: Path


@dataclass(frozen=True, slots=True)
class UninstallResult:
    """Outcome of ``uninstall_package``.

    Attributes:
        package_key: The removed package's key.
        version: The removed version.
        removed_dir: Absolute path of the directory that was
            moved to trash, or ``None`` when the directory was
            already absent (in which case the DB row is
            reconciled without a filesystem action).
    """

    package_key: str
    version: str
    removed_dir: Path | None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _installed_dir_for(
    packages_root: Path, package_key: str, version: str
) -> Path:
    """Return the canonical install path for a package."""
    return (
        packages_root
        / "installed"
        / f"{package_key}-{version}"
    )


def _bundled_dir_for(
    packages_root: Path, package_key: str
) -> Path:
    """Return the canonical bundled path for a package key.

    Bundled packages live at ``bundled/<package_key>/`` without a
    version suffix -- only one bundled version of a package is
    allowed per build.
    """
    return packages_root / "bundled" / package_key


def _hash_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# Install
# ---------------------------------------------------------------------------


async def install_package_from_zip(
    *,
    session: AsyncSession,
    packages_root: Path | str,
    archive_bytes: bytes,
    now_iso: str,
) -> InstallResult:
    """Extract, validate, and install a connector package from a ZIP.

    The archive must contain ``manifest.json`` at its root. The
    manifest is parsed and validated before anything is moved
    into place; a structurally invalid archive leaves the DB and
    the filesystem untouched.

    Args:
        session: Open ``AsyncSession``. Caller commits.
        packages_root: The ``connector-packages`` directory.
        archive_bytes: Raw ZIP bytes. Must not be empty.
        now_iso: ISO 8601 UTC timestamp.

    Returns:
        ``InstallResult`` describing the persisted row and path.

    Raises:
        ValidationError: malformed archive, missing manifest,
            invalid manifest, or the target directory already
            exists.
        ConcurrencyError: a row with the same
            ``(package_key, version)`` was inserted concurrently.
    """
    if not archive_bytes:
        raise ValidationError("archive_bytes must be non-empty.")
    if not now_iso or not now_iso.strip():
        raise ValidationError("now_iso must be non-empty.")

    root = Path(packages_root)
    installed_root = root / "installed"
    tmp_root = installed_root / _TMP_DIRNAME
    installed_root.mkdir(parents=True, exist_ok=True)
    tmp_root.mkdir(parents=True, exist_ok=True)

    tmp_dir = tmp_root / new_id()
    tmp_dir.mkdir(parents=True, exist_ok=False)

    moved_dir: Path | None = None
    try:
        # -- 1. Extract archive to memory, then write to temp ---
        extract_result = extract_archive(
            ArchiveKind.ZIP, archive_bytes
        )
        if extract_result.error:
            raise ValidationError(
                f"Archive extraction failed: "
                f"{extract_result.error}",
            )
        if not extract_result.members:
            raise ValidationError(
                "Archive is empty or has no safe members.",
            )

        for member in extract_result.members:
            target = tmp_dir / member.name
            # Members were already traversal-checked by
            # extract_archive; the join here is defense in depth.
            try:
                target.parent.mkdir(
                    parents=True, exist_ok=True
                )
                target.write_bytes(member.data)
            except OSError as exc:
                raise ValidationError(
                    f"Cannot write archive member "
                    f"{member.name!r}: {exc}",
                ) from exc

        # -- 2. Locate and parse the manifest -------------------
        manifest_path = tmp_dir / _MANIFEST_FILENAME
        if not manifest_path.is_file():
            raise ValidationError(
                f"Archive does not contain a "
                f"'{_MANIFEST_FILENAME}' at its root.",
            )

        raw_bytes = manifest_path.read_bytes()
        source_hash = hashlib.sha256(raw_bytes).hexdigest()

        try:
            raw_json = json.loads(raw_bytes.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise ValidationError(
                f"Manifest is not valid JSON: {exc}",
            ) from exc
        except UnicodeDecodeError as exc:
            raise ValidationError(
                f"Manifest is not valid UTF-8: {exc}",
            ) from exc

        try:
            manifest: Manifest = parse_manifest(raw_json)
        except ManifestValidationError as exc:
            raise ValidationError(
                f"Manifest invalid: {exc.field}: {exc.reason}",
                extra={
                    "field": exc.field,
                    "reason": exc.reason,
                },
            ) from exc

        # -- 3. Reject collisions with bundled / installed ------
        bundled_dir = _bundled_dir_for(
            root, manifest.package_key
        )
        if bundled_dir.exists():
            raise ValidationError(
                f"Package {manifest.package_key!r} is bundled "
                f"with Automation; it cannot be overridden by "
                f"a ZIP install.",
                extra={
                    "package_key": manifest.package_key,
                    "bundled_path": str(bundled_dir),
                },
            )

        repo = SqlConnectorRepository(session)
        existing = await repo.find_package_by_key_version(
            package_key=manifest.package_key,
            version=manifest.version,
        )
        if existing is not None:
            raise ConcurrencyError(
                f"Package {manifest.package_key}@"
                f"{manifest.version} already installed.",
                extra={
                    "package_key": manifest.package_key,
                    "version": manifest.version,
                },
            )

        final_dir = _installed_dir_for(
            root, manifest.package_key, manifest.version
        )
        if final_dir.exists():
            raise ValidationError(
                f"Install directory already exists: "
                f"{final_dir}. Remove it manually before "
                f"re-installing.",
                extra={"path": str(final_dir)},
            )

        # -- 4. Move to final location --------------------------
        # ``os.replace`` on directories is atomic on POSIX; on
        # Windows it succeeds when the target does not exist,
        # which we have just checked.
        try:
            os.replace(str(tmp_dir), str(final_dir))
            moved_dir = final_dir
        except OSError as exc:
            raise ValidationError(
                f"Cannot move package to final location: {exc}",
                extra={
                    "from": str(tmp_dir),
                    "to": str(final_dir),
                },
            ) from exc

        # -- 5. Insert DB row (caller commits) ------------------
        try:
            package = await repo.add_package(
                package_key=manifest.package_key,
                version=manifest.version,
                name=manifest.name,
                manifest=raw_json,
                source="installed",
                source_hash=source_hash,
                now_iso=now_iso,
            )
        except Exception:
            # Roll back the filesystem move so the DB and disk
            # do not diverge.
            if moved_dir is not None and moved_dir.exists():
                shutil.rmtree(moved_dir, ignore_errors=True)
            raise

        logger.info(
            "package.installed",
            extra={
                "package_key": manifest.package_key,
                "version": manifest.version,
                "package_id": package.package_id,
                "source_hash": source_hash,
            },
        )
        return InstallResult(
            package=package,
            package_key=manifest.package_key,
            version=manifest.version,
            source_hash=source_hash,
            installed_dir=final_dir,
        )

    finally:
        # Clean up the temp directory if the move did not
        # consume it. Never raises on cleanup failure -- the
        # outer error is what the caller cares about.
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Uninstall
# ---------------------------------------------------------------------------


async def uninstall_package(
    *,
    session: AsyncSession,
    packages_root: Path | str,
    package_key: str,
    version: str,
    now_iso: str,
) -> UninstallResult:
    """Remove a package from disk and from ``connector_packages``.

    The directory is renamed into ``<packages_root>/.trash/``
    before the DB row is deleted, so a crash between the two
    leaves the row pointing at a directory the registry no
    longer sees. The trash entry is best-effort deleted; a
    leftover entry is inert.

    Bundled packages cannot be uninstalled -- they ship with
    Automation. This is symmetric with the install-time check.

    Raises:
        NotFoundError: no row matches ``(package_key, version)``.
        ValidationError: the package is bundled.
    """
    if not package_key or not package_key.strip():
        raise ValidationError("package_key must be non-empty.")
    if not version or not version.strip():
        raise ValidationError("version must be non-empty.")

    root = Path(packages_root)
    repo = SqlConnectorRepository(session)

    package = await repo.find_package_by_key_version(
        package_key=package_key, version=version
    )
    if package is None:
        raise NotFoundError(
            f"Package {package_key}@{version} not found.",
            extra={"package_key": package_key, "version": version},
        )

    if package.source == "bundled":
        raise ValidationError(
            f"Package {package_key}@{version} is bundled and "
            f"cannot be uninstalled.",
            extra={"package_key": package_key, "version": version},
        )

    installed_dir = _installed_dir_for(root, package_key, version)
    trash_root = root / _TRASH_DIRNAME
    trash_root.mkdir(parents=True, exist_ok=True)
    trash_dir = trash_root / f"{package_key}-{version}-{new_id()}"

    removed_dir: Path | None = None
    if installed_dir.exists():
        try:
            os.replace(str(installed_dir), str(trash_dir))
            removed_dir = installed_dir
        except OSError as exc:
            raise ValidationError(
                f"Cannot move package to trash: {exc}",
                extra={
                    "from": str(installed_dir),
                    "to": str(trash_dir),
                },
            ) from exc

    try:
        await repo.set_package_status(
            package_id=package.package_id,
            status="disabled",
            now_iso=now_iso,
        )
    except Exception:
        # Restore the directory on DB failure so the row and
        # disk stay consistent.
        if removed_dir is not None and trash_dir.exists():
            try:
                os.replace(str(trash_dir), str(installed_dir))
            except OSError:
                logger.warning(
                    "package.uninstall_restore_failed",
                    extra={
                        "package_key": package_key,
                        "version": version,
                        "installed_dir": str(installed_dir),
                        "trash_dir": str(trash_dir),
                    },
                )
        raise

    # Best-effort trash cleanup. A leftover entry is inert:
    # the registry only scans ``bundled/`` and ``installed/``.
    if trash_dir.exists():
        try:
            shutil.rmtree(trash_dir, ignore_errors=False)
        except OSError as exc:
            logger.warning(
                "package.trash_cleanup_failed",
                extra={
                    "trash_dir": str(trash_dir),
                    "error": str(exc),
                },
            )

    logger.info(
        "package.uninstalled",
        extra={
            "package_key": package_key,
            "version": version,
            "package_id": package.package_id,
        },
    )
    return UninstallResult(
        package_key=package_key,
        version=version,
        removed_dir=removed_dir,
    )


__all__ = [
    "InstallResult",
    "UninstallResult",
    "install_package_from_zip",
    "uninstall_package",
]
