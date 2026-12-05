# backend/omweb/automation/knowledge/ingest/archive.py

"""Safe extraction of ZIP/TAR archives for recursive ingestion.

The archive extractor is deliberately paranoid because archive
handling is a classic source of three exploits:

  * **Zip bombs** -- a small archive that expands to gigabytes.
  * **Path traversal** -- archive members with ``../`` segments
    that write outside the target directory.
  * **Symlink following** -- a member that points outside the
    target.

None of the three can affect the automation process if we never
write to disk, and we do not -- this extractor works entirely
in memory. That eliminates traversal and symlink risk by
construction; only zip bombs remain, and they are bounded by
explicit caps.

Design notes
------------

1. **In-memory, always.**
   Nothing is written to the filesystem. Members are yielded as
   ``(name, bytes)`` pairs. The caller (sync pipeline) reads
   each member's bytes, detects its kind, and recurses through
   the extractor.

2. **Three independent caps.**
   ``max_members``, ``max_member_bytes``, ``max_total_bytes``.
   All three are enforced as the archive is read; exceeding any
   one stops extraction and returns what was collected so far
   with ``truncated=True``. This is the "fail soft" policy --
   the operator gets whatever fit rather than a hard error.

3. **No recursion depth in the extractor.**
   Nested archives are the pipeline's problem, not this
   module's. ``extract_archive`` returns the immediate
   members; ``sync.py`` decides whether to recurse (and caps
   depth there, where the whole pass's budget is visible).

4. **Deterministic ordering.**
   Members are returned in archive order (whatever the archive
   lists), not sorted. This matches how most archives are
   packaged and keeps tests stable.
"""

from __future__ import annotations

import io
import logging
import tarfile
import zipfile
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Iterable


logger = logging.getLogger(
    "omweb.automation.knowledge.ingest.archive"
)


# ---------------------------------------------------------------------------
# Caps
# ---------------------------------------------------------------------------


DEFAULT_MAX_MEMBERS: int = 200
DEFAULT_MAX_MEMBER_BYTES: int = 5_000_000   # 5 MB per member
DEFAULT_MAX_TOTAL_BYTES: int = 50_000_000   # 50 MB total


# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ArchiveMember:
    """One file extracted from an archive."""

    name: str
    data: bytes
    size: int


@dataclass(frozen=True, slots=True)
class ArchiveExtractResult:
    """Outcome of extracting one archive.

    Attributes:
        members: Every member that passed the caps.
        truncated: True when a cap was hit before the archive
            was fully drained. Callers can show "showing first
            N of M" in the UI.
        truncation_reason: ``"members"``, ``"member_bytes"``,
            ``"total_bytes"``, or ``None``.
        skipped_members: Count of members that were dropped
            (oversize, directory entry, unsafe name). These are
            not errors -- just filtered.
        error: Human-readable error for completely unreadable
            archives; ``None`` on success.
    """

    members: tuple[ArchiveMember, ...] = field(
        default_factory=tuple
    )
    truncated: bool = False
    truncation_reason: str | None = None
    skipped_members: int = 0
    error: str | None = None


class ArchiveKind(StrEnum):
    ZIP = "zip"
    TAR = "tar"


# ---------------------------------------------------------------------------
# Sanity helpers
# ---------------------------------------------------------------------------


def _is_safe_member_name(name: str) -> bool:
    """Reject members whose name could escape a directory.

    Even though this module never writes to disk, rejecting
    traversal-y names keeps the ingested doc's filename
    meaningful ("../etc/passwd" would be a confusing doc name).
    """
    if not name or not name.strip():
        return False
    # Explicit path separators or drive letters -- reject.
    if "\\" in name or name.startswith("/"):
        return False
    # ``..`` segments in any position.
    segments = name.split("/")
    if any(seg == ".." for seg in segments):
        return False
    return True


# ---------------------------------------------------------------------------
# ZIP
# ---------------------------------------------------------------------------


