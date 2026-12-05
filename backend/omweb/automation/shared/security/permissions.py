# backend/omweb/automation/shared/security/permissions.py

"""Action permissions for automations.

Every Action the platform can execute has a ``kind``. An automation
may only execute the kinds its policy set allows. This module is
the single source of truth for:

  * The catalogue of action kinds (``ActionKind``).
  * The shape of an automation's permission set
    (``PermissionSet``).
  * The parse-from-policy-DB step (``parse_permissions``).
  * The allow/deny check (``allows``).

The Policy Broker (``application/actions/broker.py``) consults
these to decide "can this automation run this action?" -- and
never trusts the model to answer that question. The model
proposes an action; this module (or the DB policy it reads)
authorizes it.

Design notes
------------

1. **String enum, not bool flags.**
   A bool per action kind would force every new kind to touch
   this module, the parser, the DB, and the UI. A single
   ``ActionKind`` enum with a per-automation ``frozenset`` is
   extensible by adding one entry: existing automations default
   to *deny* the new kind (fail-closed), which is the correct
   safety default.

2. **Fail-closed parsing.**
   ``parse_permissions`` never grants a permission because a
   field is missing or malformed -- it grants only what it can
   positively recognize. An unknown action kind in the policy
   JSON is logged at WARNING and ignored, not propagated as an
   allow.

3. **Wildcards are deliberate.**
   A single ``"*"`` entry in the ``allowed`` list expands to
   every currently-known ``ActionKind``. This is the operator's
   explicit opt-in to "allow everything this build supports",
   and is the only way to authorize a new action kind without
   a config edit. There is no implicit wildcard; the string
   must be present.

4. **No domain imports.**
   This module is pure: no ORM, no async, no I/O. It takes a
   raw ``dict`` from ``automation.policies`` and returns a
   ``PermissionSet``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from omweb.automation.shared.errors import ValidationError


# ---------------------------------------------------------------------------
# Action kinds
# ---------------------------------------------------------------------------


class ActionKind(StrEnum):
    """Catalogue of actions the platform can execute.

    Adding a member here is the only step needed to make a new
    action kind *eligible*; it is not authorized anywhere by
    default. An operator must add it to an automation's policy
    (or use ``"*"``) to enable it.
    """

    # Outbound messaging
    SEND_TELEGRAM = "send.telegram"
    SEND_EMAIL = "send.email"
    SEND_WEBHOOK = "send.webhook"

    # Task operations
    CREATE_TASK = "task.create"
    UPDATE_TASK_STATUS = "task.update_status"
    UPDATE_TASK = "task.update"
    COMMENT_ON_TASK = "task.comment"
    LINK_CASE_TO_TASK = "task.link_case"

    # Case operations
    REPLY_TO_CASE = "case.reply"
    ESCALATE_CASE = "case.escalate"
    CHANGE_CASE_STATUS = "case.change_status"

    # Model / internal
    CALL_MODEL = "model.call"

    # Approval (may itself require approval in some workflows,
    # e.g. a nested automation that only auto-approves low-risk
    # actions)
    REQUEST_APPROVAL = "approval.request"


#: Every action kind currently known to this build.
ALL_ACTION_KINDS: frozenset[ActionKind] = frozenset(ActionKind)


# ---------------------------------------------------------------------------
# Permission set
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PermissionSet:
    """The set of action kinds one automation is authorized to run.

    ``allowed`` is a frozenset so it is hashable, immutable, and
    can be compared by value. ``unknown`` holds the raw strings
    the parser could not map to an ``ActionKind`` -- useful for
    the operator's audit view, and for the warning log.
    """

    allowed: frozenset[ActionKind] = field(default_factory=frozenset)
    unknown: frozenset[str] = field(default_factory=frozenset)

    def is_empty(self) -> bool:
        return not self.allowed


#: A closed set (deny everything). Used as the default when an
#: automation has no policy block at all.
EMPTY_PERMISSIONS = PermissionSet()


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def parse_permissions(
    policy: dict[str, Any] | None,
) -> PermissionSet:
    """Extract a ``PermissionSet`` from a raw policy dict.

    Accepted shapes (all equivalent)::

        {"allowed_actions": ["task.create", "send.telegram"]}
        {"allowed_actions": "*"}
        {"actions": ["task.create"]}
        {}

    Anything unparseable yields ``EMPTY_PERMISSIONS`` -- the
    caller (Policy Broker) then denies every action. Failing
    closed is deliberate; a typo in the policy should lock the
    automation down, not open it up.

    Args:
        policy: The ``automation.policies`` dict (may be empty
            or ``None``).

    Returns:
        A ``PermissionSet`` -- never ``None``.
    """
    if not policy:
        return EMPTY_PERMISSIONS

    if not isinstance(policy, dict):
        return EMPTY_PERMISSIONS

    # Both keys are supported so the UI can use whichever reads
    # better in context. ``allowed_actions`` wins when both are
    # present -- ambiguity is a bug the operator should see, not
    # a silent merge that hides one of the values.
    raw = policy.get("allowed_actions")
    if raw is None:
        raw = policy.get("actions")

    if raw is None:
        return EMPTY_PERMISSIONS

    # Wildcard: allow everything currently known.
    if raw == "*":
        return PermissionSet(allowed=ALL_ACTION_KINDS)

    # A single string (not in a list) is accepted for
    # convenience -- the UI sometimes sends just one value when
    # a single checkbox is ticked.
    if isinstance(raw, str):
        raw = [raw]

    if not isinstance(raw, list):
        return EMPTY_PERMISSIONS

    allowed: set[ActionKind] = set()
    unknown: set[str] = set()

    for item in raw:
        if not isinstance(item, str):
            # Coerce non-strings to a string for the unknown
            # log so the operator can see what they sent.
            unknown.add(repr(item))
            continue
        candidate = item.strip()
        if not candidate:
            continue
        try:
            allowed.add(ActionKind(candidate))
        except ValueError:
            unknown.add(candidate)

    return PermissionSet(
        allowed=frozenset(allowed),
        unknown=frozenset(unknown),
    )


# ---------------------------------------------------------------------------
# Check
# ---------------------------------------------------------------------------


def allows(
    permissions: PermissionSet, kind: ActionKind
) -> bool:
    """True when ``kind`` is in the permission set.

    Trivial -- but the function exists so a caller that reads
    "allows(perms, ActionKind.SEND_TELEGRAM)" has an explicit
    name, and so a future audit hook can be added here without
    touching every call site.
    """
    return kind in permissions.allowed


def require(
    permissions: PermissionSet, kind: ActionKind
) -> None:
    """Raise ``ValidationError`` when ``kind`` is not permitted.

    Convenience for use cases that would otherwise write the
    same 5-line raise block. Callers that want to *report*
    denials rather than raise should use ``allows`` directly.
    """
    if not allows(permissions, kind):
        raise ValidationError(
            f"Action {kind.value!r} is not permitted for this "
            f"automation.",
            extra={
                "action_kind": kind.value,
                "allowed_count": len(permissions.allowed),
            },
        )


__all__ = [
    "ALL_ACTION_KINDS",
    "ActionKind",
    "EMPTY_PERMISSIONS",
    "PermissionSet",
    "allows",
    "parse_permissions",
    "require",
]
