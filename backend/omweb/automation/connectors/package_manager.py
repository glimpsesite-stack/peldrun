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

#: Canonical location of the bundled manifests IN THE SOURCE TREE.
#:
#: This is `backend/omweb/automation/connectors/bundled/` — where the
#: platform's built-in connectors live in the repository. The registry
#: scans ``<packages_root>/bundled/`` (a DIFFERENT location under
#: STORAGE_ROOT) and has no way to reach this directory. The bootstrap
#: function must mirror the two so a fresh install boots with the
#: bundled connectors discoverable.
_SOURCE_BUNDLED_DIR = Path(__file__).resolve().parent / "bundled"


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


def _ensure_bundled_mirrored(packages_root: Path) -> int:
    """Copy bundled manifests from the source tree into ``packages_root``.

    The registry only sees manifests that live under
    ``<packages_root>/bundled/``. But the source tree ships them at
    ``<package_manager.py location>/bundled/`` -- a totally different
    path the registry never looks at. This function bridges the two.

    Sync semantics (fixes "add bundled package after first boot"):

      * A package subdirectory is copied WHENEVER its source manifest
        hash differs from the destination manifest hash. Two
        consecutive runs with identical files are a no-op.
      * A source manifest that is NEW (never mirrored before) is
        ALWAYS copied, even if the destination directory exists --
        this is exactly the scenario that broke when MAX was added
        to the source tree AFTER email+telegram were already seeded
        on a user's install.
      * A source manifest that was EDITED in place (like a batch
        repair) is copied on the next boot, replacing the stale
        destination copy. This keeps the mirror in sync with the
        code the operator is actually running.
      * Non-manifest files (``connector.py``, helper modules) are
        copied too, via ``dirs_exist_ok=True`` which merges without
        deleting. If the source has additional files that the
        destination lacks, they are added; if the destination has
        extra files (an operator's local experiment), they are
        preserved.

    Returns the number of package subdirectories actually copied
    (zero on every run once the mirror is in sync).
    """
    if not _SOURCE_BUNDLED_DIR.is_dir():
        logger.warning(
            "connector.bundled.source_dir_missing",
            extra={"path": str(_SOURCE_BUNDLED_DIR)},
        )
        return 0

    dest_root = packages_root / "bundled"
    dest_root.mkdir(parents=True, exist_ok=True)

    mirrored = 0
    for src_pkg in _SOURCE_BUNDLED_DIR.iterdir():
        if not src_pkg.is_dir():
            continue
        src_manifest = src_pkg / _MANIFEST_FILENAME
        if not src_manifest.is_file():
            continue

        dest_pkg = dest_root / src_pkg.name
        dest_manifest = dest_pkg / _MANIFEST_FILENAME

        # Hash-based change detection. This is the FIX for the
        # "add new bundled package after first boot" scenario:
        # without it, a destination manifest from an earlier
        # bootstrap silently prevented the new package from
        # ever reaching storage.
        if dest_manifest.is_file():
            try:
                src_hash = hashlib.sha256(
                    src_manifest.read_bytes()
                ).hexdigest()
                dst_hash = hashlib.sha256(
                    dest_manifest.read_bytes()
                ).hexdigest()
                if src_hash == dst_hash:
                    # Manifests match. Also verify that every
                    # file in the source package exists in the
                    # destination -- a previous partial copy
                    # (e.g. connector.py added after the
                    # manifest was first mirrored) would
                    # otherwise stay incomplete forever.
                    src_files = {
                        p.name
                        for p in src_pkg.iterdir()
                        if p.is_file()
                    }
                    dst_files = (
                        {
                            p.name
                            for p in dest_pkg.iterdir()
                            if p.is_file()
                        }
                        if dest_pkg.is_dir()
                        else set()
                    )
                    if src_files <= dst_files:
                        # Truly in sync -- nothing to do.
                        continue
            except OSError as exc:
                logger.warning(
                    "connector.bundled.hash_read_failed",
                    extra={
                        "package": src_pkg.name,
                        "error": str(exc),
                    },
                )
                # Fall through to copy -- safest default.

        try:
            shutil.copytree(src_pkg, dest_pkg, dirs_exist_ok=True)
            mirrored += 1
            logger.info(
                "connector.bundled.mirrored",
                extra={
                    "package": src_pkg.name,
                    "from": str(src_pkg),
                    "to": str(dest_pkg),
                },
            )
        except Exception as exc:
            logger.warning(
                "connector.bundled.mirror_failed",
                extra={
                    "package": src_pkg.name,
                    "error": str(exc),
                },
            )

    return mirrored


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

# ---------------------------------------------------------------------------
# Bundled package bootstrap
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BootstrapResult:
    """Result of one bootstrap pass over the bundled directory.

    Attributes:
        inserted: Number of new ``connector_packages`` rows added.
        updated: Number of rows whose ``source_hash`` changed (a
            bundled manifest was edited since the last bootstrap).
        skipped: Number of packages already present with a matching
            hash — no work needed.
    """

    inserted: int
    updated: int
    skipped: int


