# backend/omweb/automation/knowledge/chunking.py

"""Heading-aware Markdown chunking for the knowledge index.

Splits a Markdown document into chunks that fit within a target
character budget while preserving heading structure. Chunks are
used as FTS5 rows and (Phase 8) as embedding units -- both need
them to be self-contained enough to be useful without
surrounding context.

Design notes
------------

1. **Heading-first, then size.**

   The splitter prefers to break at heading boundaries. A doc
   with ``## Section A`` and ``## Section B`` produces at least
   one chunk per section, even when a section is under the
   target size. This preserves the section's semantic identity,
   which matters for prompt citation ("from the Deployment
   section...").

   When a single section is larger than the target size, it is
   further split by paragraph (double newline). If a single
   paragraph still exceeds the target, it is split by fixed-size
   slices.

2. **No overlap in Phase 7.**

   Overlapping chunks waste tokens and duplicate results in
   FTS5. Embedding-based retrieval (Phase 8) may motivate a
   small overlap to preserve context across boundaries, but
   FTS5 is a bag-of-words match and does not benefit. Add
   overlap when we add embeddings, not before.

3. **Every chunk carries a heading when possible.**

   When a chunk falls under a heading (from the nearest
   preceding ``# ...`` line), that heading is stored on the
   chunk. Chunks that predate the first heading get
   ``heading=None``. The heading becomes part of the FTS5
   content so it participates in search.

4. **Character-count based, not token-count based.**

   We do not have a tokenizer available at chunk time (the
   model's tokenizer varies by provider). Character count with
   a conservative factor (4 chars/token) over-estimates token
   length, which is the safe direction -- chunks that fit in
   chars will fit in tokens.

5. **Deterministic output for a given (content, target_chars).**

   No randomness, no timestamps, no floating-point averages.
   Two runs on the same input produce byte-identical chunks.
   This makes reindexing cheap: only docs whose hash changed
   produce new chunk sets.
"""

from __future__ import annotations

from dataclasses import dataclass


#: Default target chunk size in characters. 2000 chars is roughly
#: 500 tokens for English, 700-800 for Arabic. Fits comfortably
#: in every model's context; leaves room for the surrounding
#: prompt structure.
DEFAULT_TARGET_CHARS: int = 2000

#: Absolute minimum chunk size. Chunks below this are merged with
#: their neighbor rather than stored as isolated rows -- a 20-char
#: chunk is more noise than signal in FTS5.
_MIN_CHUNK_CHARS: int = 100


@dataclass(frozen=True, slots=True)
class Chunk:
    """One chunk of a Markdown document.

    Attributes:
        index: 0-based position within the document.
        heading: The nearest preceding heading line, INCLUDING
            its ``#`` markers (e.g. ``"## Deployment"``), or
            ``None`` when the chunk predates the first heading.
            The markers are kept so the heading can be rendered
            verbatim in a citation and so future UI code can
            reuse it as a display string without re-parsing.
        content: The chunk's text content, WITHOUT the heading
            line. The heading is stored separately so it can be
            highlighted in the UI without duplicating it in
            search results.
        char_count: ``len(content)``, computed once so downstream
            consumers do not re-measure.
    """

    index: int
    heading: str | None
    content: str
    char_count: int


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def chunk_markdown(
    content: str,
    *,
    target_chars: int = DEFAULT_TARGET_CHARS,
) -> list[Chunk]:
    """Split ``content`` into ``Chunk`` instances.

    Args:
        content: The Markdown source. May be empty (returns ``[]``).
        target_chars: Soft upper bound on chunk size in
            characters. Chunks may exceed this only when a
            single paragraph does, and only by the width of the
            split slice.

    Returns:
        A list of chunks, ordered by ``index``. Never ``None``.
        Empty list when ``content`` is empty or whitespace-only.
    """
    if not content or not content.strip():
        return []
    if target_chars <= _MIN_CHUNK_CHARS:
        # Reject pathological settings. The caller is passing
        # a bad target -- raise rather than silently producing
        # hundreds of tiny chunks.
        raise ValueError(
            f"target_chars must be > {_MIN_CHUNK_CHARS}, "
            f"got {target_chars!r}"
        )

    # Split into (heading, section_body) blocks.
    blocks = _split_by_headings(content)

    # Break oversized blocks further, then merge undersized ones.
    expanded: list[tuple[str | None, str]] = []
    for heading, body in blocks:
        pieces = _split_oversized(body, target_chars)
        for piece in pieces:
            expanded.append((heading, piece))

    merged = _merge_undersized(expanded, _MIN_CHUNK_CHARS)

    chunks: list[Chunk] = []
    for idx, (heading, body) in enumerate(merged):
        cleaned_body = body.strip()
        if not cleaned_body:
            continue
        chunks.append(
            Chunk(
                index=len(chunks),
                heading=heading,
                content=cleaned_body,
                char_count=len(cleaned_body),
            )
        )
    return chunks


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------


