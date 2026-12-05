# backend/omweb/automation/shared/security/sanitize.py

"""Input sanitization and encoding helpers.

The platform receives text from four untrusted sources:

  * **Channel messages** (customer → automation)
  * **Knowledge files** (uploaded → embedded → retrieved)
  * **Model output** (LLM → dispatched as action)
  * **Webhook payloads** (external service → automation)

Every one of these can carry malicious content, especially for
the ``text/html`` case: an outbound email whose body is
customer-controlled can contain script tags; a Telegram message
can contain arbitrary unicode; a knowledge chunk can embed a
prompt injection.

This module centralizes the transformation steps. It is
deliberately *lossy*: it does not try to preserve the original
when that would mean preserving the dangerous bits. Callers
that need to preserve raw text (e.g. the audit log) do so
separately and never feed that raw text to the model.

Design notes
------------

1. **No BeautifulSoup / lxml dependency.**
   The transformations here are needed on every message, and a
   full HTML parser costs ~5ms per call. A small regex-based
   stripper is fast enough (sub-millisecond) and its limitations
   are documented -- it does not attempt to handle malformed
   HTML, it does not resolve CSS entities, and it does not
   unwrap nested tags. Real HTML-to-text belongs in the AI
   layer; this module's job is to remove *obvious* attack
   surface and produce something a human can read.

2. **Unicode safety is not optional.**
   Truncation that cuts a UTF-8 code point in half produces
   invalid text that breaks downstream encoders (SMTP, JSON,
   SQLite ``TEXT``). Every truncation goes through
   ``truncate_utf8`` which snaps to the nearest code point
   boundary.

3. **Filenames have their own rules.**
   Windows reserves ``<>:"/\\|?*`` and 22 device names
   (``CON``, ``PRN``, ``AUX``, ...). A filename that survives
   on macOS can fail on Windows. ``sanitize_filename`` applies
   the union of both platforms' rules so the same attachment
   name works everywhere the platform runs.
"""

from __future__ import annotations

import html
import re
import unicodedata


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------


#: Tags that carry content between them and must be stripped
#: wholesale (open tag AND everything up to the matching close
#: tag). A simple regex cannot reliably match nested instances,
#: but for the sources this module handles (customer emails,
#: model output) a non-nested match covers the overwhelming
#: majority of cases.
_DANGEROUS_TAGS = re.compile(
    r"<\s*(script|style|iframe|object|embed|svg)\b[^>]*>"
    r".*?"
    r"<\s*/\s*\1\s*>",
    re.IGNORECASE | re.DOTALL,
)

#: A tag (open, close, or self-closing) -- everything between
#: angle brackets.
_ANY_TAG = re.compile(r"<[^>]*>")

#: Whitespace collapse -- newlines and runs of spaces.
_WS = re.compile(r"[ \t\f\v]+")
_NEWLINE_WS = re.compile(r"\n[ \t]+")


def strip_html(text: str) -> str:
    """Remove HTML tags and decode entities.

    Order matters:

      1. Strip ``<script>``/``<style>``/etc with their content
         (so the tag text is not left as visible body).
      2. Strip remaining tags (open/close/self-closing).
      3. Decode HTML entities (``&amp;`` → ``&``).
      4. Normalize whitespace (collapse runs, trim).

    The result is plain text -- no angle brackets, no entities.
    """
    if not text:
        return ""
    # 1. Content-carrying dangerous tags.
    cleaned = _DANGEROUS_TAGS.sub(" ", text)
    # 2. Remaining tags (open/close/self-closing).
    cleaned = _ANY_TAG.sub(" ", cleaned)
    # 3. Entities.
    cleaned = html.unescape(cleaned)
    # 4. Whitespace.
    cleaned = _WS.sub(" ", cleaned)
    cleaned = _NEWLINE_WS.sub("\n", cleaned)
    return cleaned.strip()


def escape_html(text: str) -> str:
    """Escape ``& < > " '`` for safe HTML embedding.

    Unlike ``html.escape`` with ``quote=False`` (the default),
    this version also escapes the two single-quote variants,
    because outbound messages sometimes use attribute values
    delimited by single quotes.
    """
    if not text:
        return ""
    escaped = (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#x27;")
    )
    return escaped


