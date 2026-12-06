# backend/omweb/automation/builtins/integrations/email/__init__.py

"""Email integration node — sends messages via SMTP.

Exposes a single ``register_email_nodes()`` function called from
``main.py``'s lifespan. Delegates to the existing outbox pipeline
(SMTP credentials are resolved by the outbox worker, not here).
"""

from __future__ import annotations

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.register import register_node
from omweb.automation.builtins.integrations.email.definition import (
    EMAIL_SEND_DEFINITION,
)
from omweb.automation.builtins.integrations.email.executor import (
    EmailSendExecutor,
)


def register_email_nodes(catalog: NodeCatalog) -> None:
    """Register all email integration nodes on ``catalog``."""
    register_node(
        catalog,
        definition=EMAIL_SEND_DEFINITION,
        executor=EmailSendExecutor(),
    )


__all__ = ["register_email_nodes"]
