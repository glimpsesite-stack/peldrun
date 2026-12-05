# backend/omweb/automation/shared/correlation.py

"""Correlation identifier derivation (plan v2.0 section 69).

A correlation id ties every artifact produced by ONE external cause
together: the inbox event, the run(s) it fanned out to, each step
run, each outbound delivery, and any case message written while the
run executed. Operators use it to answer "what happened because of
this Telegram message?" without joining four tables by hand.

Design notes:

1. **Derived, never stored.**

   No new column is introduced. The correlation id is a pure
   function of identity fields the schema already has:

     * event-triggered run -> ``run.trigger_event_id``
     * scheduled run       -> ``run.idempotency_key`` (a digest of
                              ``automation_id + scheduled_for``, so
                              it is stable across retries of the
                              same firing)
     * manual run          -> ``run.id``

   Deriving instead of storing keeps the migration history small
   and guarantees the id can never drift from its source.

2. **Stable within a replay, distinct across replays.**

   Requeue-mode replay reuses the original event id, therefore
   reuses the correlation id -- which is correct: it is the same
   external cause. Rerun-mode replay creates a new run with a
   distinct idempotency key, so it gets a distinct correlation
   id; the link back to the original event is preserved through
   ``trigger_event_id``.

3. **Format.**

   ``kind:value`` with a short kind prefix (``evt``, ``run``).
   Prefixing makes log grep unambiguous and lets a reader tell at
   a glance which table the value belongs to. The value itself is
   a UUID or sha256 digest -- no PII, no secrets.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from omweb.automation.shared.errors import ValidationError


#: Prefix used when the correlation anchor is an ``inbox_events`` row.
_EVENT_PREFIX = "evt"

#: Prefix used when the correlation anchor is a ``runs`` row.
_RUN_PREFIX = "run"


def event_correlation_id(event_id: str) -> str:
    """Return the correlation id anchored on an inbox event.

    Raises:
        ValidationError: on an empty ``event_id``.
    """
    if not event_id or not event_id.strip():
        raise ValidationError("event_id must be non-empty.")
    return f"{_EVENT_PREFIX}:{event_id.strip()}"


def run_correlation_id(
    *,
    run_id: str,
    trigger_event_id: str | None = None,
) -> str:
    """Return the correlation id for a run.

    When the run was started by an event, the event id wins: every
    run fanned out from the same event must share one correlation
    id, otherwise an operator cannot see the fan-out as a unit.
    Scheduled and manual runs fall back to their own run id.

    Raises:
        ValidationError: on an empty ``run_id``.
    """
    if not run_id or not run_id.strip():
        raise ValidationError("run_id must be non-empty.")
    if trigger_event_id and trigger_event_id.strip():
        return event_correlation_id(trigger_event_id)
    return f"{_RUN_PREFIX}:{run_id.strip()}"


__all__ = [
    "event_correlation_id",
    "run_correlation_id",
]
