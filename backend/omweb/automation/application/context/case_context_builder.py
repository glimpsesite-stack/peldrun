# backend/omweb/automation/application/context/case_context_builder.py

"""Build a ``CaseContext`` from a run's ``data_context``.

Called by ``agent/executor.py`` before constructing an
``AgentRunRequest``. Extracts the fields the ``case_create``
agent tool needs:

  * ``contact_id`` and ``case_id`` are written by
    ``dispatch_inbound_event`` into the run's ``input_payload``
    under the top-level keys ``contact_id`` / ``case_id``.

  * ``connection_id`` is also written by
    ``dispatch_inbound_event`` into ``input_payload`` -- it
    lives on the inbox event, and the intake exposes it under
    ``trigger.connection_id`` so tools can build a valid case
    FK.

  * ``external_thread_key`` is the Telegram chat_id / email
    References root. It lives inside the raw inbound payload,
    which the trigger saw as ``trigger.thread_key`` or inside
    ``trigger.raw_payload``.

Rather than duplicate that extraction logic in the executor,
this module isolates it behind one function whose return value
is ``CaseContext | None``:

  * A full ``CaseContext`` when all required fields are present.
  * ``None`` when any required field is missing -- the
    ``case_create`` tool is simply not attached to the agent,
    matching the "no tool, no capability" rule.

Design notes
------------
1. **Fail-soft, never raise.** A missing field is not an error;
   it just means the agent cannot create cases in this run. The
   debug log line explains the reason so an operator who
   expected the capability sees the cause without crashing the
   workflow.
2. **Never build a partial ``CaseContext``.** The tool needs
   every field to work correctly; a context missing one field
   would silently do the wrong thing. Require ALL and return
   ``None`` when any is absent.
3. **No domain imports here.** ``CaseContext`` is a ports-level
   dataclass; this module imports only ports and stdlib.
"""

from __future__ import annotations

import logging
from typing import Any

from omweb.automation.ports.agent_run import CaseContext


logger = logging.getLogger(
    "omweb.automation.application.context.case_context_builder"
)


def build_case_context(
    *,
    data_context: dict[str, Any] | None,
    services: Any | None,
) -> CaseContext | None:
    """Build a ``CaseContext`` for the current run, or ``None``.

    Args:
        data_context: The executor's substitution dictionary
            (``{"trigger": <run input payload>, ...}``).
        services: The current ``ExecutionServices`` instance.

    Returns:
        A fully-populated ``CaseContext`` when every required
        field is available, otherwise ``None``.
    """
    if not isinstance(data_context, dict):
        return None
    if services is None:
        return None

    # --- session_factory (from services) ----------------------------
    session_factory = getattr(services, "session_factory", None)
    if session_factory is None:
        logger.debug(
            "case_context_builder.no_session_factory: "
            "case_create tool will not be attached"
        )
        return None

    # --- project_id (from services) ---------------------------------
    project_id = getattr(services, "project_id", None)
    if not isinstance(project_id, str) or not project_id.strip():
        # Global automations cannot create cases -- support model
        # requires a project scope. Skip silently; this is a
        # legitimate configuration.
        return None

    # --- trigger payload --------------------------------------------
    trigger = data_context.get("trigger")
    if not isinstance(trigger, dict):
        return None

    # --- contact_id (from trigger) ----------------------------------
    contact_id = _string_or_none(trigger.get("contact_id"))
    if contact_id is None:
        logger.debug(
            "case_context_builder.no_contact_id: "
            "case_create tool will not be attached"
        )
        return None

    # ``case_id`` is written by ``dispatch_inbound_event`` onto
    # the run's input_payload. When present, ``case_create``
    # reuses it directly instead of re-querying -- this closes
    # the race where the case row is not yet committed when the
    # run_worker picks up the run, which previously caused the
    # tool to create a duplicate case.
    case_id = _string_or_none(trigger.get("case_id"))

    # --- connection_id (from trigger) -------------------------------
    #
    # ``dispatch_inbound_event`` embeds the event's connection id
    # on the trigger payload under ``connection_id``. Reading it
    # here keeps the builder independent of ExecutionServices,
    # which does not currently carry the per-event connection id.
    connection_id = _string_or_none(trigger.get("connection_id"))
    if connection_id is None:
        logger.debug(
            "case_context_builder.no_connection_id: "
            "case_create tool will not be attached"
        )
        return None

    # --- external_thread_key (from trigger) -------------------------
    external_thread_key = _string_or_none(
        trigger.get("thread_key")
    )
    if external_thread_key is None:
        # Some channels do not provide a thread key. Fall back
        # to the raw payload's common keys, then to the message
        # id, before giving up. Each fallback keeps the tool
        # usable on more channels.
        raw = trigger.get("raw_payload") or {}
        if isinstance(raw, dict):
            for key in ("chat_id", "thread_id", "conversation_id"):
                candidate = _string_or_none(raw.get(key))
                if candidate is not None:
                    external_thread_key = candidate
                    break
    if external_thread_key is None:
        # Final fallback: the inbound message id -- unique per
        # message, so an agent-created case is at least always
        # matched to the exact message that triggered it.
        external_thread_key = _string_or_none(
            trigger.get("external_message_id")
        )
    if external_thread_key is None:
        logger.debug(
            "case_context_builder.no_thread_key: "
            "case_create tool will not be attached"
        )
        return None

    return CaseContext(
        session_factory=session_factory,
        project_id=project_id.strip(),
        contact_id=contact_id,
        connection_id=connection_id,
        external_thread_key=external_thread_key,
        case_id=case_id,
    )


def _string_or_none(value: Any) -> str | None:
    """Return a stripped, non-empty string or ``None``."""
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped if stripped else None


__all__ = ["build_case_context"]
