# backend/omweb/automation/application/workflows/publish.py

"""
Publish use-case: promote the latest V2 graph version to active.

Design
------
The automation row stores a single integer `workflow_version` that
points to the "active" version inside `workflow_versions`. Executors
(triggers, runs) read this field when they start. Writing a new
version via `PUT /graph` does NOT change it — that is a deliberate
separation between "drafting" and "activating", so a user can save
many times before deciding which version goes live.

Publishing is that decision: it bumps `workflow_version` to point at
a specific version (default = latest). It is idempotent — calling it
again with the same target is a no-op that returns the same result.

The function below is written against two repository protocols and
depends on nothing from FastAPI or SQLAlchemy, keeping it unit-
testable and reusable from scripts.

Adapt the `_repo` calls to match your actual repository classes.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional, Protocol


# ---------------------------------------------------------------------------
# Repository protocols (adapt to your actual interfaces)
# ---------------------------------------------------------------------------


class AutomationRecord(Protocol):
    id: str
    revision: int
    workflow_version: int


class WorkflowVersionRecord(Protocol):
    version: int
    schema_version: int


class AutomationRepository(Protocol):
    async def get(self, automation_id: str) -> Optional[AutomationRecord]: ...

    async def update_workflow_version(
        self,
        automation_id: str,
        *,
        workflow_version: int,
        expected_revision: int,
    ) -> AutomationRecord: ...


class WorkflowRepository(Protocol):
    async def get_latest_version_for_automation(
        self, automation_id: str
    ) -> Optional[WorkflowVersionRecord]: ...

    async def get_version_for_automation(
        self, automation_id: str, version: int
    ) -> Optional[WorkflowVersionRecord]: ...


# ---------------------------------------------------------------------------
# Result / errors
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PublishResult:
    automation_id: str
    published_version: int
    previous_version: int
    published_at: datetime


class PublishError(Exception):
    """Raised for any user-facing failure of the publish flow."""

    def __init__(self, code: str, message: str, extra: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra or {}


# ---------------------------------------------------------------------------
# Use-case
# ---------------------------------------------------------------------------


async def publish_workflow(
    automation_id: str,
    *,
    automations: AutomationRepository,
    workflows: WorkflowRepository,
    target_version: Optional[int] = None,
    expected_revision: Optional[int] = None,
    actor: str = "operator",
) -> PublishResult:
    """
    Publish `target_version` (or the latest saved version) of the
    automation's workflow.

    Parameters
    ----------
    target_version
        Optional. When given, publish exactly this version. When
        omitted, publish the latest version in the repository.
    expected_revision
        Optional. When given, reject the request if the automation's
        revision has changed since the caller last read it. Guards
        against two people publishing concurrently.
    """

    # 1. Load automation
    automation = await automations.get(automation_id)
    if automation is None:
        raise PublishError(
            "automation_not_found",
            f"Automation '{automation_id}' does not exist.",
        )

    # 2. Optimistic concurrency
    if expected_revision is not None and automation.revision != expected_revision:
        raise PublishError(
            "revision_conflict",
            (
                f"Automation was modified (expected revision "
                f"{expected_revision}, current {automation.revision}). "
                "Reload and retry."
            ),
            extra={
                "expected_revision": expected_revision,
                "current_revision": automation.revision,
            },
        )

    # 3. Resolve target version
    if target_version is not None:
        workflow_version = await workflows.get_version_for_automation(
            automation_id, target_version
        )
        if workflow_version is None:
            raise PublishError(
                "version_not_found",
                f"Workflow version {target_version} does not exist.",
            )
    else:
        workflow_version = await workflows.get_latest_version_for_automation(
            automation_id
        )
        if workflow_version is None:
            raise PublishError(
                "no_workflow",
                "No workflow has been saved for this automation yet. "
                "Build and save one before publishing.",
            )

    # 4. Require V2
    if workflow_version.schema_version != 2:
        raise PublishError(
            "legacy_workflow",
            (
                "The latest workflow uses the legacy V1 format. "
                "Migrate to V2 before publishing."
            ),
        )

    # 5. Idempotency — publishing the already-active version is a
    # no-op result. Still touch the DB? No: skip the update, return
    # the same success payload so the UI is idempotent too.
    if automation.workflow_version == workflow_version.version:
        return PublishResult(
            automation_id=automation_id,
            published_version=workflow_version.version,
            previous_version=automation.workflow_version,
            published_at=datetime.now(timezone.utc),
        )

    # 6. Update automation — atomic, guarded by revision
    previous_version = automation.workflow_version
    await automations.update_workflow_version(
        automation_id,
        workflow_version=workflow_version.version,
        expected_revision=automation.revision,
    )

    return PublishResult(
        automation_id=automation_id,
        published_version=workflow_version.version,
        previous_version=previous_version,
        published_at=datetime.now(timezone.utc),
    )
