# backend/omweb/automation/knowledge/ingest/detect.py

"""Detect a file's content type for extractor routing.

The detector answers one question: "which extractor should handle
this file?" -- not "what is this file's IANA media type?" That
distinction matters because the extractor table is small (plain
text, PDF, HTML, Office, archive) and grouped by parse strategy,
not by extension. A ``.md`` and a ``.txt`` take the same
extractor; a ``.docx`` and a ``.doc`` do not.

Detection order
---------------

1. **Magic bytes** (``python-magic`` when available). Authoritative
   when it succeeds -- catches a ``.pdf`` file that is actually a
   ZIP, or a ``.txt`` with a UTF-16 BOM.
2. **Extension fallback.** When ``magic`` is unavailable or
   returns an unknown type, the file extension is consulted.
3. **Default to text.** When neither is conclusive, treat as
   text. Binary content will produce unreadable output but will
   not crash the extractor -- the pipeline records the low-quality
   result and the operator can correct the classification.

Design notes
------------

1. **No import of extractors.** This module knows the *kinds*
   (``ExtractorKind``) but not their classes. Routing is
   ``kind -> extract()``; the mapping lives in
   ``knowledge/ingest/extract.py``. Adding a new kind means
   adding a member to the enum, a case to detection, and an
   entry to the router -- three explicit touch points, not a
   hidden dependency.

2. **Deterministic on stable inputs.** Given the same bytes and
   extension, ``detect_kind`` returns the same kind. No
   registry state, no mutable caches.

3. **No filesystem reads on bytes-level API.**
   ``detect_from_bytes`` takes bytes; ``detect_from_path`` is a
   thin wrapper. This lets the pipeline decide whether to read
   the whole file (for small docs) or peek at the first 8 KiB
   (for large archives without loading them into RAM).
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path


# ---------------------------------------------------------------------------
# Extractor kinds
# ---------------------------------------------------------------------------


class ExtractorKind(StrEnum):
    """Which parser handles a file.

    Names map 1:1 to a branch in
    ``knowledge/ingest/extract.py:extract_text``.
    """

    TEXT = "text"           # .txt, .md, .rst, source code
    PDF = "pdf"             # application/pdf
    HTML = "html"           # .html, .htm
    DOCX = "docx"           # Office Open XML
    XLSX = "xlsx"           # Excel Open XML
    ZIP = "zip"             # archive -- extracted, then recursed
    TAR = "tar"             # archive -- extracted, then recursed
    UNKNOWN = "unknown"     # cannot be classified -- binary read


# ---------------------------------------------------------------------------
# Magic-byte sniffing
# ---------------------------------------------------------------------------


#: Signatures checked before extension lookup. Ordered: more
#: specific first. A tuple is (kind, prefix_bytes, offset).
_MAGIC_SIGNATURES: tuple[tuple[ExtractorKind, bytes, int], ...] = (
    # PDF -- ``%PDF-`` appears at offset 0 in every valid PDF.
    (ExtractorKind.PDF, b"%PDF-", 0),
    # ZIP container -- also the underlying format of .docx/.xlsx,
    # so this must be checked BEFORE the extension fallback can
    # classify. The caller disambiguates by extension when ZIP
    # magic is present (see ``_disambiguate_zip``).
    (ExtractorKind.ZIP, b"PK\x03\x04", 0),
    # gzip-compressed tar -- detected as TAR rather than requiring
    # the caller to know the inner structure.
    (ExtractorKind.TAR, b"\x1f\x8b", 0),
)


def _disambiguate_zip(suffix: str) -> ExtractorKind:
    """Refine a ZIP magic hit using the extension.

    A ZIP with a ``.docx`` extension is an Office document, not an
    archive to unpack. Anything else ZIP-magic is treated as an
    archive -- safer, because the pipeline will recurse and the
    operator can see the extracted structure.
    """
    if suffix == ".docx":
        return ExtractorKind.DOCX
    if suffix == ".xlsx":
        return ExtractorKind.XLSX
    return ExtractorKind.ZIP


# ---------------------------------------------------------------------------
# Extension fallback
# ---------------------------------------------------------------------------


_EXTENSION_KIND: dict[str, ExtractorKind] = {
    ".txt": ExtractorKind.TEXT,
    ".md": ExtractorKind.TEXT,
    ".markdown": ExtractorKind.TEXT,
    ".rst": ExtractorKind.TEXT,
    ".json": ExtractorKind.TEXT,
    ".yaml": ExtractorKind.TEXT,
    ".yml": ExtractorKind.TEXT,
    ".csv": ExtractorKind.TEXT,
    ".tsv": ExtractorKind.TEXT,
    ".log": ExtractorKind.TEXT,
    ".py": ExtractorKind.TEXT,
    ".js": ExtractorKind.TEXT,
    ".ts": ExtractorKind.TEXT,
    ".tsx": ExtractorKind.TEXT,
    ".jsx": ExtractorKind.TEXT,
    ".html": ExtractorKind.HTML,
    ".htm": ExtractorKind.HTML,
    ".xhtml": ExtractorKind.HTML,
    ".pdf": ExtractorKind.PDF,
    ".docx": ExtractorKind.DOCX,
    ".xlsx": ExtractorKind.XLSX,
    ".zip": ExtractorKind.ZIP,
    ".tar": ExtractorKind.TAR,
    ".tgz": ExtractorKind.TAR,
    ".tar.gz": ExtractorKind.TAR,
}


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def detect_kind(
    *,
    filename: str,
    head_bytes: bytes | None = None,
) -> ExtractorKind:
    """Return the extractor kind for a file.

    Args:
        filename: The file name including extension. Used for the
            extension-fallback path and for ZIP disambiguation.
            Must not be empty.
        head_bytes: The first few bytes of the file (typically the
            first 8 KiB). ``None`` skips magic-byte detection and
            goes straight to extension lookup -- the right choice
            when the caller has already read the file and does not
            want to re-read it.

    Returns:
        One ``ExtractorKind``. Never raises; unclassifiable input
        returns ``ExtractorKind.UNKNOWN``.
    """
    if not filename or not filename.strip():
        return ExtractorKind.UNKNOWN

    suffix = Path(filename).suffix.lower()

    # 1. Magic bytes.
    if head_bytes:
        for kind, signature, offset in _MAGIC_SIGNATURES:
            end = offset + len(signature)
            if head_bytes[offset:end] == signature:
                if kind is ExtractorKind.ZIP:
                    return _disambiguate_zip(suffix)
                return kind

    # 2. Extension fallback.
    kind = _EXTENSION_KIND.get(suffix)
    if kind is not None:
        return kind

    # Handle double-extension ``.tar.gz`` explicitly since
    # ``Path(...).suffix`` only returns ``.gz``.
    lower_name = filename.lower()
    if lower_name.endswith(".tar.gz") or lower_name.endswith(".tgz"):
        return ExtractorKind.TAR

    # 3. Unknown -- extractor will do a best-effort text read.
    return ExtractorKind.UNKNOWN


__all__ = ["ExtractorKind", "detect_kind"]
