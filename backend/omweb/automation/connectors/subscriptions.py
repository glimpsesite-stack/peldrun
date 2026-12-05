# backend/omweb/automation/connectors/subscriptions.py

"""Event subscription manager.

The ``event_subscriptions`` table is a denormalized projection of
the event triggers declared on each automation. It exists for
dispatch speed: ``dispatch_inbound_event`` queries by
``(event_type, connection_id)`` instead of walking every
automation's ``triggers_json`` blob.

This module is the sync layer. It keeps the projection consistent
with the source of truth (``automations.triggers``) across three
call sites:

  1. ``application/automations/create.py`` -- after insert
  2. ``application/automations/update.py`` -- after update
  3. ``api/v1/automations.py`` -- manual re-sync endpoint

Design invariants
-----------------

1. **Idempotent.** Running ``sync_for_automation`` twice produces
   the same DB state. Diff-based: adds missing, removes stale,
   leaves matching untouched.

2. **Best-effort on the caller side.** A sync failure does NOT
   roll back the automation row -- the automation is still usable
   via manual/schedule triggers, and the operator can call the
   manual re-sync endpoint once the transient failure passes. The
   caller (create/update use case) catches and logs, then
   proceeds.

3. **Deduped on ``(event_type, connection_id)``.** Two event
   triggers on the same automation with the same pair collapse
   into one subscription. The dispatcher runs the automation once
   per event, so N redundant subscriptions would produce N
   duplicate runs.

4. **NULL ``connection_id`` is meaningful.** A subscription with
   ``connection_id IS NULL`` matches events arriving through
   *any* connection. That is the "one bot, one automation"
   default; the narrowing to a specific connection exists only
   when the operator wants to distinguish multi-bot setups.

5. **No revision column.** Unlike automations, subscriptions
   carry no optimistic-concurrency counter -- the diff algorithm
   itself resolves concurrent writers by converging to the
   desired set. Two concurrent syncs of the same automation
   produce the same final state.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.models.connector import (
    ConnectionModel,
)
from omweb.automation.adapters.persistence.models.event import (
    EventSubscriptionModel,
)
from omweb.automation.domain.automation.entity import Automation
from omweb.automation.shared.ids import new_id
from omweb.automation.shared.logging import get_logger


logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SyncResult:
    """Outcome of one sync pass.

    Attributes:
        automation_id: The automation whose subscriptions were
            synced.
        created: Number of subscriptions inserted.
        removed: Number of stale subscriptions deleted.
        unchanged: Number of existing subscriptions that already
            matched a desired trigger.
        desired: The desired set as
            ``(event_type, connection_id)`` tuples.
    """

    automation_id: str
    created: int
    removed: int
    unchanged: int
    desired: tuple[tuple[str, str | None], ...] = field(
        default_factory=tuple
    )


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------


def _event_triggers(
    automation: Automation,
) -> list[dict[str, Any]]:
    """Return every trigger dict with ``type == "event"``.

    Malformed entries (non-dict, missing event_type) are skipped
    -- the automation was already validated on create; anything
    malformed here is a data-integrity problem that must not
    break dispatch for the well-formed triggers on the same
    automation.
    """
    if not automation.triggers:
        return []
    result: list[dict[str, Any]] = []
    for trigger in automation.triggers:
        if not isinstance(trigger, dict):
            continue
        if trigger.get("type") != "event":
            continue
        if not trigger.get("event_type"):
            continue
        result.append(trigger)
    return result


def _desired_pairs(
    automation: Automation,
) -> set[tuple[str, str | None]]:
    """Compute the set of (event_type, connection_id) pairs the
    automation's triggers declare."""
    pairs: set[tuple[str, str | None]] = set()
    for trigger in _event_triggers(automation):
        event_type = trigger["event_type"]
        if not isinstance(event_type, str):
            continue
        connection_id_raw = trigger.get("connection_id")
        connection_id = (
            connection_id_raw
            if isinstance(connection_id_raw, str)
            and connection_id_raw.strip()
            else None
        )
        pairs.add((event_type, connection_id))
    return pairs


# ---------------------------------------------------------------------------
# Manager
# ---------------------------------------------------------------------------


