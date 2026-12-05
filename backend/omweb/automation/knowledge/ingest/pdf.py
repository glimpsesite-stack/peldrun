# backend/omweb/automation/knowledge/ingest/pdf.py

"""Thin PDF-specific helpers on top of ``extract.py``.

The heavy lifting lives in ``extract.py:_extract_pdf``. This
module adds two things the ingest pipeline needs beyond simple
text extraction:

  * **Page-count introspection** -- before deciding whether to
    ingest a PDF at all, the pipeline can check its size in
    pages. A 5000-page scan is not worth indexing; a 20-page
    manual is.
  * **Metadata extraction** -- title, author, and creation date
    are useful for the knowledge doc's display in the UI.

Both operations are best-effort: a corrupt PDF returns zeros /
empty metadata rather than raising. This preserves the "index
something" invariant.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field


#: Threshold above which the pipeline skips PDF ingestion.
#: A document this large is almost always a scan or a manual
#: with images; the text-index approach handles neither well.
DEFAULT_MAX_PAGES: int = 500


@dataclass(frozen=True, slots=True)
class PdfInfo:
    """Best-effort PDF introspection result.

    Attributes:
        page_count: Total pages, 0 when unreadable.
        is_encrypted: True when the PDF requires a password.
        title: ``/Title`` metadata, if present.
        author: ``/Author`` metadata, if present.
        readable: False when the PDF could not be parsed at all.
    """

    page_count: int
    is_encrypted: bool = False
    title: str | None = None
    author: str | None = None
    readable: bool = True
    extra: dict[str, str] = field(default_factory=dict)


def inspect_pdf(data: bytes) -> PdfInfo:
    """Introspect a PDF without extracting its full text.

    Returns a ``PdfInfo`` describing the file. Unreadable or
    malformed PDFs return ``readable=False`` with conservative
    defaults, never raise.

    Requires ``pypdf`` to be installed; without it, returns
    ``readable=False`` with an explanatory marker in ``extra``.
    """
    try:
        from pypdf import PdfReader  # type: ignore[import-untyped]
    except ImportError:
        return PdfInfo(
            page_count=0,
            readable=False,
            extra={
                "error": (
                    "pypdf not installed -- install it to enable "
                    "PDF ingestion."
                )
            },
        )

    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:
        return PdfInfo(
            page_count=0,
            readable=False,
            extra={"error": f"parse failed: {exc}"},
        )

    encrypted = False
    try:
        if reader.is_encrypted:
            encrypted = True
            try:
                # Try the empty password first -- PDFs marked
                # "encrypted" sometimes use an empty password
                # for editing restrictions only.
                reader.decrypt("")
            except Exception as exc:
                return PdfInfo(
                    page_count=0,
                    is_encrypted=True,
                    readable=False,
                    extra={
                        "error": f"decrypt failed: {exc}"
                    },
                )
    except Exception:
        # ``is_encrypted`` attribute not present in some
        # pypdf versions; assume not encrypted.
        pass

    try:
        page_count = len(reader.pages)
    except Exception as exc:
        return PdfInfo(
            page_count=0,
            is_encrypted=encrypted,
            readable=False,
            extra={"error": f"page count failed: {exc}"},
        )

    title: str | None = None
    author: str | None = None
    try:
        meta = reader.metadata or {}
        raw_title = meta.get("/Title") if hasattr(meta, "get") else None
        raw_author = meta.get("/Author") if hasattr(meta, "get") else None
        if isinstance(raw_title, str):
            title = raw_title.strip() or None
        if isinstance(raw_author, str):
            author = raw_author.strip() or None
    except Exception:
        pass

    return PdfInfo(
        page_count=page_count,
        is_encrypted=encrypted,
        title=title,
        author=author,
        readable=True,
    )


def is_pdf_too_large(
    data: bytes, *, max_pages: int = DEFAULT_MAX_PAGES
) -> bool:
    """Convenience: is this PDF above the pipeline's page cap?

    Returns ``False`` for unreadable PDFs -- the caller should
    decide whether to accept unreadable files, not have that
    decision baked into a boolean helper.
    """
    info = inspect_pdf(data)
    if not info.readable:
        return False
    return info.page_count > max_pages


__all__ = [
    "DEFAULT_MAX_PAGES",
    "PdfInfo",
    "inspect_pdf",
    "is_pdf_too_large",
]
