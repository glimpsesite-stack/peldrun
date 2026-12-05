# backend/omweb/automation/domain/triggers/parser.py

"""``parse_trigger`` -- turn a raw dict into a typed trigger.

Accepts any dict with a known ``type`` field and returns the
corresponding ``BaseTrigger`` subclass with typed fields set and
``extra`` populated from any unrecognized keys.

Round-trip invariant::

    parse_trigger(x).to_dict() == x  for every x that parsed

Any change to a trigger that loses a key is a bug -- the ``extra``
dict exists specifically to preserve forward-compatible fields a
future version of the app wrote to the DB.
"""

from __future__ import annotations

from typing import Any

from omweb.automation.domain.triggers.base import BaseTrigger
from omweb.automation.domain.triggers.registry import (
    TRIGGER_CLASSES,
)
from omweb.automation.shared.errors import ValidationError


def parse_trigger(
    raw: dict[str, Any],
) -> BaseTrigger:
    """Parse one trigger dict into a typed entity.

    Raises:
        ValidationError: on missing ``type``, unknown type, or any
            subclass-level invariant violation.
    """
    if not isinstance(raw, dict):
        raise ValidationError(
            f"Trigger must be a dict; got "
            f"{type(raw).__name__}.",
        )
    trigger_type = raw.get("type")
    if not trigger_type:
        raise ValidationError(
            "Trigger is missing its 'type' field.",
            extra={"keys": sorted(raw.keys())},
        )
    if not isinstance(trigger_type, str):
        raise ValidationError(
            "Trigger 'type' must be a string.",
            extra={"type": type(trigger_type).__name__},
        )

    cls = TRIGGER_CLASSES.get(trigger_type)
    if cls is None:
        raise ValidationError(
            f"Unknown trigger type {trigger_type!r}. "
            f"Allowed: {sorted(TRIGGER_CLASSES.keys())}.",
            extra={"type": trigger_type},
        )

    known = cls.known_fields()
    kwargs: dict[str, Any] = {}
    extra: dict[str, Any] = {}

    for key, value in raw.items():
        if key == "type":
            # Handled by the subclass ClassVar; passing it as a
            # kwarg would conflict with the default and raise
            # TypeError. Subclass ``__post_init__`` also validates
            # the type, so the caller cannot spoof it via this
            # path.
            continue
        if key in known:
            kwargs[key] = value
        else:
            extra[key] = value

    if extra:
        kwargs["extra"] = extra

    try:
        return cls(**kwargs)  # type: ignore[call-arg]
    except TypeError as exc:
        # A caller supplied a field the class does not accept
        # because the subclass signature diverged from
        # ``known_fields``. Surface the mismatch explicitly.
        raise ValidationError(
            f"Failed to construct {cls.__name__}: {exc}",
            extra={"trigger_type": trigger_type},
        ) from exc


def parse_triggers(
    raw_triggers: list[dict[str, Any]] | tuple[dict[str, Any], ...],
) -> tuple[BaseTrigger, ...]:
    """Parse a sequence of trigger dicts. Preserves order."""
    if not raw_triggers:
        return ()
    return tuple(parse_trigger(t) for t in raw_triggers)


__all__ = ["parse_trigger", "parse_triggers"]
