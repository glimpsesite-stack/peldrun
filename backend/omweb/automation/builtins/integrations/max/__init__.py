# backend/omweb/automation/builtins/integrations/max/__init__.py

"""MAX (max.ru) integration node — sends messages via MAX Bot API.

Mirrors ``telegram/__init__.py``. Exposes a single
``register_max_nodes()`` function called from ``main.py``'s
lifespan after ``register_telegram_nodes()``.

Design decisions (identical to Telegram, see that module for
rationale):
  * The executor delegates all side effects to
    ``PolicyBroker`` + ``DeliveryPort``. Actual delivery happens
    in the existing ``outbox_worker`` via ``MaxChannel`` and the
    connector subprocess.
  * Missing services fail loudly.
  * ``RunPausedForApproval`` propagates to the V2 runtime — the
    run pauses for human approval and resumes when decided.
"""

from __future__ import annotations

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.register import register_node
from omweb.automation.builtins.integrations.max.definition import (
    MAX_SEND_DEFINITION,
)
from omweb.automation.builtins.integrations.max.executor import (
    MaxSendExecutor,
)


def register_max_nodes(catalog: NodeCatalog) -> None:
    """Register all MAX integration nodes on ``catalog``."""
    register_node(
        catalog,
        definition=MAX_SEND_DEFINITION,
        executor=MaxSendExecutor(),
    )


__all__ = ["register_max_nodes"]