# ---------------------------------------------------------------------------
# Unicode
# ---------------------------------------------------------------------------


def normalize_unicode(text: str) -> str:
    """Apply NFKC normalization and remove zero-width / control chars.

    NFKC collapses ligatures and full-width characters to their
    canonical form, which is what search and deduplication both
    want. Zero-width joiners and control characters (except
    newline and tab) are removed -- they are never useful in
    chat/email bodies and are commonly used to obfuscate prompt
    injections.
    """
    if not text:
        return ""
    normalized = unicodedata.normalize("NFKC", text)
    # Drop C0 controls except \t and \n, plus zero-width and
    # direction-control characters commonly used for "trojan
    # source" attacks.
    out: list[str] = []
    for ch in normalized:
        category = unicodedata.category(ch)
        if category == "Cc" and ch not in ("\t", "\n"):
            continue
        if category == "Cf":
            continue
        if category in ("Zl", "Zp"):
            # Line/paragraph separators -> newline, for
            # consistency across logs.
            out.append("\n")
            continue
        out.append(ch)
    return "".join(out)


def truncate_utf8(text: str, max_bytes: int) -> str:
    """Truncate to at most ``max_bytes`` UTF-8 bytes without
    splitting a code point.

    Uses byte-length accounting rather than character-length
    because "how many bytes will the wire carry?" is the
    question that actually matters for SMTP, JSON, and SQLite.
    A 1000-character string of Arabic characters is ~2000 bytes
    -- a character-based truncation would send 2000 bytes when
    the limit was 1000.

    Args:
        text: Source string (may be empty).
        max_bytes: Upper bound on the encoded size. ``<= 0``
            returns ``""`` -- semantically "no room".

    Returns:
        A valid UTF-8 string whose encoding is ``<= max_bytes``.
    """
    if not text:
        return ""
    if max_bytes <= 0:
        return ""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    # Slice on the byte buffer, then back off until the result
    # decodes cleanly. Each iteration drops at most 3 bytes
    # (the max length of an incomplete UTF-8 tail), so this is
    # bounded by 3 attempts.
    trimmed = encoded[:max_bytes]
    for _ in range(4):
        try:
            return trimmed.decode("utf-8")
        except UnicodeDecodeError:
            trimmed = trimmed[:-1]
    # Unreachable for any valid input; return empty rather than
    # raise -- sanitization failures must not cascade.
    return ""


# ---------------------------------------------------------------------------
# Filenames
# ---------------------------------------------------------------------------


#: Characters Windows forbids plus the two slash variants.
_FILENAME_FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

#: Windows device names (all case-insensitive, with or without
#: an extension).
_WINDOWS_RESERVED = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


def sanitize_filename(name: str, *, max_len: int = 200) -> str:
    """Make ``name`` safe to use as a filesystem filename.

    Applies:

      * Strip path separators and Windows-reserved characters.
      * Replace leading/trailing dots and spaces.
      * Reject Windows device names (``CON``, ``NUL``, ...).
      * Truncate to ``max_len`` **bytes** (byte count matters
        because Windows caps at 255 bytes in NTFS).
      * Fall back to ``"attachment"`` when the result is empty.

    Does NOT attempt to preserve unicode decoration that could
    trip old software (e.g. emoji in the extension). Real file
    storage should re-validate.
    """
    if not name:
        return "attachment"

    # 1. Forbidden characters.
    cleaned = _FILENAME_FORBIDDEN.sub("_", name)

    # 2. Trailing dots and spaces (Windows silently strips
    # them, which turns "foo." into "foo" -- making the two
    # filenames ambiguous).
    cleaned = cleaned.strip(". ")

    # 3. Reserved device names.
    stem, dot, ext = cleaned.partition(".")
    if stem.upper() in _WINDOWS_RESERVED:
        cleaned = f"_{stem}{dot}{ext}"

    # 4. Byte-length truncation.
    cleaned = truncate_utf8(cleaned, max_len)
    if not cleaned:
        return "attachment"
    return cleaned


__all__ = [
    "escape_html",
    "normalize_unicode",
    "sanitize_filename",
    "strip_html",
    "truncate_utf8",
]