def _extract_zip(
    data: bytes,
    *,
    max_members: int,
    max_member_bytes: int,
    max_total_bytes: int,
) -> ArchiveExtractResult:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        return ArchiveExtractResult(
            error=f"invalid zip: {exc}",
        )

    members: list[ArchiveMember] = []
    skipped = 0
    total_bytes = 0
    truncation_reason: str | None = None

    with archive:
        for info in archive.infolist():
            if info.is_dir():
                skipped += 1
                continue
            if not _is_safe_member_name(info.filename):
                skipped += 1
                continue
            if info.file_size > max_member_bytes:
                skipped += 1
                continue
            if total_bytes + info.file_size > max_total_bytes:
                truncation_reason = "total_bytes"
                break
            if len(members) >= max_members:
                truncation_reason = "members"
                break
            try:
                member_data = archive.read(info.filename)
            except Exception as exc:
                logger.warning(
                    "archive.zip_member_read_failed",
                    extra={
                        "member": info.filename,
                        "error": str(exc),
                    },
                )
                skipped += 1
                continue
            members.append(
                ArchiveMember(
                    name=info.filename,
                    data=member_data,
                    size=len(member_data),
                )
            )
            total_bytes += len(member_data)

    return ArchiveExtractResult(
        members=tuple(members),
        truncated=truncation_reason is not None,
        truncation_reason=truncation_reason,
        skipped_members=skipped,
    )


# ---------------------------------------------------------------------------
# TAR
# ---------------------------------------------------------------------------


def _extract_tar(
    data: bytes,
    *,
    max_members: int,
    max_member_bytes: int,
    max_total_bytes: int,
) -> ArchiveExtractResult:
    try:
        archive = tarfile.open(fileobj=io.BytesIO(data), mode="r:*")
    except tarfile.TarError as exc:
        return ArchiveExtractResult(
            error=f"invalid tar: {exc}",
        )

    members: list[ArchiveMember] = []
    skipped = 0
    total_bytes = 0
    truncation_reason: str | None = None

    with archive:
        for info in archive.getmembers():
            if not info.isfile():
                skipped += 1
                continue
            if not _is_safe_member_name(info.name):
                skipped += 1
                continue
            if info.size > max_member_bytes:
                skipped += 1
                continue
            if total_bytes + info.size > max_total_bytes:
                truncation_reason = "total_bytes"
                break
            if len(members) >= max_members:
                truncation_reason = "members"
                break
            try:
                fh = archive.extractfile(info)
                if fh is None:
                    skipped += 1
                    continue
                member_data = fh.read()
            except Exception as exc:
                logger.warning(
                    "archive.tar_member_read_failed",
                    extra={
                        "member": info.name,
                        "error": str(exc),
                    },
                )
                skipped += 1
                continue
            members.append(
                ArchiveMember(
                    name=info.name,
                    data=member_data,
                    size=len(member_data),
                )
            )
            total_bytes += len(member_data)

    return ArchiveExtractResult(
        members=tuple(members),
        truncated=truncation_reason is not None,
        truncation_reason=truncation_reason,
        skipped_members=skipped,
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def extract_archive(
    kind: ArchiveKind,
    data: bytes,
    *,
    max_members: int = DEFAULT_MAX_MEMBERS,
    max_member_bytes: int = DEFAULT_MAX_MEMBER_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
) -> ArchiveExtractResult:
    """Extract members from an archive with the three caps enforced.

    Never writes to disk. Never raises. A completely unreadable
    archive returns ``error`` set and ``members`` empty; a
    partially readable archive returns what fit and
    ``truncated=True``.
    """
    if not data:
        return ArchiveExtractResult(error="empty archive data")

    if kind is ArchiveKind.ZIP:
        return _extract_zip(
            data,
            max_members=max_members,
            max_member_bytes=max_member_bytes,
            max_total_bytes=max_total_bytes,
        )
    if kind is ArchiveKind.TAR:
        return _extract_tar(
            data,
            max_members=max_members,
            max_member_bytes=max_member_bytes,
            max_total_bytes=max_total_bytes,
        )
    return ArchiveExtractResult(
        error=f"unsupported archive kind: {kind}",
    )


def iter_members(
    result: ArchiveExtractResult,
) -> Iterable[ArchiveMember]:
    """Convenience iterator over members (skips the tuple wrapping)."""
    return iter(result.members)


__all__ = [
    "ArchiveExtractResult",
    "ArchiveKind",
    "ArchiveMember",
    "DEFAULT_MAX_MEMBER_BYTES",
    "DEFAULT_MAX_MEMBERS",
    "DEFAULT_MAX_TOTAL_BYTES",
    "extract_archive",
    "iter_members",
]
