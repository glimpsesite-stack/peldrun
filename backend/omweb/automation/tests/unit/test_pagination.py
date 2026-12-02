# backend/omweb/automation/tests/unit/test_pagination.py

"""Unit tests for `shared.pagination`.

Covers cursor round-tripping, limit capping, and `build_page`
semantics (the `LIMIT n+1` trick).
"""

from __future__ import annotations

import pytest

from omweb.automation.shared.errors import ValidationError
from omweb.automation.shared.pagination import (
    Cursor,
    PageParams,
    build_page,
)


def test_cursor_roundtrip() -> None:
    c = Cursor(
        created_at="2026-01-01T00:00:00Z",
        id="01931b2c-0000-7000-8000-000000000000",
    )
    assert Cursor.decode(c.encode()) == c


def test_cursor_decode_rejects_garbage() -> None:
    with pytest.raises(ValidationError):
        Cursor.decode("@@@not-base64@@@")


def test_cursor_decode_rejects_empty() -> None:
    with pytest.raises(ValidationError):
        Cursor.decode("")


def test_cursor_decode_rejects_missing_fields() -> None:
    import base64
    import json

    bad = base64.urlsafe_b64encode(
        json.dumps({"k": "2026-01-01T00:00:00Z"}).encode()
    ).rstrip(b"=").decode()
    with pytest.raises(ValidationError):
        Cursor.decode(bad)


def test_page_params_defaults() -> None:
    p = PageParams.parse()
    assert p.limit == PageParams.DEFAULT_LIMIT
    assert p.cursor is None


def test_page_params_caps_limit() -> None:
    assert PageParams.parse(limit="100000").limit == PageParams.MAX_LIMIT


def test_page_params_rejects_zero() -> None:
    with pytest.raises(ValidationError):
        PageParams.parse(limit="0")


def test_page_params_rejects_non_int() -> None:
    with pytest.raises(ValidationError):
        PageParams.parse(limit="abc")


def test_build_page_truncates_when_over_limit() -> None:
    rows = [f"row-{i}" for i in range(6)]
    page = build_page(
        rows,
        limit=5,
        cursor_of=lambda r: Cursor(
            created_at="2026-01-01T00:00:00Z", id=r
        ),
    )
    assert len(page.items) == 5
    assert page.has_more is True
    assert page.next_cursor is not None


def test_build_page_no_truncation_when_under_limit() -> None:
    rows = ["row-0", "row-1"]
    page = build_page(
        rows,
        limit=5,
        cursor_of=lambda r: Cursor(
            created_at="2026-01-01T00:00:00Z", id=r
        ),
    )
    assert len(page.items) == 2
    assert page.has_more is False
    assert page.next_cursor is None


def test_build_page_empty() -> None:
    page = build_page(
        [],
        limit=5,
        cursor_of=lambda r: Cursor(
            created_at="2026-01-01T00:00:00Z", id=r
        ),
    )
    assert page.items == []
    assert page.has_more is False
    assert page.next_cursor is None
