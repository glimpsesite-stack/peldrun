# backend/omweb/automation/application/automations/update.py

"""Use case: update an Automation definition.

Two design decisions worth highlighting:

1. **Partial updates via ``None`` sentinels.**
   Every optional parameter uses ``None`` as "not supplied",
   distinct from "supplied as empty". Callers that want to clear
   ``description`` must pass an explicit ``""`` (which is stored
   as ``None`` after normalization) rather than ``None``.

2. **Optimistic concurrency through ``expected_revision``.**
   The caller passes the revision it loaded. If another writer
   bumped the row first, ``repo.update`` raises
   ``ConcurrencyError``. There is no "merge" path -- the UI must
   reload and re-apply. This is the plan's §10.2 rule: a running
   automation's edit never silently overwrites an in-flight one.

Field mutations flow through ``dataclasses.replace`` because the
entity only exposes the transitions the domain considers legal
(``with_status``, ``with_workflow_version``, ``with_soft_delete``).
Everything else -- name, description, model, triggers, contexts,
policies, budgets -- is a plain replacement of a field, guarded
by the same ``ValidationError`` machinery that ``__post_init__``
already enforces.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.automation_repo import (
    SqlAutomationRepository,
)
from omweb.automation.domain.automation.entity import (
    Automation,
    ModelSelection,
)
from omweb.automation.shared.errors import (
    ConcurrencyError,
    NotFoundError,
    ValidationError,
)
from omweb.automation.shared.logging import get_logger


logger = get_logger(__name__)


async def update_automation(
    *,
    session: AsyncSession,
    automation_id: str,
    expected_revision: int,
    name: str | None = None,
    description: str | None = None,
    workflow_version: int | None = None,
    triggers: tuple[dict[str, Any], ...] | None = None,
    context_config: dict[str, Any] | None = None,
    policies: dict[str, Any] | None = None,
    budgets: dict[str, Any] | None = None,
    concurrency: dict[str, Any] | None = None,
    failure_policy: dict[str, Any] | None = None,
    retention_policy: dict[str, Any] | None = None,
    provider_id: str | None = None,
    model_id: str | None = None,
    connection_id: str | None = None,
    now_iso: str,
) -> Automation:
    """Apply a partial update to an automation.

    Args:
        session: Open ``AsyncSession``. Repository commits.
        automation_id: Row to update. Missing row raises
            ``NotFoundError``.
        expected_revision: The revision the caller loaded.
            Mismatch raises ``ConcurrencyError``.
        name: New display name. Empty string is rejected.
        description: New description. Pass ``""`` to clear it
            (stored as ``None`` after normalization).
        triggers: Full replacement of the triggers tuple.
        context_config / policies / budgets / concurrency /
        failure_policy / retention_policy: Full replacement of
            the corresponding dict.
        provider_id / model_id / connection_id: Fields for the
            embedded ``ModelSelection``. Supplying any one
            triggers a merge against the current selection;
            the caller need not pass all three.
        now_iso: Timestamp for ``updated_at``.

    Returns:
        The updated entity, with ``revision`` incremented by one.

    Raises:
        NotFoundError: automation not found.
        ConcurrencyError: revision mismatch.
        ValidationError: any input fails domain invariants.
    """
    repo = SqlAutomationRepository(session)
    current = await repo.get(automation_id)
    if current is None:
        raise NotFoundError(
            f"Automation {automation_id!r} not found.",
            extra={"automation_id": automation_id},
        )

    if current.revision != expected_revision:
        raise ConcurrencyError(
            f"Automation {automation_id!r} revision mismatch: "
            f"expected {expected_revision}, "
            f"current {current.revision}.",
            extra={
                "automation_id": automation_id,
                "expected_revision": expected_revision,
                "current_revision": current.revision,
            },
        )

    updates: dict[str, Any] = {}

    if name is not None:
        if not name.strip():
            raise ValidationError(
                "Automation name must be non-empty when supplied.",
            )
        updates["name"] = name.strip()

    if description is not None:
        # Empty string clears; otherwise store as-is (whitespace
        # preserved inside the text body).
        updates["description"] = description.strip() or None

    if triggers is not None:
        updates["triggers"] = triggers

    if context_config is not None:
        updates["context_config"] = context_config

    if policies is not None:
        updates["policies"] = policies

    if budgets is not None:
        updates["budgets"] = budgets

    if concurrency is not None:
        updates["concurrency"] = concurrency

    if failure_policy is not None:
        updates["failure_policy"] = failure_policy

    if retention_policy is not None:
        updates["retention_policy"] = retention_policy

    if workflow_version is not None:
        if workflow_version < 1:
            raise ValidationError("workflow_version must be >= 1.")
        updates["workflow_version"] = workflow_version

    if (
        provider_id is not None
        or model_id is not None
        or connection_id is not None
    ):
        new_provider = (
            provider_id.strip()
            if provider_id is not None
            else current.model.provider_id
        )
        new_model = (
            model_id.strip()
            if model_id is not None
            else current.model.model_id
        )
        new_connection = (
            connection_id
            if connection_id is not None
            else current.model.connection_id
        )
        updates["model"] = ModelSelection(
            provider_id=new_provider,
            model_id=new_model,
            connection_id=new_connection,
        )

    if not updates:
        # Nothing to change. Return the current entity untouched
        # rather than bumping the revision for a no-op.
        return current

    updates["revision"] = current.revision + 1
    updates["updated_at"] = now_iso

    updated = replace(current, **updates)

    await repo.update(updated, expected_revision=expected_revision)

    # Best-effort subscription sync (see create.py for the
    # failure model). Runs on every update -- a change to any
    # trigger, whether adding an event or removing one, is
    # reflected in ``event_subscriptions``. Idempotent when
    # triggers are unchanged, so this is cheap on unrelated
    # field edits.
    try:
        from omweb.automation.connectors.subscriptions import (
            SubscriptionManager,
        )
        sync_result = await SubscriptionManager(
            session
        ).sync_for_automation(updated, now_iso=now_iso)
        logger.info(
            "automation.updated.subscriptions",
            extra={
                "automation_id": automation_id,
                "created": sync_result.created,
                "removed": sync_result.removed,
            },
        )
    except Exception as exc:
        logger.warning(
            "automation.updated.subscriptions_failed",
            extra={
                "automation_id": automation_id,
                "error": str(exc),
            },
        )

    # Best-effort schedule sync (P0-3b'): materialize changes to
    # ``automation.triggers`` into ``schedules`` rows. Matches the
    # create-path hook. Idempotent when triggers are unchanged,
    # so this is cheap on unrelated field edits.
    #
    # Failure handling mirrors the subscriptions block above: a
    # sync error is logged but does NOT roll back the update.
    # Recovery paths: the operator can re-save, or call the
    # manual /schedules API to rebuild the rows.
    try:
        from omweb.automation.application.schedules.sync import (
            sync_schedules_for_automation,
        )
        sched_created, sched_resumed, sched_paused = (
            await sync_schedules_for_automation(
                session=session,
                automation=updated,
                now_iso=now_iso,
            )
        )
        logger.info(
            "automation.updated.schedules",
            extra={
                "automation_id": automation_id,
                "created": sched_created,
                "resumed": sched_resumed,
                "paused": sched_paused,
            },
        )
    except Exception as exc:
        logger.warning(
            "automation.updated.schedules_failed",
            extra={
                "automation_id": automation_id,
                "error": str(exc),
            },
        )

    logger.info(
        "automation.updated",
        extra={
            "automation_id": automation_id,
            "from_revision": expected_revision,
            "to_revision": updated.revision,
            "changed_fields": sorted(
                k for k in updates if k not in ("revision", "updated_at")
            ),
        },
    )
    return updated


__all__ = ["update_automation"]
