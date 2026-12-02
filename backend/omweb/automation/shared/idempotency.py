# backend/omweb/automation/shared/idempotency.py

"""Idempotency key utilities.

Every external-facing write (event intake, run creation, action,
delivery) derives its idempotency key from a stable set of components.
The plan (v3.0 §11.6) specifies a **different key per level** — this
module implements exactly that contract so callers cannot accidentally
collapse them into one key.

Rules:
  * Keys are `sha256` hex digests, lowercase — safe for SQLite UNIQUE
    indexes and for logging (no PII, no secrets).
  * Every builder takes primitives; the caller is responsible for
    providing the correct components for its level.
  * Never use `now()` in a key — scheduled runs use `scheduled_for`,
    not the actual execution time. See plan §5.3.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

import hashlib
from datetime import datetime


# ---------------------------------------------------------------------------
# Core primitives
# ---------------------------------------------------------------------------


def _digest(*parts: str) -> str:
    """Produce a stable sha256 hex digest from arbitrary string parts.

    Parts are joined with a NUL separator to prevent ambiguity when a
    part itself contains ':' or '|'. Empty parts are kept so that
    positional meaning is preserved.
    """
    h = hashlib.sha256()
    for part in parts:
        h.update(part.encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()


def _ensure_str(value: object, label: str) -> str:
    if value is None or value == "":
        raise ValueError(f"Idempotency component '{label}' must be non-empty.")
    return str(value)


# ---------------------------------------------------------------------------
# Per-level key builders (plan §11.6)
# ---------------------------------------------------------------------------


def event_key(connection_id: str, external_event_id: str) -> str:
    """Level: Event. Uniqueness = (connection, external event id)."""
    return _digest(
        "event",
        _ensure_str(connection_id, "connection_id"),
        _ensure_str(external_event_id, "external_event_id"),
    )


def run_key(automation_id: str, trigger_event_id: str) -> str:
    """Level: Run. Uniqueness = (automation, triggering event)."""
    return _digest(
        "run",
        _ensure_str(automation_id, "automation_id"),
        _ensure_str(trigger_event_id, "trigger_event_id"),
    )


def scheduled_run_key(automation_id: str, scheduled_for: datetime) -> str:
    """Level: Scheduled Run. Uniqueness = (automation, scheduled fire time).

    `scheduled_for` MUST be the *original* scheduled slot (per plan
    §5.3), not the actual run start time. This makes the key stable
    across misfire handling and backend restarts.
    """
    if scheduled_for.tzinfo is None:
        raise ValueError("scheduled_for must be timezone-aware (UTC).")
    iso = scheduled_for.isoformat(timespec="seconds")
    return _digest(
        "scheduled_run",
        _ensure_str(automation_id, "automation_id"),
        iso,
    )


def step_key(run_id: str, step_id: str, attempt: int) -> str:
    """Level: Step. Uniqueness = (run, step, attempt)."""
    if attempt < 1:
        raise ValueError("attempt must be >= 1.")
    return _digest(
        "step",
        _ensure_str(run_id, "run_id"),
        _ensure_str(step_id, "step_id"),
        str(attempt),
    )


def action_key(run_id: str, action_id: str) -> str:
    """Level: Action. Uniqueness = (run, action id)."""
    return _digest(
        "action",
        _ensure_str(run_id, "run_id"),
        _ensure_str(action_id, "action_id"),
    )


def delivery_key(outbox_item_id: str) -> str:
    """Level: Delivery. Uniqueness = outbox item id."""
    return _digest("delivery", _ensure_str(outbox_item_id, "outbox_item_id"))


# ---------------------------------------------------------------------------
# HTTP Idempotency-Key support
# ---------------------------------------------------------------------------


def normalize_header_key(raw: str) -> str:
    """Validate and normalize a client-supplied `Idempotency-Key` header.

    Per RFC draft, keys are 1–255 printable ASCII characters. We
    additionally require non-blank content and collapse whitespace so
    that `" abc "` and `"abc"` are treated as the same key.
    """
    if not raw:
        raise ValueError("Idempotency-Key must not be empty.")
    key = raw.strip()
    if not key or len(key) > 255:
        raise ValueError("Idempotency-Key must be 1..255 characters.")
    return key
