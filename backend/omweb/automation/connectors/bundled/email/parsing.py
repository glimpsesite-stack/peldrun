# backend/omweb/automation/connectors/bundled/email/parsing.py

"""Pure helpers for extracting fields from an RFC 822 message.

No IMAP, no SMTP, no filesystem. The caller hands in a raw byte
string, a text block, or an already-parsed ``Message`` and gets
back a small, immutable structure that the connector turns into a
normalized ``InboundMessage``.

Design notes
------------

1. **Thread correlation comes first.** A reply without
   ``In-Reply-To`` or ``References`` opens a new case; a reply
   with either extends the existing one. ``ParsedEmail.thread_key``
   encodes that priority, and the support pipeline calls it
   directly instead of re-deriving the rules.

2. **Encoding is best-effort.** Real-world mail produces
   ``charset=""``, latin-1 with a BOM, quoted-printable inside
   base64, etc. ``parse_message`` walks every part, uses the
   declared charset when it decodes, falls back to UTF-8 with
   ``errors="replace"``, and never raises on a bad part.

3. **Loop prevention is the caller's job.** This module surfaces
   the headers (``Auto-Submitted``, ``Precedence``,
   ``List-Unsubscribe``) but does NOT decide to skip a message.
   The connector's intake policy owns that decision so it lives
   in one place, not two.

4. **Attachments are metadata only.** The bytes stay with the
   caller (IMAP fetch, or the raw message). ``ParsedAttachment``
   carries name, MIME type, size, and ``Content-ID`` so the
   intake pipeline can decide whether to fetch the body later.
"""

from __future__ import annotations

import email
import email.policy
import re
from dataclasses import dataclass, field
from datetime import timezone
from email.message import Message
from email.utils import (
    getaddresses,
    parseaddr,
    parsedate_to_datetime,
)


@dataclass(frozen=True, slots=True)
class ParsedAttachment:
    """One MIME attachment, extracted from a message."""

    filename: str
    mime_type: str
    size_bytes: int
    content_id: str | None = None
    inline: bool = False


@dataclass(frozen=True, slots=True)
class ParsedEmail:
    """The fields the connector and the support pipeline need.

    Attributes:
        message_id: The ``Message-ID`` header, angle brackets
            stripped. Used for deduplication.
        subject: Raw ``Subject`` header -- the caller decides
            whether to strip ``Re:``/``Fwd:`` prefixes.
        from_address: Bare email of the sender (``user@host``).
        from_name: Display name from the sender, if any.
        to_addresses: Parsed ``To`` recipients.
        cc_addresses: Parsed ``Cc`` recipients.
        in_reply_to: The ``In-Reply-To`` header value, if any.
        references: ``References`` split into IDs. The first ID
            (thread root) is ``references[0]``.
        date_iso: ``Date`` header normalized to ISO 8601 UTC,
            or ``None`` when unparseable.
        body_text: Best-effort plain-text body (the first
            ``text/plain`` part, or HTML stripped if no plain
            part exists).
        body_html: Best-effort HTML body, if present.
        attachments: Attachment metadata only.
        auto_submitted: ``Auto-Submitted`` header, if present.
        precedence: ``Precedence`` header, if present.
        list_unsubscribe: ``List-Unsubscribe`` header, if present.
        raw_headers: Every header, for debugging.
    """

    message_id: str
    subject: str
    from_address: str
    to_addresses: tuple[str, ...] = field(default_factory=tuple)
    cc_addresses: tuple[str, ...] = field(default_factory=tuple)
    from_name: str | None = None
    in_reply_to: str | None = None
    references: tuple[str, ...] = field(default_factory=tuple)
    date_iso: str | None = None
    body_text: str = ""
    body_html: str | None = None
    attachments: tuple[ParsedAttachment, ...] = field(
        default_factory=tuple
    )
    auto_submitted: str | None = None
    precedence: str | None = None
    list_unsubscribe: str | None = None
    raw_headers: dict[str, str] = field(default_factory=dict)

    @property
    def thread_key(self) -> str:
        """Best thread identifier for case correlation.

        Priority:

          1. ``In-Reply-To`` -- the direct parent message.
          2. First ``References`` ID -- the thread root.
          3. ``Message-ID`` -- the message opens its own thread.

        Returns an empty string when every input is missing; the
        caller is expected to fall back to a synthetic key or
        reject the message.
        """
        if self.in_reply_to:
            return self.in_reply_to
        if self.references:
            return self.references[0]
        return self.message_id

    @property
    def is_auto_submitted(self) -> bool:
        """True for out-of-office, list, or other auto-replies."""
        if not self.auto_submitted:
            return False
        return self.auto_submitted.strip().lower() not in ("no", "")

    @property
    def has_list_unsubscribe(self) -> bool:
        return bool(self.list_unsubscribe)


