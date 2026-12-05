# backend/omweb/automation/knowledge/ingest/extract.py

"""Extract plain text from any supported file kind.

The pipeline's job is to feed ``ingest_document`` a ``str``. The
extractor's job is to produce that ``str`` from arbitrary bytes.
The two are separated so the pipeline does not have to grow a
new branch every time a new file type is supported -- the router
in this module is the single dispatch point.

Contract
--------

Every extractor:

  * Returns a ``str``. Never returns bytes, never raises on
    malformed input -- degraded output ("[PDF extraction
    failed: ...]") is preferred to an exception that would abort
    the whole sync.
  * Preserves line structure where possible. Markdown, HTML
    (via ``strip_html``), and plain text all keep paragraph
    boundaries; PDF gives best-effort page breaks.
  * Is idempotent for identical bytes.

Failure mode
------------

An extractor never raises out of ``extract_text``. Missing
optional dependency, corrupt file, unsupported sub-format --
all produce a short marker in the output text. This is
deliberate: the pipeline wants to index SOMETHING for every
file it sees, so a downstream search at least returns "there is
a file with this name" rather than a silent absence.

The caller decides whether a marker-laden extraction counts as
success or failure; ``ExtractResult.degraded`` reports that.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

from omweb.automation.knowledge.ingest.detect import ExtractorKind
from omweb.automation.shared.security.sanitize import (
    normalize_unicode,
    strip_html,
)


logger = logging.getLogger(
    "omweb.automation.knowledge.ingest.extract"
)


#: Hard cap on extracted text. Even a legitimately large manual
#: does not need more than ~10 MB in the index; beyond that the
#: chunker will produce hundreds of chunks for a single file,
#: which degrades retrieval quality.
_MAX_EXTRACT_CHARS = 10_000_000


# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ExtractResult:
    """Outcome of extracting one file.

    Attributes:
        text: The extracted plain text (may be empty).
        degraded: True when the extractor had to fall back to a
            best-effort path (missing dep, corrupt structure).
            Callers can record this in the doc's metadata to
            surface "the index for this file is unreliable".
        error: Human-readable reason when ``degraded`` is True;
            ``None`` otherwise.
    """

    text: str
    degraded: bool = False
    error: str | None = None


# ---------------------------------------------------------------------------
# HTML extraction
# ---------------------------------------------------------------------------


class _TextHTMLParser(HTMLParser):
    """Collect only the text content of a document.

    Deliberately minimal: no CSS, no scripts, no attributes. The
    resulting text is what a human would read on the rendered
    page, joined by single newlines. Whitespace runs are not
    collapsed here -- the chunker handles that downstream.
    """

    #: Tags whose content must be skipped entirely (script
    #: bodies, style bodies, SVG inlines).
    _SKIP_TAGS = frozenset({"script", "style", "svg", "head"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._depth_skip = 0

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag.lower() in self._SKIP_TAGS:
            self._depth_skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in self._SKIP_TAGS and self._depth_skip > 0:
            self._depth_skip -= 1

    def handle_data(self, data: str) -> None:
        if self._depth_skip == 0 and data:
            self._parts.append(data)

    def get_text(self) -> str:
        return "".join(self._parts)


# ---------------------------------------------------------------------------
# Extractors
# ---------------------------------------------------------------------------


def _extract_text(data: bytes) -> ExtractResult:
    """Decode UTF-8 (with replacement), normalize unicode."""
    try:
        text = data.decode("utf-8", errors="replace")
    except Exception as exc:  # pragma: no cover -- UTF-8 cannot raise
        return ExtractResult(
            text="",
            degraded=True,
            error=f"UTF-8 decode failed: {exc}",
        )
    return ExtractResult(text=normalize_unicode(text))


def _extract_html(data: bytes) -> ExtractResult:
    """Parse HTML and keep only the visible text."""
    try:
        raw = data.decode("utf-8", errors="replace")
    except Exception as exc:  # pragma: no cover
        return ExtractResult(
            text="",
            degraded=True,
            error=f"HTML decode failed: {exc}",
        )
    parser = _TextHTMLParser()
    try:
        parser.feed(raw)
    except Exception as exc:
        # Fall back to the regex-based stripper if the HTML
        # parser fails on malformed input. That won't recurse
        # through nested tags but at least returns something.
        return ExtractResult(
            text=normalize_unicode(strip_html(raw)),
            degraded=True,
            error=f"HTML parse failed: {exc}",
        )
    return ExtractResult(text=normalize_unicode(parser.get_text()))


def _extract_pdf(data: bytes) -> ExtractResult:
    """Extract text from a PDF using ``pypdf`` when available."""
    try:
        import io

        from pypdf import PdfReader  # type: ignore[import-untyped]
    except ImportError:
        return ExtractResult(
            text="",
            degraded=True,
            error=(
                "PDF extraction requires the 'pypdf' package "
                "(pip install pypdf)."
            ),
        )

    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:
        return ExtractResult(
            text="",
            degraded=True,
            error=f"PDF parse failed: {exc}",
        )

    parts: list[str] = []
    try:
        for i, page in enumerate(reader.pages):
            try:
                page_text = page.extract_text() or ""
            except Exception as exc:
                logger.warning(
                    "ingest.extract.pdf_page_failed",
                    extra={"page_index": i, "error": str(exc)},
                )
                continue
            if page_text.strip():
                parts.append(page_text)
    except Exception as exc:
        return ExtractResult(
            text=normalize_unicode("\n\n".join(parts)),
            degraded=True,
            error=f"PDF iteration stopped early: {exc}",
        )

    return ExtractResult(
        text=normalize_unicode("\n\n".join(parts)),
    )


def _extract_docx(data: bytes) -> ExtractResult:
    """Extract text from a DOCX using ``python-docx`` when available."""
    try:
        import io

        from docx import Document  # type: ignore[import-untyped]
    except ImportError:
        return ExtractResult(
            text="",
            degraded=True,
            error=(
                "DOCX extraction requires the 'python-docx' "
                "package (pip install python-docx)."
            ),
        )

    try:
        doc = Document(io.BytesIO(data))
    except Exception as exc:
        return ExtractResult(
            text="",
            degraded=True,
            error=f"DOCX parse failed: {exc}",
        )

    parts: list[str] = []
    for para in doc.paragraphs:
        if para.text and para.text.strip():
            parts.append(para.text)
    return ExtractResult(
        text=normalize_unicode("\n\n".join(parts)),
    )


def _extract_xlsx(data: bytes) -> ExtractResult:
    """Extract cell text from an XLSX using ``openpyxl``."""
    try:
        import io

        from openpyxl import load_workbook  # type: ignore[import-untyped]
    except ImportError:
        return ExtractResult(
            text="",
            degraded=True,
            error=(
                "XLSX extraction requires the 'openpyxl' package "
                "(pip install openpyxl)."
            ),
        )

    try:
        wb = load_workbook(
            io.BytesIO(data), read_only=True, data_only=True
        )
    except Exception as exc:
        return ExtractResult(
            text="",
            degraded=True,
            error=f"XLSX parse failed: {exc}",
        )

    parts: list[str] = []
    try:
        for sheet in wb.worksheets:
            parts.append(f"# Sheet: {sheet.title}")
            for row in sheet.iter_rows(values_only=True):
                line = "\t".join(
                    str(c) for c in row if c is not None
                )
                if line.strip():
                    parts.append(line)
    finally:
        try:
            wb.close()
        except Exception:
            pass

    return ExtractResult(
        text=normalize_unicode("\n".join(parts)),
    )


def _extract_unknown(data: bytes) -> ExtractResult:
    """Best-effort text decode for unclassifiable files."""
    # Try UTF-8 first. If the result contains many replacement
    # characters relative to length, the file is almost certainly
    # binary and we mark it degraded.
    try:
        text = data.decode("utf-8", errors="replace")
    except Exception as exc:  # pragma: no cover
        return ExtractResult(
            text="",
            degraded=True,
            error=f"decode failed: {exc}",
        )
    if not text:
        return ExtractResult(text="")
    replacement_ratio = text.count("\ufffd") / max(len(text), 1)
    if replacement_ratio > 0.05:
        return ExtractResult(
            text="",
            degraded=True,
            error=(
                "binary content with "
                f"{replacement_ratio:.1%} replacement chars"
            ),
        )
    normalized = normalize_unicode(text)
    # Second degradation signal: the input had content but
    # sanitization stripped it all (only control bytes /
    # zero-width / NUL). UTF-8 technically decodes those, but
    # they carry no textual meaning -- a file consisting of
    # `\x00\x01\x02...` is binary that happened to be UTF-8
    # decodable. Mark degraded so the doc's metadata records
    # that this file yielded no indexable content.
    if not normalized.strip() and text.strip():
        return ExtractResult(
            text="",
            degraded=True,
            error=(
                "content stripped during sanitization "
                "(likely binary control bytes)"
            ),
        )
    return ExtractResult(text=normalized)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def extract_text(
    kind: ExtractorKind,
    data: bytes,
) -> ExtractResult:
    """Extract plain text from ``data`` according to ``kind``.

    Archives (ZIP, TAR) are NOT expanded here -- use
    ``knowledge/ingest/archive.py:extract_archive`` for that.
    Archive members are extracted individually, then routed
    back through this function based on their own detected
    kind.
    """
    if len(data) == 0:
        return ExtractResult(text="")

    if kind is ExtractorKind.TEXT:
        return _extract_text(data)
    if kind is ExtractorKind.HTML:
        return _extract_html(data)
    if kind is ExtractorKind.PDF:
        return _extract_pdf(data)
    if kind is ExtractorKind.DOCX:
        return _extract_docx(data)
    if kind is ExtractorKind.XLSX:
        return _extract_xlsx(data)
    if kind is ExtractorKind.UNKNOWN:
        return _extract_unknown(data)
    if kind in (ExtractorKind.ZIP, ExtractorKind.TAR):
        return ExtractResult(
            text="",
            degraded=True,
            error=(
                f"{kind.value} is an archive -- use "
                f"extract_archive(), not extract_text()."
            ),
        )
    return ExtractResult(
        text="",
        degraded=True,
        error=f"Unhandled extractor kind: {kind.value}",
    )


def extract_from_path(path: Path | str) -> ExtractResult:
    """Read ``path`` from disk and extract its text.

    Convenience wrapper: detects the kind from the file's bytes
    (magic sniffing) plus extension, reads the file, and
    delegates to ``extract_text``. Files larger than
    ``_MAX_EXTRACT_CHARS`` are truncated at the source -- reading
    a 100 MB PDF into memory is never correct.
    """
    p = Path(path)
    try:
        with p.open("rb") as fh:
            head = fh.read(8192)
            kind = ExtractorKind.UNKNOWN
            from omweb.automation.knowledge.ingest.detect import (
                detect_kind,
            )
            kind = detect_kind(
                filename=p.name, head_bytes=head
            )
            # Seek back to the start and read at most what we
            # want. ``read()`` after ``seek(0)`` reads the whole
            # file; cap via a size check.
            fh.seek(0)
            stat_size = p.stat().st_size
            if stat_size > _MAX_EXTRACT_CHARS * 4:
                # 4 bytes/char is the max UTF-8 ratio; anything
                # larger we refuse to load whole.
                return ExtractResult(
                    text="",
                    degraded=True,
                    error=(
                        f"file is {stat_size} bytes, larger than "
                        f"the {_MAX_EXTRACT_CHARS * 4}-byte "
                        f"extraction cap"
                    ),
                )
            data = fh.read()
    except OSError as exc:
        return ExtractResult(
            text="",
            degraded=True,
            error=f"Cannot read {p}: {exc}",
        )

    result = extract_text(kind, data)
    if len(result.text) > _MAX_EXTRACT_CHARS:
        return ExtractResult(
            text=result.text[:_MAX_EXTRACT_CHARS],
            degraded=result.degraded,
            error=result.error,
        )
    return result


__all__ = ["ExtractResult", "extract_from_path", "extract_text"]
