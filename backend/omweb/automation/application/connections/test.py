# backend/omweb/automation/application/connections/test.py

"""Use case: probe a connection's underlying channel.

Delegates to ``ChannelPort.test_connection`` and persists the
result on the ``connections`` row (``health``,
``last_tested_at``, ``last_tested_result``). The channel adapter
is resolved from the caller-supplied ``channel_resolver`` --
this module never imports an adapter directly (rule 1 from
HANDOFF §3.1: application/ may not import from adapters/).

Channel-kind resolution
-----------------------
``connections`` rows do not carry a ``channel_kind`` column
(Phase 10 schema). The kind is inferred from the package_key
of the backing package:

  * ``telegram`` in the key  -> ``"telegram"``
  * ``email`` / ``imap`` / ``smtp`` in the key -> ``"email"``

Callers MAY pass ``channel_kind`` explicitly to override the
inference -- the endpoint exposes this as an optional body
field. A Phase 12 migration will add a proper ``channel_kind``
column to ``connections`` and this inference becomes the
fallback only.

Transaction semantics
---------------------
This use case performs a write (the ``last_tested_*`` update),
so the caller MUST commit. The channel probe itself runs
BEFORE the DB update; a probe failure (returning
``ok=False``) still updates the row -- that is the desired
behavior (operators want to see the failure recorded).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.connector_repo import (
    SqlConnectorRepository,
)
from omweb.automation.ports.channel import ChannelPort
from omweb.automation.shared.errors import ValidationError


def _infer_channel_kind(package_key: str) -> str | None:
    """Map a package_key to a registered channel kind, or ``None``.

    Kept module-private: the inference rule is an implementation
    detail of this use case, not part of the API surface. When
    Phase 12 adds a ``channel_kind`` column to ``connections``,
    this function stays as the fallback for legacy rows.

    The list of recognized keys must stay in sync with
    ``_resolve_channel`` in ``omweb/main.py``. Adding a new
    channel that has its own ``ChannelPort`` requires updating
    both places -- otherwise ``test_connection`` fails with
    "cannot infer channel_kind" for every connection backed by
    the new package.
    """
    pk = package_key.lower()
    if "telegram" in pk:
        return "telegram"
    if "email" in pk or "imap" in pk or "smtp" in pk:
        return "email"
    if "max" in pk:
        return "max"
    return None


async def test_connection(
    *,
    session: AsyncSession,
    channel_resolver: Callable[[str], ChannelPort],
    connection_id: str,
    channel_kind: str | None,
    now_iso: str,
) -> dict[str, Any]:
    """Probe the channel and persist the outcome.

    Args:
        session: Open ``AsyncSession``. Caller commits (this use
            case performs a ``flush`` via ``update_connection``).
        channel_resolver: The closure from ``app.state`` that
            maps a channel kind string to a ``ChannelPort``
            instance. Injected to keep ``application/`` free of
            ``adapters/`` imports.
        connection_id: The ``connections.id`` UUID.
        channel_kind: Optional explicit kind. When ``None``, the
            kind is inferred from the package_key.
        now_iso: ISO-8601 UTC timestamp.

    Returns:
        Response dict:
        ``{connection_id, ok, error_code, error_message, details}``.

    Raises:
        ValidationError: connection not found, package not found,
            channel kind cannot be inferred, or the resolver does
            not recognize the (inferred or explicit) kind.
        ConcurrencyError: the connection row's revision changed
            between the read and the update (extremely rare for a
            single-user local-first product; surfaced rather than
            silently overwritten).
    """
    repo = SqlConnectorRepository(session)

    conn = await repo.get_connection(connection_id)
    if conn is None:
        raise ValidationError(
            f"connection {connection_id} not found."
        )

    package = await repo.get_package(conn.package_id)
    if package is None:
        raise ValidationError(
            f"package {conn.package_id} (referenced by "
            f"connection {connection_id}) not found."
        )

    kind = channel_kind or _infer_channel_kind(package.package_key)
    if kind is None:
        raise ValidationError(
            "cannot infer channel_kind from package_key "
            f"{package.package_key!r}; pass channel_kind "
            "explicitly.",
            extra={"package_key": package.package_key},
        )

    try:
        channel = channel_resolver(kind)
    except ValueError as exc:
        raise ValidationError(
            f"channel {kind!r} is not registered: {exc}",
            extra={"channel_kind": kind},
        ) from exc

    result = await channel.test_connection(
        connection_id=connection_id
    )

    # Persist the probe outcome regardless of ok/not-ok: operators
    # need to see failures, not just successes.
    await repo.update_connection(
        connection_id=connection_id,
        expected_revision=conn.revision,
        health="healthy" if result.ok else "unhealthy",
        last_tested_at=now_iso,
        last_tested_result={
            "ok": bool(result.ok),
            "error_code": result.error_code,
            "error_message": result.error_message,
            "details": dict(result.details or {}),
        },
        now_iso=now_iso,
    )

    return {
        "connection_id": connection_id,
        "ok": bool(result.ok),
        "error_code": result.error_code,
        "error_message": result.error_message,
        "details": dict(result.details or {}),
    }


__all__ = ["test_connection"]
