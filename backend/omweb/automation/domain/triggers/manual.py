# backend/omweb/automation/domain/triggers/manual.py

"""Manual trigger -- fires only when a human clicks "Run".

A manual trigger carries no configuration: the operator supplies
any run-specific input at fire time via ``POST /runs``. It exists
as a distinct type so validation can report "this automation
cannot be triggered on its own -- no triggers" instead of "it has
a manual trigger that never fires", which are different
diagnostics.
"""

from __future__ import annotations

from dataclasses import dataclass

from omweb.automation.domain.triggers.base import (
    TRIGGER_TYPE_MANUAL,
    BaseTrigger,
)


@dataclass(frozen=True, slots=True)
class ManualTrigger(BaseTrigger):
    """A trigger that fires on explicit operator action."""

    type: str = TRIGGER_TYPE_MANUAL

    def __post_init__(self) -> None:
        # Manual triggers accept no configuration. Any ``extra``
        # is preserved for forward compatibility (a future
        # ``description`` field, for example), not validated.
        # NOTE: ``super().__post_init__()`` does not work here --
        # ``@dataclass(slots=True)`` replaces the class object, and
        # the ``__class__`` cell captured by ``super()`` points at
        # the pre-replacement class. Calling the base method
        # directly bypasses the failed MRO lookup.
        BaseTrigger.__post_init__(self)


__all__ = ["ManualTrigger"]
