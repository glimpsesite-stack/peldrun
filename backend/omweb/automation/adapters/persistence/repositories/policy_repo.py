# backend/omweb/automation/adapters/persistence/repositories/policy_repo.py

"""SQLAlchemy implementation of ``PolicyRepositoryProtocol``.

Design notes
------------

1. **Ordering is the contract.**

   ``find_for_scope`` returns policies sorted by specificity
   (automation -> project -> global), then by ``created_at DESC``
   within each group. The broker relies on this ordering --
   first-match-wins means the more specific policy always wins,
   and among equals, the more recently created policy wins.

   Implemented with a CASE expression in the ORDER BY clause so
   SQLite does the sort in one pass. No post-query sorting in
   Python.

2. **``enabled`` is an Integer, not Boolean.**

   SQLite has no native BOOLEAN type; the migration stored it as
   ``Integer`` with ``server_default="1"``. The repository
   accepts ``True``/``False`` on write (converts to 1/0) and
   presents the DTO field as a bool regardless of storage.

3. **Rules are stored as JSON but validated on write.**

   ``add`` enforces that rules is a list of dicts, each with
   ``action_type`` and ``decision`` keys. Malformed input raises
   ``ValidationError`` before any DB write. The broker assumes
   this invariant when it reads back -- a manually-edited
   ``rules_json`` that violates the shape would be a silent
   failure mode we do not support.
"""

from __future__ import annotations

import json
import logging

from sqlalchemy import case, or_, select

from omweb.automation.adapters.persistence.models.policy import (
    PolicyModel,
)
from omweb.automation.ports.policy import Policy
from omweb.automation.shared.errors import ValidationError
from omweb.automation.shared.ids import new_id


logger = logging.getLogger(
    "omweb.automation.adapters.persistence.repositories.policy"
)


_VALID_SCOPES = frozenset({"automation", "project", "global"})
_VALID_DECISIONS = frozenset(
    {"allow", "deny", "require_approval"}
)


class SqlPolicyRepository:
    """SQLAlchemy-backed ``PolicyRepositoryProtocol``."""

    def __init__(self, session) -> None:
        self._session = session

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    async def find_for_scope(
        self,
        *,
        automation_id: str,
        project_id: str | None,
    ) -> list[Policy]:
        """Return enabled policies matching the scope, ordered by
        specificity then recency."""
        if not automation_id or not automation_id.strip():
            raise ValidationError(
                "find_for_scope requires a non-empty automation_id.",
                extra={"automation_id": automation_id},
            )

        conditions = [
            (
                (PolicyModel.scope_type == "automation")
                & (PolicyModel.scope_id == automation_id)
            )
        ]
        if project_id:
            conditions.append(
                (PolicyModel.scope_type == "project")
                & (PolicyModel.scope_id == project_id)
            )
        conditions.append(
            (PolicyModel.scope_type == "global")
            & (PolicyModel.scope_id.is_(None))
        )

        precedence = case(
            (PolicyModel.scope_type == "automation", 0),
            (PolicyModel.scope_type == "project", 1),
            else_=2,
        )

        stmt = (
            select(PolicyModel)
            .where(PolicyModel.enabled == 1)
            .where(or_(*conditions))
            .order_by(
                precedence.asc(),
                PolicyModel.created_at.desc(),
            )
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._to_dto(r) for r in rows]

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    async def add(
        self,
        *,
        scope_type: str,
        scope_id: str | None,
        name: str,
        rules: list[dict] | tuple[dict, ...],
        now_iso: str,
    ) -> Policy:
        """Insert a new enabled policy."""
        # -- Validation --------------------------------------------
        if scope_type not in _VALID_SCOPES:
            raise ValidationError(
                f"Invalid scope_type {scope_type!r}; expected "
                f"one of {sorted(_VALID_SCOPES)}.",
                extra={"scope_type": scope_type},
            )
        if scope_type == "global":
            if scope_id is not None:
                raise ValidationError(
                    "Global policies must not carry a scope_id.",
                    extra={"scope_id": scope_id},
                )
        else:
            if not scope_id or not scope_id.strip():
                raise ValidationError(
                    f"scope_id is required for scope_type="
                    f"{scope_type!r}.",
                    extra={"scope_type": scope_type},
                )
            scope_id = scope_id.strip()
        if not isinstance(name, str) or not name.strip():
            raise ValidationError(
                "Policy name must be non-empty.",
                extra={"name": name},
            )
        if not isinstance(rules, (list, tuple)):
            raise ValidationError(
                "Policy rules must be a list of rule dicts.",
                extra={"rules_type": type(rules).__name__},
            )
        normalized_rules: list[dict] = []
        for i, rule in enumerate(rules):
            if not isinstance(rule, dict):
                raise ValidationError(
                    f"Rule #{i} must be a dict, got "
                    f"{type(rule).__name__}.",
                    extra={"rule_index": i},
                )
            action_type = rule.get("action_type")
            if not isinstance(action_type, str) or not action_type.strip():
                raise ValidationError(
                    f"Rule #{i} must have a non-empty "
                    f"'action_type' string.",
                    extra={"rule_index": i},
                )
            decision = rule.get("decision")
            if decision not in _VALID_DECISIONS:
                raise ValidationError(
                    f"Rule #{i} 'decision' must be one of "
                    f"{sorted(_VALID_DECISIONS)}, got "
                    f"{decision!r}.",
                    extra={"rule_index": i, "decision": decision},
                )
            reason = rule.get("reason", "")
            if reason is None:
                reason = ""
            if not isinstance(reason, str):
                reason = str(reason)
            normalized_rules.append(
                {
                    "action_type": action_type.strip(),
                    "decision": decision,
                    "reason": reason,
                }
            )

        # -- Insert ------------------------------------------------
        policy_id = new_id()
        row = PolicyModel(
            id=policy_id,
            scope_type=scope_type,
            scope_id=scope_id,
            name=name.strip(),
            enabled=1,
            rules_json=json.dumps(
                normalized_rules,
                ensure_ascii=False,
                sort_keys=True,
            ),
            created_at=now_iso,
            updated_at=now_iso,
            revision=1,
        )
        self._session.add(row)
        await self._session.flush()
        return self._to_dto(row)

    # ------------------------------------------------------------------
    # Mapping
    # ------------------------------------------------------------------

    @staticmethod
    def _to_dto(row: PolicyModel) -> Policy:
        try:
            raw = json.loads(row.rules_json)
        except Exception as exc:
            logger.warning(
                "policy.rules_parse_failed",
                extra={"policy_id": row.id, "error": str(exc)},
            )
            raw = []
        rules: tuple[dict, ...]
        if isinstance(raw, list):
            rules = tuple(r for r in raw if isinstance(r, dict))
        else:
            rules = ()
        return Policy(
            policy_id=row.id,
            scope_type=row.scope_type,
            scope_id=row.scope_id,
            name=row.name,
            enabled=bool(row.enabled),
            rules=rules,
        )


__all__ = ["SqlPolicyRepository"]
