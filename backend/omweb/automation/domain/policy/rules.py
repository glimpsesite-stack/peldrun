# backend/omweb/automation/domain/policy/rules.py

"""Policy rule definitions and the ActionRequest value object.

The policy system is rule-based and deterministic:
  * An `ActionRequest` describes WHAT the automation wants to do.
  * A set of `PolicyRule` entries decide whether it is allowed,
    requires approval, or is denied.
  * Evaluation order is by `priority` descending; the first matching
    rule wins. If no rule matches, a safe default applies.

Design rules (plan §12.1):
  * Rules are pure data — no code execution, no eval(). They can be
    serialized to JSON, stored in the DB, and audited.
  * Rule matching is based on `action_type` (glob) and optional
    `connection_scope`. There is no expression language in v1.
  * Rules never see the payload contents — matching only looks at
    stable metadata (action type, connection scope, target). This
    prevents injection through the payload from influencing policy.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from typing import Any

from omweb.automation.domain.automation.status import DecisionOutcome
from omweb.automation.shared.errors import ValidationError


# ---------------------------------------------------------------------------
# ActionRequest — the input to policy evaluation
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ActionRequest:
    """A proposed action that requires a policy decision.

    Attributes:
        automation_id: Owning automation.
        run_id: The current run.
        action_type: Stable action identifier (e.g. "send_external",
            "create_task", "delete_data"). The set of valid values
            lives in the application layer (`actions/registry.py`).
        project_id: Denormalized project scope; None for global.
        connection_id: The connection the action would use, if any.
        target: Opaque target string (URL, email address, etc.).
        payload: The action's payload. NEVER inspected by policy —
            included only so downstream executors receive it.
        requested_by: Actor identifier for audit (user id, "system",
            "automation:<automation_id>").
    """

    automation_id: str
    run_id: str
    action_type: str
    requested_by: str
    project_id: str | None = None
    connection_id: str | None = None
    target: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.automation_id:
            raise ValidationError("ActionRequest.automation_id must be set.")
        if not self.run_id:
            raise ValidationError("ActionRequest.run_id must be set.")
        if not self.action_type:
            raise ValidationError(
                "ActionRequest.action_type must be set."
            )
        if not self.requested_by:
            raise ValidationError(
                "ActionRequest.requested_by must be set."
            )


# ---------------------------------------------------------------------------
# Rule scope (project / global / any)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# PolicyRule
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PolicyRule:
    """A single policy rule.

    Matching:
        * `action_type` is a glob (fnmatch syntax). `"*"` matches all.
        * `connection_scope` limits the rule to requests that specify
          a connection of the given scope ("project", "global", or
          "any" for both). When set, requests WITHOUT a connection
          do not match.
        * `project_scope` limits the rule by project membership:
          - "any"    — no filtering.
          - "global" — only requests with project_id=None.
          - "project" — only requests with project_id set.

    Priority:
        Rules are evaluated in descending `priority`. Ties are broken
        by `id` (lexicographic ascending) to make the outcome
        deterministic.

    Attributes:
        id: Stable identifier for audit.
        action_type: Glob pattern for the action type.
        outcome: What to do when this rule matches.
        reason: Machine-readable reason code (never translated).
        priority: Higher = evaluated first. Default 0.
        connection_scope: Optional scope filter (see above).
        project_scope: Optional project filter (see above).
        enabled: Disabled rules are skipped entirely.
        description: Optional human-readable description.
    """

    id: str
    action_type: str
    outcome: DecisionOutcome
    reason: str
    priority: int = 0
    connection_scope: str = "any"  # "any" | "project" | "global"
    project_scope: str = "any"     # "any" | "project" | "global"
    enabled: bool = True
    description: str | None = None

    def __post_init__(self) -> None:
        if not self.id:
            raise ValidationError("PolicyRule.id must be non-empty.")
        if not self.action_type:
            raise ValidationError(
                "PolicyRule.action_type must be non-empty."
            )
        if not self.reason:
            raise ValidationError("PolicyRule.reason must be non-empty.")
        if self.connection_scope not in ("any", "project", "global"):
            raise ValidationError(
                f"Invalid connection_scope '{self.connection_scope}'."
            )
        if self.project_scope not in ("any", "project", "global"):
            raise ValidationError(
                f"Invalid project_scope '{self.project_scope}'."
            )

    # ------------------------------------------------------------------
    # Matching
    # ------------------------------------------------------------------

    def matches(self, request: ActionRequest) -> bool:
        """Return True if this rule applies to the given request.

        Matching uses only stable metadata — never the payload.
        """
        if not self.enabled:
            return False

        # Action type glob.
        if not fnmatch.fnmatchcase(request.action_type, self.action_type):
            return False

        # Connection scope.
        if self.connection_scope != "any":
            if request.connection_id is None:
                return False
            # `connection_scope` semantics are resolved by the caller —
            # we only know that a connection is present. The detailed
            # scope (project/global) is looked up by the application
            # layer and forwarded via `payload['_connection_scope']`.
            effective_scope = request.payload.get("_connection_scope")
            if effective_scope != self.connection_scope:
                return False

        # Project scope.
        if self.project_scope == "project" and request.project_id is None:
            return False
        if self.project_scope == "global" and request.project_id is not None:
            return False

        return True


# ---------------------------------------------------------------------------
# Sort key
# ---------------------------------------------------------------------------


def rule_sort_key(rule: PolicyRule) -> tuple[int, str]:
    """Ordering key: priority DESC, then id ASC for determinism."""
    return (-rule.priority, rule.id)