class SubscriptionManager:
    """Reconciles ``event_subscriptions`` against automation triggers."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def sync_for_automation(
        self,
        automation: Automation,
        *,
        now_iso: str,
    ) -> SyncResult:
        """Reconcile subscriptions for one automation.

        Commits at the end. Safe to call outside any wrapping
        transaction; do not call inside one that the caller wants
        to control (the commit will end it).
        """
        desired = _desired_pairs(automation)

        # Read existing rows for this automation.
        stmt = select(EventSubscriptionModel).where(
            EventSubscriptionModel.automation_id == automation.id
        )
        existing_rows = (
            (await self._session.execute(stmt)).scalars().all()
        )

        existing_pairs: dict[
            tuple[str, str | None], EventSubscriptionModel
        ] = {}
        for row in existing_rows:
            key = (row.event_type, row.connection_id)
            existing_pairs[key] = row

        created = 0
        removed = 0
        unchanged = 0

        # Add missing.
        for event_type, connection_id in desired:
            if (event_type, connection_id) in existing_pairs:
                # Row exists; ensure it is enabled. If the
                # operator disabled a subscription manually, the
                # sync re-enables it -- the trigger is the
                # source of truth, and a disabled subscription
                # pointing at an active trigger is a bug.
                row = existing_pairs[(event_type, connection_id)]
                if not row.enabled:
                    row.enabled = 1
                    row.updated_at = now_iso
                unchanged += 1
                continue

            # Validate the referenced connection exists before
            # inserting -- ``event_subscriptions.connection_id``
            # has a FK to ``connections.id``, and a trigger
            # pointing at a deleted (or not-yet-created)
            # connection would otherwise abort the whole sync
            # with an IntegrityError. Skipping the row instead
            # lets OTHER triggers on the same automation sync
            # normally. The operator fixes the missing
            # connection and re-syncs; the safe default is to
            # silently drop the broken trigger (a run for a
            # connection that does not exist would fail anyway).
            if connection_id is not None:
                exists_stmt = select(ConnectionModel.id).where(
                    ConnectionModel.id == connection_id
                )
                if (
                    await self._session.execute(exists_stmt)
                ).scalar_one_or_none() is None:
                    logger.warning(
                        "subscriptions.sync.skip_missing_connection",
                        extra={
                            "automation_id": automation.id,
                            "event_type": event_type,
                            "connection_id": connection_id,
                        },
                    )
                    continue

            self._session.add(
                EventSubscriptionModel(
                    id=new_id(),
                    automation_id=automation.id,
                    project_id=automation.project_id,
                    event_type=event_type,
                    connection_id=connection_id,
                    enabled=1,
                    created_at=now_iso,
                    updated_at=now_iso,
                )
            )
            created += 1

        # Remove stale.
        stale_ids = [
            row.id
            for key, row in existing_pairs.items()
            if key not in desired
        ]
        if stale_ids:
            await self._session.execute(
                delete(EventSubscriptionModel).where(
                    EventSubscriptionModel.id.in_(stale_ids)
                )
            )
            removed = len(stale_ids)

        await self._session.commit()

        if created or removed:
            logger.info(
                "subscriptions.sync",
                extra={
                    "automation_id": automation.id,
                    "created": created,
                    "removed": removed,
                    "unchanged": unchanged,
                },
            )
        else:
            logger.debug(
                "subscriptions.sync_noop",
                extra={
                    "automation_id": automation.id,
                    "unchanged": unchanged,
                },
            )

        return SyncResult(
            automation_id=automation.id,
            created=created,
            removed=removed,
            unchanged=unchanged,
            desired=tuple(sorted(desired, key=lambda p: (p[0], p[1] or ""))),
        )

    async def list_for_automation(
        self, automation_id: str
    ) -> list[dict[str, Any]]:
        """Return subscription rows for one automation.

        Read-side helper used by the debug/inspection API. Each
        item is a plain dict so it can be returned as JSON
        without a dedicated Pydantic model.
        """
        stmt = (
            select(EventSubscriptionModel)
            .where(
                EventSubscriptionModel.automation_id == automation_id
            )
            .order_by(EventSubscriptionModel.created_at.asc())
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [
            {
                "subscription_id": r.id,
                "automation_id": r.automation_id,
                "project_id": r.project_id,
                "event_type": r.event_type,
                "connection_id": r.connection_id,
                "enabled": bool(r.enabled),
                "created_at": r.created_at,
                "updated_at": r.updated_at,
            }
            for r in rows
        ]


__all__ = ["SubscriptionManager", "SyncResult"]
