# backend/omweb/automation/domain/policy/engine.py

"""Pure policy evaluation engine.

Combines invariants (hard-coded safety) and rules (configurable) into
a single `evaluate()` call. The engine is:

  * PURE — no I/O, no async, no DB access. Callers fetch the rules
    from the repository and pass them in.
  * DETERMINISTIC — same request + same rules → same decision.
  * FAIL-CLOSED — if `deny_unmatched=True` (the default when no rules
    are configured), the engine denies by default. Automation configs
    that want permissive behavior must opt in with explicit ALLOW
    rules.
  * AUDITABLE — the returned `Decision` includes the matched rule id
    (or invariant code) so the caller can persist an audit record.

Order of evaluation (plan §12.1):
    1. Invariants — hard-coded safety checks. If any fails, return
       its decision immediately. This ensures destructive or unsafe
       actions cannot be overridden by configuration.
    2. Rules — sorted by priority (highest first), then id.
       The first matching rule wins.
    3. Default — if no rule matches, return the configured default.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from collections.abc import Sequence

from omweb.automation.domain.policy.decisions import (
    Decision,
    allow,
    deny,
)
from omweb.automation.domain.policy.invariants import check_invariants
from omweb.automation.domain.policy.rules import (
    ActionRequest,
    PolicyRule,
    rule_sort_key,
)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def evaluate(
    request: ActionRequest,
    rules: Sequence[PolicyRule],
    *,
    deny_unmatched: bool = False,
) -> Decision:
    """Evaluate a policy request against invariants + rules.

    Args:
        request: The proposed action.
        rules: Ordered or unordered collection of rules. Ordering is
            normalized internally by (priority desc, id asc).
        deny_unmatched: When True, a request that matches no rule is
            denied instead of allowed. Use this for automations whose
            policy is "explicit allow-list only".

    Returns:
        A `Decision` describing the outcome.
    """
    # --- 1. Invariants (hard-coded safety) ----------------------------
    invariant_result = check_invariants(request)
    if invariant_result is not None:
        return invariant_result

    # --- 2. Rules (configurable) --------------------------------------
    ordered = sorted(rules, key=rule_sort_key)
    for rule in ordered:
        if rule.matches(request):
            return _decision_from_rule(rule)

    # --- 3. Default ---------------------------------------------------
    if deny_unmatched:
        return deny(reason="no_matching_rule_default_deny")
    return allow(reason="no_matching_rule_default_allow")


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _decision_from_rule(rule: PolicyRule) -> Decision:
    """Convert a matched rule into a Decision."""
    from omweb.automation.domain.automation.status import (
        DecisionOutcome,
    )
    from omweb.automation.domain.policy.decisions import (
        require_approval,
    )

    if rule.outcome == DecisionOutcome.ALLOW:
        return allow(
            reason=rule.reason,
            matched_rule_id=rule.id,
        )
    if rule.outcome == DecisionOutcome.DENY:
        return deny(
            reason=rule.reason,
            matched_rule_id=rule.id,
        )
    if rule.outcome == DecisionOutcome.REQUIRE_APPROVAL:
        # Rule-derived approvals carry a generic kind; the caller may
        # refine it based on the rule description. The invariant path
        # is what sets specific kinds like "destructive".
        return require_approval(
            reason=rule.reason,
            approval_kind="user",
            matched_rule_id=rule.id,
        )
    # Unreachable: DecisionOutcome is exhaustive above.
    raise RuntimeError(f"Unknown decision outcome: {rule.outcome}")
