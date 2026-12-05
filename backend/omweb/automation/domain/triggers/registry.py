# backend/omweb/automation/domain/triggers/registry.py

"""Registry mapping trigger type strings to their classes.

Single source of truth: adding a new trigger kind means adding an
entry here, and the parser will pick it up automatically. Used by
``parse_trigger`` and by the validation layer that walks an
automation's trigger tuple.

No import cycles: each trigger subclass imports only
``base.py``; this module imports every subclass. The order of
imports here therefore determines nothing besides module-load
order -- each class defines its own ``type`` ``ClassVar``.
"""

from __future__ import annotations

from omweb.automation.domain.triggers.base import (
    TRIGGER_TYPE_CONDITION,
    TRIGGER_TYPE_EVENT,
    TRIGGER_TYPE_MANUAL,
    TRIGGER_TYPE_SCHEDULE,
    BaseTrigger,
)
from omweb.automation.domain.triggers.condition import (
    ConditionTrigger,
)
from omweb.automation.domain.triggers.event import EventTrigger
from omweb.automation.domain.triggers.manual import ManualTrigger
from omweb.automation.domain.triggers.schedule import (
    ScheduleTrigger,
)


#: Registry mapping the discriminator to the concrete class.
TRIGGER_CLASSES: dict[str, type[BaseTrigger]] = {
    TRIGGER_TYPE_MANUAL: ManualTrigger,
    TRIGGER_TYPE_SCHEDULE: ScheduleTrigger,
    TRIGGER_TYPE_EVENT: EventTrigger,
    TRIGGER_TYPE_CONDITION: ConditionTrigger,
}


__all__ = ["TRIGGER_CLASSES"]
