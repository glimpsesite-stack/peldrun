# backend/omweb/automation/application/actions/__init__.py

"""Action execution package.

Phase 9 ships the Policy Broker -- the deterministic gatekeeper
between the Workflow Engine and any external or internal action.
Phase 10 will add the ActionRegistry (which actions exist) and
the ActionExecutor (which actually dispatches an approved action
to a Connector). Until then, the package contains only
``PolicyBroker``.
"""

from __future__ import annotations

from omweb.automation.application.actions.broker import (
    PolicyBroker,
)

__all__ = ["PolicyBroker"]
