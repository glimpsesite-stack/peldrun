# backend/omweb/automation/application/actions/broker.py

"""Policy Broker use case.

The single gatekeeper between the Workflow Engine and any
action. ``authorize_action`` records a decision for every call,
regardless of outcome, so the audit trail is complete by
construction.

Decision precedence (first match wins)
--------------------------------------

1. **Re-authorization**: a previously approved approval for the
   same ``(run_id, action_type, action_ref)`` triple short-
   circuits the flow with ``allow / approval_granted``. Makes
   retries idempotent.

2. **Automation exists**: missing automation -> ``deny /
   automation_not_found``. Cheap, structural.

3. **Budget**: ``BudgetPort.within_run_limit`` failing ->
   ``require_approval / budget_exceeded``. The plan (§40) treats
   budget overruns as a "needs approval" condition, not an
   outright denial.

4. **Policies**: first matching rule (most-specific policy
   first) decides. ``allow``, ``deny``, and ``require_approval``
   all carry through with the policy's reason attached.

5. **No policy matched**: default ``allow / no_policy_default``.
   Rationale: the plan (§32) enumerates default behavior per
   action type in the SUPPORT context; for the core broker, the
   only actions that can reach this method are ones whose
   connector/action pair has been registered by the operator.
   If the operator registered the action, they have already
   opted in. Hardening the default to ``deny`` would break every
   automation on first creation, forcing a policy document
   before the first run -- a worse UX with no security gain
   (Phase 10's ActionRegistry is the real allowlist).

Failure modes:

* Empty ``action_type`` -> ``ValidationError`` (programmer error).
* Invalid ``approval_ttl_seconds`` -> ``ValidationError``.
* DB failure mid-write -> propagates (the executor fails the
  step; the next attempt re-runs the whole authorize).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from omweb.automation.ports.approval import ApprovalPort
from omweb.automation.ports.automation_repository import (
    AutomationRepository,
)
from omweb.automation.ports.budget import BudgetPort
from omweb.automation.ports.policy import (
    ActionRequest,
    Decision,
    Policy,
    PolicyRepositoryProtocol,
)
from omweb.automation.shared.errors import ValidationError
from omweb.automation.shared.ids import new_id


logger = logging.getLogger("omweb.automation.actions.broker")


_ACTION_TYPE_ANY = "*"


# ---------------------------------------------------------------------------
# ISO helper
# ---------------------------------------------------------------------------


def _add_seconds(iso: str, seconds: int) -> str:
    """Return ``iso + seconds`` as a canonical UTC ISO string."""
    base = iso[:-1] + "+00:00" if iso.endswith("Z") else iso
    dt = datetime.fromisoformat(base)
    return (
        (dt + timedelta(seconds=int(seconds)))
        .astimezone(timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


# ---------------------------------------------------------------------------
# Broker
# ---------------------------------------------------------------------------


class PolicyBroker:
    """Deterministic decision gatekeeper.

    The broker does NOT execute actions. It records decisions,
    creates approval requests, and returns the outcome. Phase 10
    (Connectors) is where an approved action is actually
    dispatched.
    """

    def __init__(
        self,
        *,
        approval_port: ApprovalPort,
        policy_repo: PolicyRepositoryProtocol,
        automation_repo: AutomationRepository,
        budget_port: BudgetPort,
    ) -> None:
        self._approval_port = approval_port
        self._policy_repo = policy_repo
        self._automation_repo = automation_repo
        self._budget_port = budget_port

    async def authorize_action(
        self,
        request: ActionRequest,
        *,
        now_iso: str,
        approval_ttl_seconds: int = 3600,
    ) -> Decision:
        """Evaluate ``request`` and return a ``Decision``.

        See the module docstring for the precedence rules.
        """
        # ---- Structural validation ------------------------------
        if (
            not isinstance(request.action_type, str)
            or not request.action_type.strip()
        ):
            raise ValidationError(
                "authorize_action requires a non-empty "
                "action_type.",
                extra={"action_type": request.action_type},
            )
        if approval_ttl_seconds <= 0:
            raise ValidationError(
                "approval_ttl_seconds must be positive.",
                extra={"approval_ttl_seconds": approval_ttl_seconds},
            )

        # ---- 1. Expire stale approvals (cheap housekeeping) -----
        await self._approval_port.expire_stale(now_iso=now_iso)

        # ---- 2. Re-authorization --------------------------------
        approved = await self._approval_port.find_approved(
            run_id=request.run_id,
            action_type=request.action_type,
            action_ref=request.action_ref,
        )
        if approved is not None:
            return await self._record(
                request,
                now_iso,
                decision="allow",
                reason_code="approval_granted",
                reason_detail={
                    "approval_id": approved.approval_id,
                    "decided_at": approved.decided_at,
                },
            )

        # ---- 3. Automation existence ----------------------------
        automation = await self._automation_repo.get(
            request.automation_id
        )
        if automation is None:
            return await self._record(
                request,
                now_iso,
                decision="deny",
                reason_code="automation_not_found",
                reason_detail={
                    "automation_id": request.automation_id,
                },
            )

        # ---- 4. Budget check ------------------------------------
        max_run_tokens = self._read_max_run_tokens(automation)
        if max_run_tokens is not None:
            within = await self._budget_port.within_run_limit(
                request.run_id,
                max_run_tokens=max_run_tokens,
            )
            if not within:
                return await self._record_with_approval(
                    request,
                    now_iso,
                    approval_ttl_seconds=approval_ttl_seconds,
                    reason_code="budget_exceeded",
                    reason_detail={
                        "max_run_tokens": max_run_tokens,
                        "run_id": request.run_id,
                    },
                    policy_id=None,
                )

        # ---- 5. Policy evaluation -------------------------------
        policies = await self._policy_repo.find_for_scope(
            automation_id=request.automation_id,
            project_id=request.project_id,
        )
        match = self._find_matching_rule(
            policies, request.action_type
        )
        if match is None:
            return await self._record(
                request,
                now_iso,
                decision="allow",
                reason_code="no_policy_default",
            )

        policy, rule = match
        rule_decision = rule.get("decision", "deny")
        rule_reason = rule.get("reason", "")
        detail = {
            "policy_id": policy.policy_id,
            "policy_name": policy.name,
            "policy_scope": policy.scope_type,
            "rule_reason": rule_reason,
        }

        if rule_decision == "allow":
            return await self._record(
                request,
                now_iso,
                decision="allow",
                reason_code="policy_matched_allow",
                reason_detail=detail,
                policy_id=policy.policy_id,
            )
        if rule_decision == "deny":
            return await self._record(
                request,
                now_iso,
                decision="deny",
                reason_code="policy_matched_deny",
                reason_detail=detail,
                policy_id=policy.policy_id,
            )
        if rule_decision == "require_approval":
            return await self._record_with_approval(
                request,
                now_iso,
                approval_ttl_seconds=approval_ttl_seconds,
                reason_code="policy_matched_require_approval",
                reason_detail=detail,
                policy_id=policy.policy_id,
            )

        # Unknown rule decision -- fail closed.
        logger.warning(
            "broker.unknown_rule_decision",
            extra={
                "policy_id": policy.policy_id,
                "rule": rule,
            },
        )
        return await self._record(
            request,
            now_iso,
            decision="deny",
            reason_code="unknown_policy_decision",
            reason_detail=detail,
            policy_id=policy.policy_id,
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    @staticmethod
    def _read_max_run_tokens(automation) -> int | None:
        budgets = getattr(automation, "budgets", None)
        if not isinstance(budgets, dict):
            return None
        raw = budgets.get("max_run_tokens")
        if isinstance(raw, bool):
            return None
        if isinstance(raw, int) and raw > 0:
            return raw
        return None

    @staticmethod
    def _find_matching_rule(
        policies: list[Policy],
        action_type: str,
    ) -> tuple[Policy, dict] | None:
        """Return the (policy, rule) pair of the first match."""
        for policy in policies:
            for rule in policy.rules:
                if not isinstance(rule, dict):
                    continue
                rule_action = rule.get("action_type", "")
                if (
                    rule_action == action_type
                    or rule_action == _ACTION_TYPE_ANY
                ):
                    return policy, rule
        return None

    async def _record(
        self,
        request: ActionRequest,
        now_iso: str,
        *,
        decision: str,
        reason_code: str,
        reason_detail: dict | None = None,
        policy_id: str | None = None,
    ) -> Decision:
        """Persist a decisions row and return the DTO."""
        decision_id = new_id()
        detail = dict(reason_detail or {})
        await self._approval_port.record_decision(
            decision_id=decision_id,
            run_id=request.run_id,
            automation_id=request.automation_id,
            action_type=request.action_type,
            action_ref=request.action_ref,
            decision=decision,
            reason_code=reason_code,
            reason_detail=detail,
            policy_id=policy_id,
            created_at=now_iso,
        )
        return Decision(
            decision=decision,
            reason_code=reason_code,
            reason_detail=detail,
            decision_id=decision_id,
            approval_id=None,
        )

    async def _record_with_approval(
        self,
        request: ActionRequest,
        now_iso: str,
        *,
        approval_ttl_seconds: int,
        reason_code: str,
        reason_detail: dict | None,
        policy_id: str | None,
    ) -> Decision:
        """Record a require_approval decision and create the row."""
        decision = await self._record(
            request,
            now_iso,
            decision="require_approval",
            reason_code=reason_code,
            reason_detail=reason_detail,
            policy_id=policy_id,
        )
        expires_at = _add_seconds(
            now_iso, approval_ttl_seconds
        )
        approval = await self._approval_port.create_pending(
            decision_id=decision.decision_id,
            run_id=request.run_id,
            automation_id=request.automation_id,
            action_type=request.action_type,
            action_ref=request.action_ref,
            payload=request.payload,
            requested_at=now_iso,
            expires_at=expires_at,
        )
        return Decision(
            decision="require_approval",
            reason_code=reason_code,
            reason_detail=dict(reason_detail or {}),
            decision_id=decision.decision_id,
            approval_id=approval.approval_id,
        )


__all__ = ["PolicyBroker"]
