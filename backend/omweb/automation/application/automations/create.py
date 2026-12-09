# backend/omweb/automation/application/automations/create.py

"""Use case: create an Automation definition.

Wraps the domain factory with input validation and persistence.

Concurrency contract
--------------------
``SqlAutomationRepository.add`` commits internally (per the
``AutomationRepository`` port contract). This use case therefore
does NOT commit; the caller must not open an outer transaction
that expects to commit here -- doing so would produce a double
commit, which SQLite tolerates but which would break the moment
the storage layer migrates to something stricter.

Validation layers
-----------------
1. Structural (this module): required fields, enum membership,
   scope consistency. Anything a caller sends gets checked here
   before a domain entity is built.
2. Semantic (``validate.py``): triggers parse, model exists,
   workflow referenced. Deliberately kept separate so the create
   path stays cheap and the validate endpoint can be called on
   an existing automation without re-running side effects.

Caller responsibilities
-----------------------
The endpoint (``api/v1/automations.py``) opens the session and
maps ``ValidationError`` to HTTP 400. This module never returns
HTTP-aware objects.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.automation_repo import (
    SqlAutomationRepository,
)
from omweb.automation.domain.automation.entity import (
    Automation,
    AutomationScope,
    ModelSelection,
    new_automation,
)
from omweb.automation.domain.automation.status import ScopeType
from omweb.automation.shared.errors import ValidationError
from omweb.automation.shared.logging import get_logger


logger = get_logger(__name__)


async def create_automation(
    *,
    session: AsyncSession,
    name: str,
    scope_type: str,
    project_id: str | None,
    workflow_version: int,
    provider_id: str,
    model_id: str,
    connection_id: str | None = None,
    triggers: tuple[dict[str, Any], ...] = (),
    description: str | None = None,
    context_config: dict[str, Any] | None = None,
    policies: dict[str, Any] | None = None,
    budgets: dict[str, Any] | None = None,
    concurrency: dict[str, Any] | None = None,
    failure_policy: dict[str, Any] | None = None,
    retention_policy: dict[str, Any] | None = None,
    now_iso: str,
) -> Automation:
    """Create one Automation and persist it.

    Args:
        session: Open ``AsyncSession``. The repository commits
            internally.
        name: Display name. Whitespace-only is rejected.
        scope_type: ``"global"`` or ``"project"``.
        project_id: Required for project scope, forbidden for
            global scope. Enforced by ``AutomationScope``.
        workflow_version: Active workflow version (>= 1).
        provider_id: Model provider (e.g. ``"deepseek"``).
        model_id: Concrete model (e.g. ``"deepseek-chat"``).
        connection_id: Optional connection used to reach the
            provider, when the provider requires one.
        triggers: Serialized trigger definitions. Never validated
            here -- see ``validate.py``.
        description: Free-form optional text.
        context_config / policies / budgets / concurrency /
        failure_policy / retention_policy: Serialized JSON
            configuration. Stored as-is; the workflow engine
            consumes them at run time.

    Returns:
        The freshly persisted ``Automation`` (revision=1).

    Raises:
        ValidationError: empty name, bad scope, bad workflow
            version, missing provider/model, invalid scope tuple.
    """
    if not name or not name.strip():
        raise ValidationError(
            "Automation name must be non-empty.",
            extra={"name": name},
        )
    if workflow_version < 1:
        raise ValidationError(
            "workflow_version must be >= 1.",
            extra={"workflow_version": workflow_version},
        )
    if not provider_id or not provider_id.strip():
        raise ValidationError(
            "provider_id must be non-empty.",
            extra={"provider_id": provider_id},
        )
    if not model_id or not model_id.strip():
        raise ValidationError(
            "model_id must be non-empty.",
            extra={"model_id": model_id},
        )

    try:
        scope_enum = ScopeType(scope_type)
    except ValueError as exc:
        raise ValidationError(
            f"Invalid scope_type {scope_type!r}. "
            f"Allowed: {[s.value for s in ScopeType]}.",
            extra={"scope_type": scope_type},
        ) from exc

    # ``AutomationScope.__post_init__`` rejects the project_id /
    # scope_type combinations the caller might get wrong
    # (project scope without id, global scope with id).
    scope = AutomationScope(
        type=scope_enum,
        project_id=project_id,
    )

    model = ModelSelection(
        provider_id=provider_id.strip(),
        model_id=model_id.strip(),
        connection_id=connection_id,
    )

    automation = new_automation(
        name=name.strip(),
        scope=scope,
        workflow_version=workflow_version,
        model=model,
        triggers=triggers,
        description=description,
        context_config=context_config,
        policies=policies,
        budgets=budgets,
        concurrency=concurrency,
        failure_policy=failure_policy,
        retention_policy=retention_policy,
        now_iso=now_iso,
    )

    repo = SqlAutomationRepository(session)
    await repo.add(automation)

    # Best-effort subscription sync: materialize any event
    # triggers into ``event_subscriptions`` rows so the inbox
    # worker can dispatch inbound events to this automation.
    # Failure is logged, not raised -- the automation is already
    # committed and remains usable via manual/schedule triggers.
    # The operator can recover via the manual re-sync endpoint.
    try:
        from omweb.automation.connectors.subscriptions import (
            SubscriptionManager,
        )
        sync_result = await SubscriptionManager(
            session
        ).sync_for_automation(automation, now_iso=now_iso)
        logger.info(
            "automation.created.subscriptions",
            extra={
                "automation_id": automation.id,
                "created": sync_result.created,
                "removed": sync_result.removed,
            },
        )
    except Exception as exc:
        logger.warning(
            "automation.created.subscriptions_failed",
            extra={
                "automation_id": automation.id,
                "error": str(exc),
            },
        )

    # Best-effort schedule sync: materialize any
    # ``type == "schedule"`` entries in ``automation.triggers``
    # into ``schedules`` rows so the SchedulerWorker can
    # dispatch this automation. Same failure-isolation pattern
    # as the subscription sync above -- a sync failure does not
    # roll back the automation, and recovery is available via
    # the update path or the manual /schedules API.
    try:
        from omweb.automation.application.schedules.sync import (
            sync_schedules_for_automation,
        )
        sched_created, sched_resumed, sched_paused = (
            await sync_schedules_for_automation(
                session=session,
                automation=automation,
                now_iso=now_iso,
            )
        )
        logger.info(
            "automation.created.schedules",
            extra={
                "automation_id": automation.id,
                "created": sched_created,
                "resumed": sched_resumed,
                "paused": sched_paused,
            },
        )
    except Exception as exc:
        logger.warning(
            "automation.created.schedules_failed",
            extra={
                "automation_id": automation.id,
                "error": str(exc),
            },
        )

    logger.info(
        "automation.created",
        extra={
            "automation_id": automation.id,
            "name": automation.name,
            "scope_type": automation.scope.type.value,
            "project_id": automation.scope.project_id,
            "workflow_version": automation.workflow_version,
        },
    )
    return automation


__all__ = ["create_automation"]
