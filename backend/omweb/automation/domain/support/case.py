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
        handling_mode: Who is currently driving the conversation.
            ``"bot"`` (default) -- the automation answers inbound
            messages. ``"human"`` -- a human operator has taken
            over; the automation MUST NOT create runs for new
            inbound messages until the case is handed back
            (explicitly or via SLA expiry).
        handling_mode_updated_at: ISO 8601 UTC of the last
            handling_mode change. ``None`` until the first switch.
        sla_expires_at: When ``handling_mode="human"``, the ISO
            8601 UTC instant at which the bot resumes automatically
            unless the human extends it. ``None`` means "no SLA"
            (human keeps the case indefinitely).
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
    handling_mode: str = "bot"
    handling_mode_updated_at: str | None = None
    sla_expires_at: str | None = None
    archived_at: str | None = None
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
        if self.handling_mode not in ("bot", "human"):
            raise ValidationError(
                f"Invalid Case.handling_mode "
                f"{self.handling_mode!r}; expected 'bot' or "
                f"'human'."
            )

    @property
    def is_terminal(self) -> bool:
        return is_case_terminal(self.status)

    @property
    def is_bot_handling(self) -> bool:
        """True when the automation drives inbound replies."""
        return self.handling_mode == "bot"

    @property
    def is_human_handling(self) -> bool:
        """True when a human operator drives inbound replies."""
        return self.handling_mode == "human"

    def is_sla_expired(self, now_iso: str) -> bool:
        """True when a human-handed case has outlived its SLA.

        Returns ``False`` when ``handling_mode != "human"`` (the
        concept does not apply) or when no ``sla_expires_at`` is
        set (infinite human control -- the operator opted out of
        automatic handback).

        ``now_iso`` MUST be an ISO 8601 UTC string in the same
        format used everywhere else in the platform (ending in
        ``"Z"``); lexicographic comparison is valid only under
        that invariant.
        """
        if not self.is_human_handling:
            return False
        if self.sla_expires_at is None:
            return False
        return now_iso >= self.sla_expires_at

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

    def with_archived_at(self, *, now_iso: str) -> "Case":
        """Mark this case as archived (hidden from active view).

        Idempotent: calling twice returns a Case with the same
        ``archived_at`` (the earlier timestamp is preserved).
        The archive worker applies this via raw UPDATE (batch
        path), so this helper is for single-case callers and
        for tests.
        """
        if self.archived_at is not None:
            return self
        return replace(
            self,
            archived_at=now_iso,
            updated_at=now_iso,
        )

    def with_handling_mode(
        self,
        mode: str,
        *,
        now_iso: str,
        sla_expires_at: str | None = None,
    ) -> "Case":
        """Switch who drives the conversation.

        Args:
            mode: ``"bot"`` or ``"human"``.
            now_iso: ISO 8601 UTC timestamp of the switch.
            sla_expires_at: When ``mode="human"``, the ISO 8601
                UTC instant at which the bot resumes. When
                ``mode="bot"`` the value is ignored and cleared
                -- an SLA only makes sense for human handling.

        Returns:
            A new ``Case`` with the updated fields.

        Raises:
            ValidationError: when ``mode`` is not one of the two
                allowed values.
        """
        if mode not in ("bot", "human"):
            raise ValidationError(
                f"Invalid handling_mode {mode!r}; expected "
                f"'bot' or 'human'."
            )
        return replace(
            self,
            handling_mode=mode,
            handling_mode_updated_at=now_iso,
            sla_expires_at=(
                sla_expires_at if mode == "human" else None
            ),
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
    handling_mode: str = "bot",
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
        handling_mode=handling_mode,
    )
