# backend/omweb/automation/builtins/integrations/telegram/__init__.py

"""Telegram integration node — sends messages via Bot API.

Exposes a single ``register_telegram_nodes()`` function called from
``main.py``'s lifespan after ``register_http_nodes()``.

Design decisions
----------------
* **Delegates all side effects.** The executor does NOT call the
  Telegram API directly. It builds an ``ActionRequest``, asks the
  ``PolicyBroker`` for permission, and enqueues a delivery item via
  ``DeliveryPort``. The existing ``outbox_worker`` +
  ``TelegramChannel`` + connector subprocess do the actual send.
  This is the same pipeline V1 Action steps use — no new
  infrastructure.
* **Fails clearly without services.** If ``context.services`` is
  missing (unit tests, ad-hoc graph execution), the executor raises
  ``ExecutionError`` with a specific message. This is by design —
  silent fallback would produce fake "sent" results.
* **Approval flow deferred.** When the policy requires approval, the
  executor returns ``("error",)`` with a clear diagnostic. Wiring
  the approval-resume flow into the graph runtime is a later phase.
"""

from __future__ import annotations

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.register import register_node
from omweb.automation.builtins.integrations.telegram.definition import (
    TELEGRAM_SEND_DEFINITION,
)
from omweb.automation.builtins.integrations.telegram.executor import (
    TelegramSendExecutor,
)


def register_telegram_nodes(catalog: NodeCatalog) -> None:
    """Register all Telegram integration nodes on ``catalog``."""
    register_node(
        catalog,
        definition=TELEGRAM_SEND_DEFINITION,
        executor=TelegramSendExecutor(),
    )


__all__ = ["register_telegram_nodes"]