def _strip_brackets(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = value.strip().strip("<>").strip()
    return cleaned or None


def _split_references(value: str | None) -> tuple[str, ...]:
    if not value:
        return ()
    parts = [p.strip().strip("<>") for p in value.split()]
    return tuple(p for p in parts if p)


def _parse_addresses(value: str | None) -> tuple[str, ...]:
    if not value:
        return ()
    # ``getaddresses`` handles comma-separated lists whose
    # display names contain commas, which a naive ``.split(",")``
    # would mangle.
    return tuple(
        addr for _, addr in getaddresses([value]) if addr
    )


def _normalize_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if dt is None:
        return None
    # ``parsedate_to_datetime`` returns an aware datetime when
    # a timezone was present, naive otherwise. Normalize to UTC.
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _part_text(part: Message) -> str:
    """Decode one leaf part to a string, never raising."""
    payload = part.get_payload(decode=True)
    if payload is None:
        return ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def _is_attachment(part: Message) -> bool:
    disposition = (part.get("Content-Disposition") or "").strip().lower()
    return bool(part.get_filename()) or disposition.startswith(
        "attachment"
    )


def _is_inline(part: Message, content_id: str | None) -> bool:
    disposition = (part.get("Content-Disposition") or "").strip().lower()
    return disposition.startswith("inline") or content_id is not None


def parse_message(
    raw: bytes | str | Message,
) -> ParsedEmail:
    """Turn a raw message into ``ParsedEmail``.

    Accepts bytes (what IMAP returns), a ``str`` (common in test
    fixtures), or an already-parsed ``Message``.
    """
    if isinstance(raw, bytes):
        message = email.message_from_bytes(
            raw, policy=email.policy.default
        )
    elif isinstance(raw, str):
        message = email.message_from_string(
            raw, policy=email.policy.default
        )
    else:
        message = raw

    from_name, from_address = parseaddr(message.get("From", ""))
    to_addresses = _parse_addresses(message.get("To"))
    cc_addresses = _parse_addresses(message.get("Cc"))
    references = _split_references(message.get("References"))
    in_reply_to = _strip_brackets(message.get("In-Reply-To"))
    message_id = _strip_brackets(message.get("Message-ID")) or ""

    body_text = ""
    body_html: str | None = None
    attachments: list[ParsedAttachment] = []

    for part in message.walk():
        if part.is_multipart():
            continue
        content_type = (part.get_content_type() or "").lower()

        if _is_attachment(part):
            payload = part.get_payload(decode=True) or b""
            content_id = _strip_brackets(part.get("Content-ID"))
            attachments.append(
                ParsedAttachment(
                    filename=part.get_filename() or "",
                    mime_type=content_type,
                    size_bytes=len(payload),
                    content_id=content_id,
                    inline=_is_inline(part, content_id),
                )
            )
            continue

        if content_type == "text/plain" and not body_text:
            body_text = _part_text(part)
        elif content_type == "text/html" and body_html is None:
            body_html = _part_text(part)

    # If only HTML exists, derive a crude text fallback. Real
    # HTML-to-text belongs in the AI layer; here it is just
    # enough that downstream has *something* to log and embed.
    if not body_text and body_html:
        stripped = re.sub(r"<[^>]+>", " ", body_html)
        body_text = " ".join(stripped.split())

    raw_headers = {
        key: str(value) for key, value in message.items()
    }

    return ParsedEmail(
        message_id=message_id,
        subject=str(message.get("Subject", "") or ""),
        from_address=from_address or "",
        from_name=from_name or None,
        to_addresses=to_addresses,
        cc_addresses=cc_addresses,
        in_reply_to=in_reply_to,
        references=references,
        date_iso=_normalize_date(message.get("Date")),
        body_text=body_text.strip(),
        body_html=body_html,
        attachments=tuple(attachments),
        auto_submitted=message.get("Auto-Submitted"),
        precedence=message.get("Precedence"),
        list_unsubscribe=message.get("List-Unsubscribe"),
        raw_headers=raw_headers,
    )


__all__ = [
    "ParsedAttachment",
    "ParsedEmail",
    "parse_message",
]