async def bootstrap_bundled_packages(
    *,
    session_factory,
    packages_root: Path,
    now_iso: str,
) -> BootstrapResult:
    """Ensure every bundled connector package has a ``connector_packages`` row.

    The registry (``ConnectorRegistry.scan``) can see the bundled
    manifests on disk, but ``GET /connectors`` reads from the
    ``connector_packages`` table — NOT from the filesystem. Without
    this function, the DB stays empty and bundled connectors never
    appear in the UI, even though their manifest.json files are
    present and valid.

    Behavior
    --------
    For each manifest discovered under ``<packages_root>/bundled/``:

      * If ``(package_key, version)`` does NOT exist in the DB —
        insert a new row with ``source="bundled"``, ``status="active"``,
        and the SHA-256 of the raw manifest bytes as ``source_hash``.
      * If it exists but the on-disk ``source_hash`` differs from
        the stored one, log a WARNING. We do NOT auto-update:
        ``source_hash`` is the tamper-detection contract (see
        ``registry.py`` §7.4). If the operator edited the manifest
        deliberately, the correct action is to re-install — this
        function is only for first-time bootstrap.
      * If it exists with a matching hash — no-op (idempotent).

    The manifest dict is read fresh from disk (not from the parsed
    DTO) so the stored ``manifest_json`` matches what the supervisor
    will read from the exact same file. This avoids any subtle
    divergence between the DTO's normalization and the raw JSON.

    Failure handling
    ----------------
    A single package's insert failure is logged at WARNING and
    counted in ``skipped``; the loop continues. This lets one
    malformed bundled package (an unusual scenario) be diagnosed
    without preventing the others from appearing in the UI.
    """
    # Lazy import — keeps ``package_manager`` importable in contexts
    # that never touch the registry (e.g. unit tests for
    # ``uninstall_package`` alone).
    import json

    from omweb.automation.adapters.persistence.repositories.connector_repo import (
        SqlConnectorRepository,
    )
    from omweb.automation.connectors.registry import ConnectorRegistry

    # Materialize the source-tree bundled manifests into
    # <packages_root>/bundled/ -- the ONLY location the registry
    # scans. Without this step, a fresh install boots with a
    # completely empty connector_packages table (the registry
    # finds nothing, so bootstrap finds nothing to insert).
    mirrored = _ensure_bundled_mirrored(packages_root)
    if mirrored > 0:
        logger.info(
            "Mirrored %d bundled connector package(s) into %s",
            mirrored,
            packages_root / "bundled",
        )

    registry = ConnectorRegistry(packages_root=packages_root)
    scan = await registry.scan()

    logger.info(
        "ConnectorRegistry scan: valid=%d, broken=%d",
        len(scan.valid),
        len(scan.broken),
    )
    for _broken in scan.broken:
        logger.warning(
            "connector.manifest.broken: %s (%s)",
            _broken.file_path,
            _broken.reason,
        )

    inserted = 0
    updated = 0
    skipped = 0

    for entry in scan.valid:
        if entry.source != "bundled":
            continue

        manifest = entry.manifest

        try:
            raw_bytes = entry.file_path.read_bytes()
            raw_manifest = json.loads(raw_bytes.decode("utf-8"))
        except Exception as exc:
            logger.warning(
                "bootstrap_bundled_packages.read_failed",
                extra={
                    "file": str(entry.file_path),
                    "error": str(exc),
                },
            )
            skipped += 1
            continue

        if not isinstance(raw_manifest, dict):
            logger.warning(
                "bootstrap_bundled_packages.invalid_manifest_shape",
                extra={
                    "file": str(entry.file_path),
                    "type": type(raw_manifest).__name__,
                },
            )
            skipped += 1
            continue

        display_name = (
            raw_manifest.get("name")
            or raw_manifest.get("id")
            or manifest.package_key
        )

        async with session_factory() as sess:
            repo = SqlConnectorRepository(sess)
            try:
                existing = await repo.find_package_by_key_version(
                    package_key=manifest.package_key,
                    version=manifest.version,
                )
            except Exception as exc:
                logger.warning(
                    "bootstrap_bundled_packages.lookup_failed",
                    extra={
                        "package_key": manifest.package_key,
                        "version": manifest.version,
                        "error": str(exc),
                    },
                )
                await sess.rollback()
                skipped += 1
                continue

            if existing is None:
                try:
                    await repo.add_package(
                        package_key=manifest.package_key,
                        version=manifest.version,
                        name=str(display_name),
                        manifest=raw_manifest,
                        source="bundled",
                        source_hash=entry.source_hash,
                        now_iso=now_iso,
                    )
                    await sess.commit()
                    inserted += 1
                    logger.info(
                        "bootstrap_bundled_packages.inserted",
                        extra={
                            "package_key": manifest.package_key,
                            "version": manifest.version,
                        },
                    )
                except Exception as exc:
                    logger.warning(
                        "bootstrap_bundled_packages.insert_failed",
                        extra={
                            "package_key": manifest.package_key,
                            "version": manifest.version,
                            "error": str(exc),
                        },
                    )
                    await sess.rollback()
                    skipped += 1
                continue

            # Existing row — check the hash.
            if existing.source_hash != entry.source_hash:
                logger.warning(
                    "bootstrap_bundled_packages.hash_mismatch",
                    extra={
                        "package_key": manifest.package_key,
                        "version": manifest.version,
                        "db_hash": existing.source_hash,
                        "disk_hash": entry.source_hash,
                        "hint": (
                            "Bundled manifest changed since install. "
                            "This is a tamper signal — the supervisor "
                            "will refuse to launch this package until "
                            "the DB hash is reconciled."
                        ),
                    },
                )
                updated += 1
            else:
                skipped += 1

    return BootstrapResult(
        inserted=inserted,
        updated=updated,
        skipped=skipped,
    )

__all__ = [
    "BootstrapResult",
    "bootstrap_bundled_packages",
    "InstallResult",
    "UninstallResult",
    "install_package_from_zip",
    "uninstall_package",
]
