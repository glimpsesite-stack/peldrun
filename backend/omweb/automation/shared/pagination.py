# backend/omweb/automation/shared/pagination.py

"""Cursor-based pagination primitives.

All list endpoints in `/api/automation/v1/*` use opaque cursors rather
than offset pagination, because:
  * offset pagination is unstable under concurrent inserts (common for
    runs and events),
  * cursor pagination is O(1) with the right composite indexes,
  * cursors can encode a stable ordering key (created_at + id).

Cursor format (URL-safe, opaque to clients):
    base64url( json( {"k": "<created_at>", "id": "<uuid>"} ) )

The client MUST treat the cursor as opaque. Server changes to the
encoding are not a breaking change.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from typing import Any, ClassVar, Generic, TypeVar

from omweb.automation.shared.errors import ValidationError

T = TypeVar("T")


# ---------------------------------------------------------------------------
# Cursor encoding / decoding
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Cursor:
    """Position in a stable ordering (created_at ASC, id ASC)."""

    created_at: str  # ISO 8601 UTC string
    id: str          # UUIDv7

    def encode(self) -> str:
        payload = json.dumps(
            {"k": self.created_at, "id": self.id},
            separators=(",", ":"),
        ).encode("utf-8")
        return base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")

    @classmethod
    def decode(cls, token: str) -> "Cursor":
        if not token:
            raise ValidationError("Empty pagination cursor.")
        # Restore '=' padding that was stripped during encoding.
        padding = "=" * (-len(token) % 4)
        try:
            raw = base64.urlsafe_b64decode(token + padding)
            data = json.loads(raw.decode("utf-8"))
            created_at = str(data["k"])
            id_ = str(data["id"])
        except Exception as exc:  # noqa: BLE001
            raise ValidationError("Invalid pagination cursor.") from exc
        if not created_at or not id_:
            raise ValidationError("Malformed pagination cursor.")
        return cls(created_at=created_at, id=id_)


# ---------------------------------------------------------------------------
# Page envelope
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Page(Generic[T]):
    """Standard pagination response envelope for list endpoints."""

    items: list[T]
    next_cursor: str | None
    has_more: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "items": self.items,
            "next_cursor": self.next_cursor,
            "has_more": self.has_more,
        }


# ---------------------------------------------------------------------------
# Query parameters
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PageParams:
    """Parsed pagination query parameters.

    `limit` is capped to prevent abuse of large responses.
    Defaults are tuned for UI list pages.
    """

    limit: int = 50
    cursor: Cursor | None = None

    MAX_LIMIT: ClassVar[int] = 200
    DEFAULT_LIMIT: ClassVar[int] = 50

    @classmethod
    def parse(
        cls,
        *,
        limit: int | str | None = None,
        cursor: str | None = None,
    ) -> "PageParams":
        parsed_limit = cls.DEFAULT_LIMIT
        if limit is not None:
            try:
                parsed_limit = int(limit)
            except (TypeError, ValueError) as exc:
                raise ValidationError("Invalid limit parameter.") from exc
            if parsed_limit < 1:
                raise ValidationError("limit must be >= 1.")
            if parsed_limit > cls.MAX_LIMIT:
                parsed_limit = cls.MAX_LIMIT

        parsed_cursor: Cursor | None = None
        if cursor:
            parsed_cursor = Cursor.decode(cursor)

        return cls(limit=parsed_limit, cursor=parsed_cursor)


# ---------------------------------------------------------------------------
# Helper for "fetch N+1 to detect has_more"
# ---------------------------------------------------------------------------


def build_page(
    rows: list[T],
    *,
    limit: int,
    cursor_of: "callable[[T], Cursor]",
) -> Page[T]:
    """Build a Page from a list of rows fetched with `limit + 1` semantics.

    Callers should query with `LIMIT limit + 1`. If `len(rows) > limit`,
    the last row is trimmed and used to build the next cursor.

    Args:
        rows: Result rows, ordered ASC by (created_at, id).
        limit: Maximum items to keep in this page.
        cursor_of: Function extracting a Cursor from a row.
    """
    has_more = len(rows) > limit
    if has_more:
        rows = rows[:limit]
    next_cursor = cursor_of(rows[-1]).encode() if has_more and rows else None
    return Page(items=rows, next_cursor=next_cursor, has_more=has_more)
