# backend/omweb/automation/domain/support/case.py

"""Pure domain entity for a Case (a customer issue/request).

A Case is the running conversation container for a single issue. It
holds no messages directly — messages live in `case_messages` and are
attached via `case_id` — but the Case exposes its current lifecycle
state and the transitions allowed (plan §10.3).

Rules:
  * The full state machine is centralized in `lifecycle.py`.
  * `external_thread_key` ties the case to the external system's
    concept of a thread (e.g. Telegram chat_id, email References).
  * `assigned_to` is a nullable human actor (user id).

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from omweb.automation.domain.automation.status import CaseStatus
from omweb.automation.domain.support.lifecycle import (
    assert_case_transition,
    is_case_terminal,
)
from omweb.automation.shared.errors import ValidationError
from omweb.automation.shared.ids import new_id


@dataclass(frozen=True, slots=True)
class Case:
    """Immutable snapshot of a Case.

    Attributes:
        id: UUIDv7 identifier.
        project_id: Scope.
        contact_id: Owning contact.
        connection_id: Which external channel created the case.
        external_thread_key: Channel-specific thread identifier.
        subject: Optional subject/short title.
        category: Free-form category assigned by the classifier.
        priority: "low" | "normal" | "high" | "urgent".
        status: Lifecycle state.
        assigned_to: Human assignee (nullable).
        created_at: ISO 8601 UTC.
        updated_at: ISO 8601 UTC.
        resolved_at: Set when status becomes resolved.
        closed_at: Set when status becomes closed.
        metadata: Free-form extra fields (JSON-safe).
    """

    id: str
    project_id: str | None
    contact_id: str
    connection_id: str
    external_thread_key: str
    status: CaseStatus
    created_at: str
    updated_at: str
    subject: str | None = None
    category: str | None = None
    priority: str = "normal"
    assigned_to: str | None = None
    resolved_at: str | None = None
    closed_at: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.id:
            raise ValidationError("Case.id must be non-empty.")
        if not self.contact_id:
            raise ValidationError("Case.contact_id must be non-empty.")
        if not self.connection_id:
            raise ValidationError("Case.connection_id must be non-empty.")
        if not self.external_thread_key:
            raise ValidationError(
                "Case.external_thread_key must be non-empty."
            )
        if self.priority not in ("low", "normal", "high", "urgent"):
            raise ValidationError(
                f"Invalid Case.priority '{self.priority}'."
            )

    @property
    def is_terminal(self) -> bool:
        return is_case_terminal(self.status)

    # ------------------------------------------------------------------
    # Transitions
    # ------------------------------------------------------------------

    def with_status(
        self,
        target: CaseStatus,
        *,
        now_iso: str,
    ) -> "Case":
        assert_case_transition(self.status, target)
        resolved_at = self.resolved_at
        closed_at = self.closed_at
        if target == CaseStatus.RESOLVED and resolved_at is None:
            resolved_at = now_iso
        if target == CaseStatus.CLOSED and closed_at is None:
            closed_at = now_iso
        return replace(
            self,
            status=target,
            resolved_at=resolved_at,
            closed_at=closed_at,
            updated_at=now_iso,
        )


def new_case(
    *,
    project_id: str | None,
    contact_id: str,
    connection_id: str,
    external_thread_key: str,
    now_iso: str,
    subject: str | None = None,
    priority: str = "normal",
) -> Case:
    return Case(
        id=new_id(),
        project_id=project_id,
        contact_id=contact_id,
        connection_id=connection_id,
        external_thread_key=external_thread_key,
        status=CaseStatus.OPEN,
        created_at=now_iso,
        updated_at=now_iso,
        subject=subject,
        priority=priority,
    )