def _split_by_headings(
    content: str,
) -> list[tuple[str | None, str]]:
    """Split ``content`` at heading boundaries.

    Returns a list of ``(heading_text, body)`` tuples. When the
    doc has no headings, returns a single ``(None, content)``
    block. The heading text is the FULL heading line content
    (including the leading ``#`` markers) so the display layer
    can render it faithfully.

    ATX headings (``#``, ``##``, ...) and setext headings
    (``===`` and ``---`` underlines) are both recognised, since
    Markdown allows either.
    """
    lines = content.splitlines()
    blocks: list[tuple[str | None, str]] = []
    current_heading: str | None = None
    current_lines: list[str] = []

    def _flush() -> None:
        if current_lines:
            body = "\n".join(current_lines)
            blocks.append((current_heading, body))
            current_lines.clear()

    for i, line in enumerate(lines):
        stripped = line.strip()

        # ATX heading: one or more '#' followed by a space.
        if stripped.startswith("#") and (
            len(stripped) == stripped.count("#")
            or stripped[len(stripped) - len(stripped.lstrip("#"))]
            == " "
        ):
            _flush()
            current_heading = stripped
            continue

        # Setext heading: previous line becomes a heading if the
        # CURRENT line is all '=' or all '-'.
        if (
            current_lines
            and stripped
            and (
                set(stripped) == {"="}
                or set(stripped) == {"-"}
            )
            and len(stripped) >= 3
        ):
            heading_text = current_lines.pop().strip()
            if heading_text:
                _flush()
                current_heading = heading_text
                continue

        current_lines.append(line)

    _flush()
    if not blocks:
        # No headings in the doc.
        return [(None, content)]
    return blocks


def _split_oversized(
    body: str, target_chars: int
) -> list[str]:
    """Split ``body`` into pieces <= ``target_chars``.

    Splits at paragraph boundaries first (double newline). If a
    single paragraph still exceeds the target, splits it by
    fixed-size slices (no sentence-boundary detection -- Phase 7
    accepts mid-sentence cuts in the rare pathological case).
    """
    body = body.strip()
    if not body:
        return []
    if len(body) <= target_chars:
        return [body]

    paragraphs = [p for p in body.split("\n\n") if p.strip()]
    pieces: list[str] = []
    current = ""
    for para in paragraphs:
        para = para.strip()
        if not para:
            continue
        # Paragraph itself exceeds target -> flush current,
        # then slice the paragraph.
        if len(para) > target_chars:
            if current:
                pieces.append(current)
                current = ""
            for i in range(0, len(para), target_chars):
                pieces.append(para[i : i + target_chars])
            continue
        # Fits with the current paragraph?
        candidate = f"{current}\n\n{para}" if current else para
        if len(candidate) <= target_chars:
            current = candidate
        else:
            if current:
                pieces.append(current)
            current = para
    if current:
        pieces.append(current)
    return pieces


def _merge_undersized(
    blocks: list[tuple[str | None, str]],
    min_chars: int,
) -> list[tuple[str | None, str]]:
    """Merge consecutive undersized blocks with the same heading.

    A block below ``min_chars`` is merged into the PREVIOUS block
    of the same heading when possible, otherwise into the NEXT
    block of the same heading. Blocks with different headings
    are never merged (they represent distinct sections).
    """
    if not blocks:
        return []

    merged: list[tuple[str | None, str]] = []
    pending: tuple[str | None, str] | None = None

    for heading, body in blocks:
        body = body.strip()
        if not body:
            continue
        if pending is None:
            pending = (heading, body)
            continue
        if len(body) < min_chars and pending[0] == heading:
            pending = (heading, pending[1] + "\n\n" + body)
        else:
            merged.append(pending)
            pending = (heading, body)
    if pending is not None:
        merged.append(pending)
    return merged


__all__ = ["Chunk", "DEFAULT_TARGET_CHARS", "chunk_markdown"]
