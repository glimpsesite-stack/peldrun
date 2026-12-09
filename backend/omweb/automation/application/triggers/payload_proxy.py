# backend/omweb/automation/application/triggers/payload_proxy.py

"""Reconstruct a duck-typed ``InboundMessage`` from a stored payload.

Handles MULTIPLE historical payload shapes because the
``connector_poller`` inserts rows directly (bypassing
``ingest_inbound_message``'s canonical shape). Three known shapes:

A) Canonical (``ingest_inbound_message`` output)::

       {"channel_kind": "telegram",
        "sender_external_id": "12345",
        "content": "hello",
        ...}

B) Telegram Bot API raw (what ``connector.fetch_inbound`` returns)::

       {"message_id": 100,
        "from": {"id": 12345, "first_name": "Ali"},
        "chat": {"id": 99887766, "type": "private"},
        "text": "hello",
        "date": 1700000000}

C) Wrapped (some connectors wrap the raw event)::

       {"channel": "telegram",
        "event": {"sender": {"id": "12345"}, "message": "hello"}}

For every field the adapter tries MULTIPLE keys before giving
up. When the payload carries no channel identifier at all,
``connection_channel_kind`` (looked up from the ``connections``
table by the caller) supplies the fallback. When that is also
absent, ``event_type`` is inspected for a ``"<channel>.message.*"``
prefix.

The adapter never raises. Missing fields become empty strings
and are surfaced later by the domain validators
(``resolve_or_create_contact`` raises "kind must be non-empty"
for example), keeping error reporting centralized in one place.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any


def _first_str(*values: Any) -> str:
    """Return the first non-empty ``str``-coercible value, or ``""``."""
    for v in values:
        if v is None:
            continue
        s = str(v).strip()
        if s:
            return s
    return ""


def _dig(obj: Any, *keys: str) -> Any:
    """Safely traverse ``obj[key1][key2]...``, returning None on miss."""
    cur = obj
    for k in keys:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(k)
    return cur


def _infer_channel_from_raw(raw: Any) -> str:
    """Best-effort channel-kind inference from a provider payload.

    Only reached when BOTH the payload's own
    ``channel_kind``/``channel``/... keys AND
    ``connection_channel_kind`` (from
    ``connector_packages.package_key``) are absent. This is the
    belt-and-suspenders layer for installations where the
    ``connections.package_id`` -> ``connector_packages`` JOIN
    fails (orphaned row, pre-seed boot, test fixture).

    Markers tested (in order):

      Telegram Bot API:
        * ``message_id`` + ``from`` + ``chat`` (all three)
        * ``update_id``

      Email (RFC 5322-ish):
        * ``headers`` + (``From`` or ``from``)
        * ``Subject`` or ``subject``
        * ``message_id`` starting with ``"<"``

      HTTP webhook:
        * ``method`` + ``path``
        * ``query_string`` + ``headers``

    Any other shape returns ``""`` and the caller proceeds with
    an empty channel_kind (which the domain will reject with a
    clear error -- better than mis-classifying).
    """
    if not isinstance(raw, dict):
        return ""

    # Telegram: all three of message_id, from, chat present.
    if (
        "message_id" in raw
        and "from" in raw
        and "chat" in raw
    ):
        return "telegram"
    if "update_id" in raw and (
        "message" in raw or "edited_message" in raw
    ):
        return "telegram"

    # Email: RFC 5322 shape.
    if "headers" in raw and (
        "From" in raw
        or "from" in raw
        or "Subject" in raw
        or "subject" in raw
    ):
        return "email"
    if "Subject" in raw and (
        "From" in raw or "To" in raw or "to" in raw
    ):
        return "email"
    raw_mid = raw.get("message_id")
    if isinstance(raw_mid, str) and raw_mid.startswith("<"):
        return "email"

    # HTTP webhook.
    if "method" in raw and "path" in raw:
        return "http"

    return ""


def inbound_proxy(
    payload: dict[str, Any],
    *,
    event_type: str = "",
    connection_channel_kind: str | None = None,
) -> Any:
    """Build the ``InboundMessage``-shaped object the use cases need."""
    if not isinstance(payload, dict):
        payload = {}

    # ---- channel_kind ----
    channel_kind = _first_str(
        payload.get("channel_kind"),
        payload.get("channel"),
        payload.get("channel_type"),
        payload.get("source_kind"),
    )
    if not channel_kind:
        # Nested payload shapes (case B/C)
        nested = payload.get("event") or payload.get("message")
        if isinstance(nested, dict):
            channel_kind = _first_str(
                nested.get("channel_kind"),
                nested.get("channel"),
                nested.get("channel_type"),
            )
    if not channel_kind and event_type:
        # "telegram.message.received" -> "telegram";
        # "message.received" -> "" (ambiguous, skip).
        prefix = event_type.split(".", 1)[0]
        if prefix and prefix not in ("message", "event", "inbox"):
            channel_kind = prefix
    if not channel_kind and connection_channel_kind:
        channel_kind = connection_channel_kind
    if not channel_kind:
        # Last resort: infer from the shape of ``raw_payload``.
        # The poller stores the provider's native payload there
        # (Telegram Bot API in this deployment), which carries
        # unmistakable markers for each provider family.
        channel_kind = _infer_channel_from_raw(
            payload.get("raw_payload")
        )

    # ---- sender_external_id ----
    sender_external_id = _first_str(
        payload.get("sender_external_id"),
        payload.get("sender_id"),
        payload.get("from_id"),
        payload.get("external_sender_id"),
        _dig(payload, "from", "id"),
        _dig(payload, "sender", "id"),
    )
    if not sender_external_id:
        nested = payload.get("event") or payload.get("message")
        if isinstance(nested, dict):
            sender_external_id = _first_str(
                nested.get("sender_external_id"),
                nested.get("sender_id"),
                nested.get("from_id"),
                _dig(nested, "from", "id"),
                _dig(nested, "sender", "id"),
            )
    if not sender_external_id:
        # Some connectors store just "from" as a bare int/str.
        raw_from = payload.get("from") or payload.get("sender")
        if isinstance(raw_from, (int, str)):
            sender_external_id = str(raw_from).strip()

    # ---- sender_display_name ----
    sender_display_name = _first_str(
        payload.get("sender_display_name"),
        payload.get("sender_name"),
        payload.get("from_name"),
    )
    if not sender_display_name:
        from_obj = payload.get("from") or payload.get("sender")
        if isinstance(from_obj, dict):
            first = _first_str(from_obj.get("first_name"))
            last = _first_str(from_obj.get("last_name"))
            sender_display_name = (
                f"{first} {last}".strip() or ""
            )

    # ---- content ----
    content = _first_str(
        payload.get("content"),
        payload.get("text"),
        payload.get("body"),
        payload.get("message_text"),
    )
    if not content:
        nested = payload.get("event") or payload.get("message")
        if isinstance(nested, dict):
            content = _first_str(
                nested.get("text"),
                nested.get("content"),
                nested.get("body"),
            )

    # ---- external_message_id ----
    external_message_id = _first_str(
        payload.get("external_message_id"),
        payload.get("message_id"),
        payload.get("id"),
    )
    if not external_message_id:
        nested = payload.get("event") or payload.get("message")
        if isinstance(nested, dict):
            external_message_id = _first_str(
                nested.get("message_id"),
                nested.get("id"),
            )

    # ---- thread_key ----
    thread_key_raw = (
        payload.get("thread_key")
        or payload.get("chat_id")
        or _dig(payload, "chat", "id")
    )
    if thread_key_raw is None:
        chat_obj = payload.get("chat")
        if isinstance(chat_obj, (int, str)):
            thread_key_raw = chat_obj
    thread_key = (
        str(thread_key_raw).strip()
        if thread_key_raw is not None
        and str(thread_key_raw).strip()
        else None
    )

    # ---- received_at ----
    received_at = _first_str(
        payload.get("received_at"),
        payload.get("date"),
        payload.get("timestamp"),
    )

    # ---- attachments ----
    raw_attachments = payload.get("attachments") or []
    attachments: list[Any] = []
    if isinstance(raw_attachments, list):
        for a in raw_attachments:
            if not isinstance(a, dict):
                continue
            attachments.append(
                SimpleNamespace(
                    filename=str(a.get("filename") or ""),
                    mime_type=str(a.get("mime_type") or ""),
                    size_bytes=int(a.get("size_bytes") or 0),
                    storage_ref=str(a.get("storage_ref") or ""),
                )
            )

    return SimpleNamespace(
        channel_kind=channel_kind,
        external_message_id=external_message_id,
        sender_external_id=sender_external_id,
        sender_display_name=(
            sender_display_name if sender_display_name else None
        ),
        content=content,
        received_at=received_at,
        attachments=attachments,
        reply_to_external_id=payload.get("reply_to_external_id"),
        thread_key=thread_key,
        raw_payload=dict(payload.get("raw_payload") or {}),
    )


async def lookup_connection_channel_kind(
    session: Any, connection_id: str
) -> str | None:
    """Resolve the channel kind for ``connection_id``.

    The authoritative source is ``connector_packages.package_key``
    reached via ``connections.package_id`` (see
    ``sqlite3`` diagnostic output: the ``connections`` table has
    NO ``channel_kind`` column at all; the channel identity lives
    on the package row).

    Sources tried in priority order:

      1. ``connector_packages.package_key`` (JOIN) -- the
         canonical mapping. ``package_key`` may be a simple
         slug (``"telegram"``, ``"email"``) or a namespaced
         one (``"telegram.connector"``, ``"telegram_bot"``);
         we normalize it down to the first segment.
      2. ``connections.channel_kind`` -- legacy column, added
         here for future compatibility but currently absent
         on this deployment.
      3. ``None`` -- the caller falls back to payload-level
         inference (see ``inbound_proxy``).

    Best-effort: any failure returns ``None``. The proxy
    tolerates the missing hint -- ``raw_payload`` markers or
    ``event_type`` prefix must then carry the channel.
    """
    if session is None or not connection_id:
        return None

    try:
        from sqlalchemy import text as _text

        # Primary source: package_key via JOIN.
        row = (
            await session.execute(
                _text(
                    "SELECT cp.package_key "
                    "FROM connections c "
                    "JOIN connector_packages cp "
                    "  ON cp.id = c.package_id "
                    "WHERE c.id = :cid LIMIT 1"
                ),
                {"cid": connection_id},
            )
        ).first()
        if row and row[0]:
            raw_key = str(row[0]).strip()
            if raw_key:
                return _normalize_channel_kind(raw_key)
    except Exception:
        pass

    # Legacy fallback: direct column (absent today, harmless).
    try:
        from sqlalchemy import text as _text

        row = (
            await session.execute(
                _text(
                    "SELECT channel_kind FROM connections "
                    "WHERE id = :cid LIMIT 1"
                ),
                {"cid": connection_id},
            )
        ).first()
        if row and row[0]:
            raw_key = str(row[0]).strip()
            if raw_key:
                return _normalize_channel_kind(raw_key)
    except Exception:
        pass

    return None


def _normalize_channel_kind(raw: str) -> str:
    """Reduce a package_key to its base channel identifier.

    Examples:
        ``"telegram"``            -> ``"telegram"``
        ``"telegram.connector"``  -> ``"telegram"``
        ``"telegram_bot"``        -> ``"telegram"``
        ``"email.connector"``     -> ``"email"``
        ``"custom_vendor"``       -> ``"custom_vendor"`` (no split)

    Rationale: the ``contacts.contact_identities`` UNIQUE index
    keys on ``(kind, value)``. Using the FULL package_key would
    create a "telegram_bot" contact and a "telegram" contact for
    the same person when the operator switches packages. Using
    the base segment keeps identity stable across package
    renames -- matches what ``routers.projects._list_common_roots``
    does for disk paths, and what the Contact aggregate
    documentation calls "the channel kind".
    """
    if not raw:
        return ""
    # Split on the first delimiter only -- "a.b.c" -> "a".
    for delim in (".", "_", "-"):
        if delim in raw:
            return raw.split(delim, 1)[0].strip().lower()
    return raw.strip().lower()


__all__ = ["inbound_proxy", "lookup_connection_channel_kind"]
