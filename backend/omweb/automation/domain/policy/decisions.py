# backend/omweb/automation/domain/policy/decisions.py

"""Decision value object — the output of policy evaluation.

A `Decision` is immutable and carries everything the application
layer needs to act:
  * the outcome (allow / deny / require_approval),
  * a stable reason code (never translated — matches the `reason`
    field on `PolicyRule`),
  * for approval outcomes, the approval kind so the UI can render
    the correct approval form,
  * optional metadata for audit (rule id, invariant code).

Design rules:
  * `reason` is a machine-readable code. Human messages are produced
    by the frontend using the reason.
  * The decision NEVER embeds the payload — the application layer
    keeps the payload until the action executes.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from omweb.automation.domain.automation.status import DecisionOutcome


# ---------------------------------------------------------------------------
# Decision
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Decision:
    """The result of policy evaluation for a single ActionRequest.

    Attributes:
        outcome: The final verdict.
        reason: Stable machine-readable reason code.
        approval_kind: For REQUIRE_APPROVAL, distinguishes the kind of
            approval needed ("risk_policy", "budget_limit", "user").
        matched_rule_id: The rule id that produced this outcome, if any.
            None when the outcome came from an invariant or the
            default.
        metadata: Optional audit fields (rule priority, etc.).
    """

    outcome: DecisionOutcome
    reason: str
    approval_kind: str | None = None
    matched_rule_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.reason:
            raise ValueError("Decision.reason must be non-empty.")
        if (
            self.outcome == DecisionOutcome.REQUIRE_APPROVAL
            and not self.approval_kind
        ):
            raise ValueError(
                "REQUIRE_APPROVAL decisions must specify approval_kind."
            )
        if (
            self.outcome != DecisionOutcome.REQUIRE_APPROVAL
            and self.approval_kind is not None
        ):
            raise ValueError(
                "approval_kind is only valid for REQUIRE_APPROVAL."
            )

    # ------------------------------------------------------------------
    # Convenience predicates
    # ------------------------------------------------------------------

    @property
    def is_allow(self) -> bool:
        return self.outcome == DecisionOutcome.ALLOW

    @property
    def is_deny(self) -> bool:
        return self.outcome == DecisionOutcome.DENY

    @property
    def is_approval_required(self) -> bool:
        return self.outcome == DecisionOutcome.REQUIRE_APPROVAL


# ---------------------------------------------------------------------------
# Factories (enforce correct construction)
# ---------------------------------------------------------------------------


def allow(*, reason: str = "allowed", matched_rule_id: str | None = None) -> Decision:
    """Return an ALLOW decision."""
    return Decision(
        outcome=DecisionOutcome.ALLOW,
        reason=reason,
        matched_rule_id=matched_rule_id,
    )


def deny(
    *,
    reason: str,
    matched_rule_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> Decision:
    """Return a DENY decision."""
    return Decision(
        outcome=DecisionOutcome.DENY,
        reason=reason,
        matched_rule_id=matched_rule_id,
        metadata=metadata or {},
    )


def require_approval(
    *,
    reason: str,
    approval_kind: str,
    matched_rule_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> Decision:
    """Return a REQUIRE_APPROVAL decision."""
    return Decision(
        outcome=DecisionOutcome.REQUIRE_APPROVAL,
        reason=reason,
        approval_kind=approval_kind,
        matched_rule_id=matched_rule_id,
        metadata=metadata or {},
    )
