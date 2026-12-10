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
    CREATE_CASE = "case.create"
    """Autorizes the ``case.create`` workflow node.

    Case creation inserts a visible support record, so it is
    subject to per-automation authorization (Phase 4 follow-up:
    the ``case.create`` executor will consult PolicyBroker once
    the pattern is wired; today the workflow author's explicit
    node wiring is the authorization).
    """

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


# ---------------------------------------------------------------------------
# Agent tool -> ActionKind mapping
# ---------------------------------------------------------------------------


#: Map a runtime tool id to the ``ActionKind`` that authorizes
#: calling it. Only tools that perform side effects outside the
#: automation workspace (or read from untrusted sources) need an
#: entry here. SAFE tools (per ``trust.classify_tool``) are
#: always allowed without a permission check and do not need a
#: mapping.
#:
#: When a RESTRICTED tool has no entry, the caller MUST fail
#: closed -- see ``check_agent_tool`` below.
_TOOL_TO_ACTION_KIND: dict[str, "ActionKind"] = {
    "telegram_send": ActionKind.SEND_TELEGRAM,
    "email_send": ActionKind.SEND_EMAIL,
    "http_request": ActionKind.SEND_WEBHOOK,
    "tasks_create": ActionKind.CREATE_TASK,
    "case_create": ActionKind.CREATE_CASE,
    "case_create": ActionKind.CREATE_CASE,
}


def tool_id_to_action_kind(tool_id: str) -> "ActionKind | None":
    """Return the ``ActionKind`` that authorizes ``tool_id``.

    Returns ``None`` when the tool is either SAFE (no permission
    needed) or has no mapping (caller must fail closed). To
    distinguish the two, use ``trust.classify_tool`` first.
    """
    if not isinstance(tool_id, str):
        return None
    return _TOOL_TO_ACTION_KIND.get(tool_id.strip())


def tool_requires_action_kind(tool_id: str) -> bool:
    """True iff ``tool_id`` has a mapping in this module.

    Used by the ``agent.run`` executor when auto-granting
    ActionKinds from ``allowed_tools``: only mapped tools imply
    a grant. SAFE tools (no mapping) never do.
    """
    return tool_id_to_action_kind(tool_id) is not None


def check_agent_tool(
    permissions: "PermissionSet | None",
    tool_id: str,
) -> tuple[bool, str]:
    """Authorize one agent tool call against ``permissions``.

    Resolution order:

      1. ``FORBIDDEN`` tools are always denied.
      2. ``SAFE`` tools are always allowed (no permission needed).
      3. Tools with no ``ActionKind`` mapping are denied with a
         clear reason (fail-closed) -- the operator must either
         add a mapping in this module or (for genuinely
         unrestricted tools) add them to ``SAFE_TOOL_IDS`` in
         ``trust.py``.
      4. When ``permissions`` is ``None``, RESTRICTED tools are
         denied with a "permissions not loaded" reason. This is
         the fail-closed default: no way to prove the automation
         is authorized.
      5. Otherwise the mapped ``ActionKind`` must be present in
         ``permissions.allowed``.

    Returns:
        ``(allowed, reason)``. ``reason`` is empty when allowed;
        otherwise a human-readable string suitable for a WARNING
        log line.
    """
    # Local import to avoid a hard cycle: trust imports errors
    # from shared, and permissions does not currently import
    # trust. Keeping this lazy is cheap and safe.
    from omweb.automation.shared.security.trust import (
        ToolClass,
        classify_tool,
    )

    if not isinstance(tool_id, str) or not tool_id.strip():
        return (False, "tool id is empty or not a string")

    cls = classify_tool(tool_id)
    if cls is ToolClass.FORBIDDEN:
        return (
            False,
            f"tool {tool_id!r} is classified FORBIDDEN",
        )
    if cls is ToolClass.SAFE:
        return (True, "")

    kind = tool_id_to_action_kind(tool_id)
    if kind is None:
        # RESTRICTED tool with no mapping. Fail closed -- do NOT
        # assume the config already authorized it. The operator
        # must add a mapping here (deliberate, reviewable) or
        # promote the tool to SAFE in trust.py.
        return (
            False,
            f"tool {tool_id!r} is RESTRICTED but has no "
            f"ActionKind mapping in permissions.py; "
            f"fail-closed",
        )

    if permissions is None:
        return (
            False,
            f"tool {tool_id!r} requires "
            f"ActionKind {kind.value!r} but permissions "
            f"are not loaded for this run",
        )

    if kind in permissions.allowed:
        return (True, "")

    return (
        False,
        f"tool {tool_id!r} requires "
        f"ActionKind {kind.value!r}, which is not granted "
        f"by this automation's policy (granted: "
        f"{sorted(k.value for k in permissions.allowed)!r})",
    )


__all__ = [
    "ALL_ACTION_KINDS",
    "ActionKind",
    "EMPTY_PERMISSIONS",
    "PermissionSet",
    "allows",
    "check_agent_tool",
    "parse_permissions",
    "require",
    "tool_id_to_action_kind",
    "tool_requires_action_kind",
]
