# backend/omweb/automation/ports/__init__.py

"""Port protocols for the automation platform.

Every port is a `typing.Protocol` that the application layer depends
on. Adapters implement these protocols; use cases never import from
`adapters/` directly. This enforces the hexagonal boundary and makes
the whole application layer testable with in-memory fakes.

Ports are grouped by bounded context:

  * ``automation_repository`` -- persistence for Automation aggregates
  * ``run_repository``        -- persistence for Run aggregates
  * ``queue``                 -- durable work queue (Phase 3)
  * ``scheduler``             -- cron / interval scheduling (Phase 5)
  * ``model_gateway``         -- LLM invocations (Phase 8)
  * ``project_context``       -- reads from PELDRUN project data
  * ...

Only the ports that have at least one real adapter are exported here.
Adding a port to ``__all__`` before its adapter exists is a footgun:
application code would type-check against a protocol that nothing
implements.
"""

from omweb.automation.ports.approval import (
    Approval,
    ApprovalPort,
)
from omweb.automation.ports.automation_repository import (
    AutomationRepository,
)
from omweb.automation.ports.policy import (
    ActionRequest,
    Decision,
    PolicyBrokerPort,
)
from omweb.automation.ports.memory_source import (
    MemoryEntryRef,
    MemorySourcePort,
)
from omweb.automation.ports.model_gateway import (
    ModelGateway,
    ModelSelection,
    StructuredGenerationRequest,
    StructuredGenerationResult,
)
from omweb.automation.ports.notebook_source import (
    NotebookEntry,
    NotebookSourcePort,
)
from omweb.automation.ports.project_context import (
    InstructionsResult,
    KnowledgeFile,
    ProjectContextPort,
    ProjectTask,
)
from omweb.automation.ports.queue import (
    DurableQueue,
    LeasedItem,
    QueueSnapshot,
)
from omweb.automation.ports.run_repository import RunRepository
from omweb.automation.ports.scheduler import (
    ScheduledRunRequest,
    Scheduler,
)
from omweb.automation.ports.step_run_repository import (
    StepRunRepository,
)

__all__ = [
    "ActionRequest",
    "Approval",
    "ApprovalPort",
    "AutomationRepository",
    "Decision",
    "DurableQueue",
    "InstructionsResult",
    "KnowledgeFile",
    "LeasedItem",
    "MemoryEntryRef",
    "MemorySourcePort",
    "ModelGateway",
    "ModelSelection",
    "NotebookEntry",
    "NotebookSourcePort",
    "PolicyBrokerPort",
    "ProjectContextPort",
    "ProjectTask",
    "QueueSnapshot",
    "RunRepository",
    "ScheduledRunRequest",
    "Scheduler",
    "StepRunRepository",
    "StructuredGenerationRequest",
    "StructuredGenerationResult",
]
