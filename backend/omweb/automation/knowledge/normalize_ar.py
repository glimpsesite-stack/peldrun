# backend/omweb/automation/knowledge/normalize_ar.py

"""Arabic text normalization for the FTS5 knowledge index.

Pure functions, no I/O, no dependencies. Applied BEFORE inserting
content into ``knowledge_chunks`` and ``knowledge_fts``, and
BEFORE preparing an FTS5 MATCH query. This gives the pipeline a
single deterministic transformation shared by both write and read
paths, which is what makes cross-script search reliable.

Design notes
------------

1. **What we normalize.**

   Arabic has several orthographic variations that FTS5's
   ``unicode61`` tokenizer does NOT collapse:

   * Alef variants: `أ إ آ ٱ` -> `ا`
   * Yaa variants: `ى ئ` -> `ي`
   * Taa marbuta: `ة` -> `ه`
   * Tatweel (kashida): `ـ` -> removed
   * Harakat (short vowels): `\u064B-\u0652` -> removed
   * Presentation forms: normalized to base form via `unicodedata`

   The FTS5 tokenizer's ``remove_diacritics 2`` handles SOME of
   these, but its behavior differs between SQLite versions and
   does not cover presentation forms. Doing it ourselves is the
   only way to guarantee identical normalization on write and
   read across environments.

2. **What we do NOT normalize.**

   * Latin text -- passed through unchanged.
   * Emoji -- passed through.
   * Numbers -- passed through.
   * Punctuation -- passed through.

   FTS5 handles punctuation boundaries on its own; stripping it
   here would change the tokenization in a way we cannot predict.

3. **Idempotent.**

   ``normalize_arabic(normalize_arabic(x)) == normalize_arabic(x)``
   for all inputs. This is critical because the pipeline may
   re-normalize chunks during reindexing, and non-idempotent
   normalization would cause silent drift over time.

4. **Preserves length modulo the removed characters.**

   Not strictly required for correctness, but useful for
   debugging and for token estimation: after removing tatweel
   and harakat, the length only decreases by the exact count of
   removed characters. We never insert anything.
"""

from __future__ import annotations

import re
import unicodedata


#: Presentation forms that ``unicodedata.normalize("NFKC", ...)``
#: does NOT collapse to their base form (Arabic ligatures). Only
#: the ones that appear in real-world text are listed here.
_EXTRA_PRESENTATION_MAP: dict[str, str] = {
    "\ufb50": "ا",  # ARABIC LETTER ALEF WASLA ISOLATED FORM
    "\ufb51": "ا",  # ARABIC LETTER ALEF WASLA FINAL FORM
    "\ufe87": "ا",  # ARABIC LETTER ALEF FINAL FORM
    "\ufe88": "ا",  # ARABIC LETTER ALEF ISOLATED FORM
    "\ufe8d": "ا",  # ARABIC LETTER ALEF ISOLATED FORM (canonical)
    "\ufe8e": "ا",  # ARABIC LETTER ALEF FINAL FORM (canonical)
}

#: Regex matching all Arabic alef variants (after NFC normalization).
#: Includes bare ALEF, ALEF WITH HAMZA ABOVE/BELOW, ALEF WITH
#: MADDA ABOVE, and ALEF WASLA.
_ALEF_RE = re.compile("[إأآٱ]")

#: Yaa variants: ALEF MAKSURA and YAA WITH HAMZA ABOVE.
_YAA_RE = re.compile("[ىئ]")

#: Taa marbuta.
_TAA_MARBUTA_RE = re.compile("ة")

#: Tatweel (kashida).
_TATWEEL_RE = re.compile("\u0640")

#: Arabic harakat (short vowel marks). Covers FATHA, DAMMA,
#: KASRA, FATHATAN, DAMMATAN, KASRATAN, SHADDA, SUKUN, and the
#: superscript alef.
_HARAKAT_RE = re.compile("[\u064B-\u0652\u0670]")


def normalize_arabic(text: str) -> str:
    """Apply Arabic-aware normalization to ``text``.

    Args:
        text: Raw text (may be empty, may contain any script).

    Returns:
        The normalized text. Preserves case, punctuation, and
        non-Arabic content unchanged (except for NFKC
        normalization, which is stable for well-formed input).

    The function is idempotent: applying it twice yields the
    same result as applying it once.
    """
    if not text:
        return text or ""

    # 1. NFKC collapses Arabic presentation forms (Arabic
    #    Presentation Forms-A/B) to their canonical base form.
    #    ``unicodedata`` handles most of this; the extra map
    #    covers the residual codepoints that NFKC leaves alone.
    normalized = unicodedata.normalize("NFKC", text)

    # 2. Manual replacements for the alef/yaa/taa variants.
    normalized = _ALEF_RE.sub("ا", normalized)
    normalized = _YAA_RE.sub("ي", normalized)
    normalized = _TAA_MARBUTA_RE.sub("ه", normalized)

    # 3. Remove tatweel and harakat.
    normalized = _TATWEEL_RE.sub("", normalized)
    normalized = _HARAKAT_RE.sub("", normalized)

    # 4. Apply the residual presentation map (if any NFKC
    #    leftovers remained).
    for src, dst in _EXTRA_PRESENTATION_MAP.items():
        normalized = normalized.replace(src, dst)

    # 5. Collapse HORIZONTAL whitespace only. Newlines are
    #    PRESERVED because the chunker needs Markdown structure
    #    (headings, paragraphs). The Phase 7 test failure
    #    ``test_ingest_then_search_returns_chunk`` was caused by
    #    collapsing ``\n\n`` to a single space: the entire file
    #    became one line, no heading was detected, and every
    #    chunk ended up with ``heading=None``. FTS5 tokenizes
    #    on any whitespace boundary anyway, so preserving
    #    newlines costs nothing in search quality.
    #
    #    ``[^\S\n]+`` matches runs of whitespace that are NOT
    #    newlines (spaces, tabs, form feeds). ``\n{3,}`` caps
    #    blank-line runs at 2 (paragraph separator, not a wall).
    #    Per-line trim removes trailing spaces inside a paragraph
    #    without touching the paragraph boundary.
    normalized = re.sub(r"[^\S\n]+", " ", normalized)
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)
    normalized = re.sub(
        r"^ +| +$", "", normalized, flags=re.MULTILINE
    )
    normalized = normalized.strip()

    return normalized


__all__ = ["normalize_arabic"]
