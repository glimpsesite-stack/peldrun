# backend/omweb/automation/adapters/persistence/models/__init__.py

"""ORM model registry.

Each submodule declares the tables for one bounded context:

  * ``automation`` -- automations + automation_versions
  * ``workflow``   -- workflow_definitions + workflow_versions + workflow_steps
  * ``execution``  -- runs + run_steps + run_context_refs
  * ``event``      -- inbox_events + event_attempts
  * ``trigger``    -- triggers + schedules + event_subscriptions
  * ``connector``  -- connector_packages + connections + connection_secrets
                       + connection_state
  * ``policy``     -- policies + policy_rules + decisions + approvals
  * ``delivery``   -- outbox + delivery_attempts
  * ``support``    -- contacts + contact_identities + cases + case_messages
  * ``knowledge``  -- knowledge_sources + knowledge_docs + knowledge_chunks
                       (FTS5 mirror)
  * ``accounting`` -- usage_ledger + budget_reservations
  * ``operations`` -- audit_log + service_state + worker_leases

Submodules are imported here so ``Base.metadata`` is fully populated
when Alembic's env.py imports this package. SQLAlchemy resolves
foreign keys lazily (at ``metadata.create_all`` or migration time),
so the import order across modules is not significant -- only that
every module is imported before Alembic reads the metadata.

Incremental build note (Phase 2E):

The import block grows one line per model module as Phase 2E progresses.
Each addition is marked with a short comment citing the batch number
so a reviewer can see which modules have been wired up and which have
not. Do NOT add a module to this list until its file exists in the
package -- that would break the import chain and prevent every other
module from loading.
"""

from omweb.automation.shared.db.base import Base

# Phase 2E -- batch 1 (automation context).
from omweb.automation.adapters.persistence.models import automation  # noqa: F401

# Phase 2E -- batch 2 (workflow context).
from omweb.automation.adapters.persistence.models import workflow  # noqa: F401

# Phase 2E -- batch 3 (execution context).
from omweb.automation.adapters.persistence.models import execution  # noqa: F401

# Phase 3 -- batch 1 (durable queue).
from omweb.automation.adapters.persistence.models import queue  # noqa: F401

# Phase 5 -- batch 1 (schedules).
from omweb.automation.adapters.persistence.models import schedule  # noqa: F401

# Phase 7 -- batch 2 (knowledge index).
from omweb.automation.adapters.persistence.models import knowledge  # noqa: F401

# Phase 8 -- batch 1 (accounting).
from omweb.automation.adapters.persistence.models import accounting  # noqa: F401

# Phase 9 -- batch 1 (policy broker).
from omweb.automation.adapters.persistence.models import policy  # noqa: F401

# Phase 10 -- batch 1 (connectors).
from omweb.automation.adapters.persistence.models import connector  # noqa: F401

# Phase 10 -- batch 2 (delivery / outbox).
from omweb.automation.adapters.persistence.models import delivery  # noqa: F401

# Phase 11 -- batch 3 (support application).
from omweb.automation.adapters.persistence.models import support  # noqa: F401

# Phase 11 -- batch 5 (event intake).
from omweb.automation.adapters.persistence.models import event  # noqa: F401

__all__ = [
    "Base",
    "accounting",
    "automation",
    "connector",
    "delivery",
    "execution",
    "knowledge",
    "policy",
    "queue",
    "event",
    "schedule",
    "support",
    "workflow",
]
