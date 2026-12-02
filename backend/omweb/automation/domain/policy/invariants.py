# backend/omweb/automation/domain/policy/invariants.py

"""Hard-coded safety invariants checked before policy rules.

Invariants are different from policy rules:
  * Rules are DATA — configurable, overrideable, per-automation.
  * Invariants are CODE — they represent non-negotiable safety
    requirements that no automation configuration can waive.

Examples (plan §10.6 and §12.1):
  * External sends MUST have a `connection_id`.
  * Delete-data actions ALWAYS require explicit approval.
  * Legal-threat / complaint actions ALWAYS escalate (approval).
  * Any action that touches sensitive data MUST require approval.

If an invariant fails:
  * The `check_invariants()` helper returns a `Decision` that either
    DENIES or requires APPROVAL — the engine respects it verbatim.
  * A `matched_rule_id` of the form `"invariant:<code>"` is set so
    audits can distinguish invariants from rules.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from dataclasses import dataclass

from omweb.automation.domain.policy.decisions import (
    Decision,
    deny,
    require_approval,
)
from omweb.automation.domain.policy.rules import ActionRequest


# ---------------------------------------------------------------------------
# Registry of invariant checks
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InvariantCheck:
    """A single named invariant that may produce a Decision.

    Attributes:
        code: Stable identifier (used in `matched_rule_id`).
        description: Human-readable purpose.
    """

    code: str
    description: str

    def evaluate(self, request: ActionRequest) -> Decision | None:
        """Return a Decision if the request violates this invariant."""
        raise NotImplementedError


# ---------------------------------------------------------------------------
# Built-in invariants
# ---------------------------------------------------------------------------


class _ExternalRequiresConnection(InvariantCheck):
    """Any send_external* action requires a connection.

    Reason: without a connection the executor has no credentials and
    no target channel. Allowing the action without a connection would
    silently fail — better to deny immediately so the UI can prompt.
    """

    def __init__(self) -> None:
        super().__init__(
            code="external_requires_connection",
            description=(
                "External action requires a connection to be specified."
            ),
        )

    def evaluate(self, request: ActionRequest) -> Decision | None:
        if request.action_type.startswith("send_external"):
            if not request.connection_id:
                return deny(
                    reason="invariant_external_requires_connection",
                    matched_rule_id=f"invariant:{self.code}",
                )
        return None


class _DeleteDataRequiresApproval(InvariantCheck):
    """Any delete_data action requires explicit human approval.

    Reason: deletion is irreversible (soft-delete still removes from
    user-visible scope), and the plan (§10.6) mandates approval for
    destructive operations.
    """

    def __init__(self) -> None:
        super().__init__(
            code="delete_data_requires_approval",
            description=(
                "Data-deletion actions always require human approval."
            ),
        )

    def evaluate(self, request: ActionRequest) -> Decision | None:
        if request.action_type == "delete_data":
            return require_approval(
                reason="invariant_delete_data_requires_approval",
                approval_kind="destructive",
                matched_rule_id=f"invariant:{self.code}",
            )
        return None


class _ExternalTargetRequired(InvariantCheck):
    """send_external actions must carry a non-empty `target`."""

    def __init__(self) -> None:
        super().__init__(
            code="external_target_required",
            description=(
                "External actions require an explicit target."
            ),
        )

    def evaluate(self, request: ActionRequest) -> Decision | None:
        if request.action_type.startswith("send_external"):
            if not request.target or not request.target.strip():
                return deny(
                    reason="invariant_external_target_required",
                    matched_rule_id=f"invariant:{self.code}",
                )
        return None


#: Ordered tuple of every built-in invariant check.
_BUILTIN_INVARIANTS: tuple[InvariantCheck, ...] = (
    _ExternalRequiresConnection(),
    _ExternalTargetRequired(),
    _DeleteDataRequiresApproval(),
)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def check_invariants(request: ActionRequest) -> Decision | None:
    """Run every built-in invariant against the request.

    Returns:
        The first Decision produced by a violated invariant, or None
        if all invariants hold. The engine treats a non-None result
        as final — rules are NOT evaluated.
    """
    for inv in _BUILTIN_INVARIANTS:
        result = inv.evaluate(request)
        if result is not None:
            return result
    return None
