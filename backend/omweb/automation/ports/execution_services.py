# backend/omweb/automation/ports/execution_services.py

"""Optional service bag injected into NodeExecutor via ExecutionContext.

Some node types need external services that are scoped to the current
run's automation (policy enforcement, outbound delivery, AI gateway).
Rather than baking these into ExecutionContext's signature (which
would make it a kitchen sink and break existing tests), we bundle
them into an optional ``ExecutionServices`` object that callers can
attach.

Executors that need a specific service MUST check for ``None`` and
raise ``ExecutionError`` with a clear message when it is missing.
A missing service is not a programming error — some runtimes (unit
tests, the ``/test`` endpoint that runs without a full automation
context) legitimately provide fewer services.

Design rules
------------
* **All fields are optional.** No executor may assume any service is
  available unless the node's ``requires_credentials`` flag or its
  capability set implies it.
* **Protocols, not concrete classes.** Services are typed against
  their ports (``PolicyBrokerPort``, ``DeliveryPort``,
  ``ModelGateway``), so adapters can be swapped without touching
  executors.
* **Immutable.** ``frozen=True`` prevents accidental mutation across
  the run's lifetime.
* **No business logic.** This is a container, not a service locator.
  Do not add ``get_*()`` methods that lazily build services.

Project-scoped services (engineering plan P0-2)
-----------------------------------------------
The three fields ``knowledge_source``, ``memory_source`` and
``project_context`` provide access to the current run's project
data. They are built per-run by the composition root
(``omweb/main.py``) and are ALWAYS scoped to the automation's
``project_id``:

* ``knowledge_source`` -- read-only search over the project's
  indexed knowledge (FTS / hybrid). Used by ``knowledge.search``
  nodes. MUST be ``None`` for global-scope automations.
* ``memory_source``    -- read-only retrieval of conversation
  memory for the run's scope. Used by ``memory.read`` nodes.
  MUST be ``None`` for global-scope automations.
* ``project_context``  -- resolver for project metadata
  (notebook, tasks, instructions). Used by ``project.*`` nodes.
  MUST be ``None`` for global-scope automations.

Enforcement of the "project-scope only" rule happens at compile
time (``domain/workflow/graph_validation.py``, future work) and at
run time (the ``require_*`` helpers below return a clear error
when the scope is wrong). Do NOT relax these checks in executors.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from omweb.automation.ports.delivery import DeliveryPort
from omweb.automation.ports.model_gateway import ModelGateway
from omweb.automation.ports.policy import PolicyBrokerPort
from omweb.automation.shared.security.permissions import (
    PermissionSet,
)

if TYPE_CHECKING:
    # Imported for type-checkers and IDEs only. The runtime module
    # does not need the concrete classes because every annotation
    # in this file is a string (see ``from __future__ import
    # annotations`` above). Keeping these imports behind
    # TYPE_CHECKING protects the module from import failures while
    # a port is being developed in parallel — the field defaults to
    # ``None`` regardless of whether the port module exists yet.
    from omweb.automation.ports.agent_run import AgentRunPort
    from omweb.automation.ports.knowledge_source import (
        KnowledgeSearchPort,
    )
    from omweb.automation.ports.memory_source import MemorySourcePort
    from omweb.automation.ports.project_context import (
        ProjectContextPort,
    )


@dataclass(frozen=True, slots=True)
class ExecutionServices:
    """Optional services available to node executors.

    Attributes:
        policy_broker: Authorizes Action nodes (Telegram, Email,
            HTTP-with-side-effects). Provides allow/deny/approval
            decisions.
        delivery_port: Enqueues outbound messages to the outbox.
            Telegram and Email nodes use this rather than calling
            APIs directly.
        model_gateway: Executes structured AI generations. AI
            nodes use this.
        automation_id: The automation the current run belongs to.
            Passed to ``ActionRequest`` so policies evaluate
            against the correct scope.
        project_id: The project scope of the automation (None for
            global-scope automations). Also passed to
            ``ActionRequest``.
        knowledge_source: Project-scoped knowledge search port
            (P0-2). ``None`` for global-scope automations.
        memory_source: Project-scoped memory retrieval port
            (P0-2). ``None`` for global-scope automations.
        project_context: Project-scoped metadata resolver port
            (P0-2). ``None`` for global-scope automations.
        default_model: ``ModelSelection`` from
            ``domain.automation.entity``. Typed as ``Any`` to
            avoid a circular import -- the entity module imports
            from ``ports`` transitively. ``ai.task`` uses this
            when the node does not specify its own model.
    """

    policy_broker: PolicyBrokerPort | None = None
    delivery_port: DeliveryPort | None = None
    model_gateway: ModelGateway | None = None
    automation_id: str | None = None
    project_id: str | None = None
    knowledge_source: KnowledgeSearchPort | None = None
    memory_source: MemorySourcePort | None = None
    project_context: ProjectContextPort | None = None
    notebook_source: Any | None = None
    """Filesystem-backed project notebook adapter (Phase 5).

    Reads Markdown files from ``<workspace>/notebook/``. Typed
    as ``Any`` (rather than a concrete adapter class) to keep
    this ports module free of an import back to the adapters
    layer — a cleaner hexagonal boundary than the P0-2 imports
    that already accept this trade-off.

    Consumers read ``list_notebooks`` and ``read_notebook``
    from this object. ``None`` for global automations, and any
    node that needs it will fail at
    ``require_notebook_source()`` with a clear message.
    """
    tool_registry: Any | None = None
    """Platform tool registry (Phase 4).

    The same ``web_tool_registry`` singleton used by the chat
    dispatcher. Gives nodes access to every built-in tool
    (``web_search``, ``http_fetch``, ``bash``,
    ``str_replace_editor``, ...) and any bundle-installed tool
    without running the full agent loop.

    Notable consumers:
      * ``web.search`` (Phase 4) — resolves ``web_search`` via
        ``resolve_tool_runtime`` and invokes it directly.
      * (planned Phase 5) ``tool.run`` — arbitrary tool by name.
      * (planned Phase 5) ``mcp.call`` — via
        ``mcp__<server>__<tool>`` ids.

    When ``None``, nodes that need it fail at
    ``require_tool_registry()`` with a clear message. The field is
    scope-independent: both global and project automations see it.
    """
    session_factory: Any | None = None
    """Automation DB ``async_sessionmaker`` (Phase 4d).

    Needed by nodes that must persist rows outside the current
    step's transaction (e.g. ``case.create`` opens its own
    short-lived session so a later step failure does not roll
    back the case -- the case must survive even if the workflow
    errors after creation).

    Typed as ``Any`` to avoid importing SQLAlchemy into this
    pure ports module. When ``None``, nodes that need it fail
    at their own point of use with a clear message.
    """
    agent_runner: AgentRunPort | None = None
    """Headless PELDRUN agent runtime (Phase 3).

    Used by the ``agent.run`` node to invoke the full agent loop
    (tool discovery, multi-step reasoning) rather than a single
    LLM call. When ``None``, ``agent.run`` fails with a clear
    error at ``require_agent_runner()``.

    Available regardless of scope (global or project); unlike
    ``knowledge_source``/``memory_source``, this is NOT scoped
    to a project. The adapter itself enforces the workspace
    boundary passed in ``AgentRunRequest.workspace_root``."""
    permission_set: PermissionSet | None = None
    """Automation-level authorization for RESTRICTED tools.

    Populated by the composition root from
    ``parse_permissions(automation.policies)``. The
    ``agent.run`` executor forwards this to
    ``AgentRunRequest.permissions``, where the adapter enforces
    it against every tool id before resolving the callable.

    Semantics:
      * ``None``        -- no permission data available; the
                          adapter denies every RESTRICTED tool
                          (fail-closed). SAFE tools still run.
      * ``EMPTY_PERMISSIONS`` -- permission system ran but the
                          automation has no grants; RESTRICTED
                          tools are denied with a "granted: []"
                          reason (more useful than ``None``
                          because the log line proves the check
                          ran).
      * Populated set  -- RESTRICTED tools whose ActionKind is
                          in ``allowed`` run; others are denied
                          and logged.

    SAFE tools (per ``trust.classify_tool``) are never filtered
    by this field -- they run regardless.
    """
    default_model: Any | None = None

    # ------------------------------------------------------------------
    # Convenience constructors
    # ------------------------------------------------------------------

    def require_policy_broker(self) -> PolicyBrokerPort:
        """Return the policy broker, or raise a clear error."""
        if self.policy_broker is None:
            from omweb.automation.shared.errors import ExecutionError

            raise ExecutionError(
                "This node requires a PolicyBroker, but none is "
                "available in the execution context. Ensure the "
                "caller built ExecutionServices with a policy_broker.",
                extra={"reason": "missing_service", "service": "policy_broker"},
            )
        return self.policy_broker

    def require_delivery_port(self) -> DeliveryPort:
        if self.delivery_port is None:
            from omweb.automation.shared.errors import ExecutionError

            raise ExecutionError(
                "This node requires a DeliveryPort, but none is "
                "available in the execution context.",
                extra={"reason": "missing_service", "service": "delivery_port"},
            )
        return self.delivery_port

    def require_model_gateway(self) -> ModelGateway:
        if self.model_gateway is None:
            from omweb.automation.shared.errors import ExecutionError

            raise ExecutionError(
                "This node requires a ModelGateway, but none is "
                "available in the execution context.",
                extra={"reason": "missing_service", "service": "model_gateway"},
            )
        return self.model_gateway

    def require_automation_id(self) -> str:
        if not self.automation_id:
            from omweb.automation.shared.errors import ExecutionError

            raise ExecutionError(
                "This node requires an automation_id, but none is "
                "available in the execution context.",
                extra={"reason": "missing_service", "service": "automation_id"},
            )
        return self.automation_id

    # ------------------------------------------------------------------
    # Project-scope helpers (P0-2)
    # ------------------------------------------------------------------

    def require_project_scope(self) -> str:
        """Return the ``project_id``, or raise a clear error.

        Used by every project-scoped executor (``knowledge.search``,
        ``memory.read``, ``project.*``). Global-scope automations
        have ``project_id=None``; a project-scoped node in a global
        automation is a compile-time error per the plan, but we
        also fail at run time as defense in depth.

        The returned string is guaranteed non-empty — a whitespace-
        only project_id is treated the same as ``None``.
        """
        if not self.project_id or not self.project_id.strip():
            from omweb.automation.shared.errors import ExecutionError

            raise ExecutionError(
                "This node requires project scope, but the run has "
                "no project_id. Project-scoped nodes are not "
                "allowed in global-scope automations.",
                extra={"reason": "project_scope_required"},
            )
        return self.project_id

    def require_knowledge_source(self) -> KnowledgeSearchPort:
        if self.knowledge_source is None:
            from omweb.automation.shared.errors import ExecutionError

            raise ExecutionError(
                "This node requires a KnowledgeSource, but none is "
                "available in the execution context. Ensure the "
                "automation is project-scoped and the composition "
                "root built ExecutionServices with a "
                "knowledge_source.",
                extra={
                    "reason": "missing_service",
                    "service": "knowledge_source",
                },
            )
        return self.knowledge_source

    def require_memory_source(self) -> MemorySourcePort:
        if self.memory_source is None:
            from omweb.automation.shared.errors import ExecutionError

            raise ExecutionError(
                "This node requires a MemorySource, but none is "
                "available in the execution context.",
                extra={
                    "reason": "missing_service",
                    "service": "memory_source",
                },
            )
        return self.memory_source

    def require_project_context(self) -> ProjectContextPort:
        if self.project_context is None:
            from omweb.automation.shared.errors import ExecutionError

            raise ExecutionError(
                "This node requires a ProjectContext, but none is "
                "available in the execution context.",
                extra={
                    "reason": "missing_service",
                    "service": "project_context",
                },
            )
        return self.project_context

    def require_notebook_source(self) -> Any:
        """Return the notebook adapter, or raise a clear error.

        Nodes that use ``notebook.list`` / ``notebook.read``
        MUST call this rather than reading
        ``self.notebook_source`` directly — the error message
        explicitly names the composition-root wiring requirement
        so operators know exactly what to check.
        """
        if self.notebook_source is None:
            from omweb.automation.shared.errors import ExecutionError

            raise ExecutionError(
                "This node requires a NotebookSource, but none is "
                "available in the execution context. Ensure the "
                "automation is project-scoped and the composition "
                "root built ExecutionServices with a "
                "notebook_source.",
                extra={
                    "reason": "missing_service",
                    "service": "notebook_source",
                },
            )
        return self.notebook_source

    def require_agent_runner(self) -> AgentRunPort:
        if self.agent_runner is None:
            from omweb.automation.shared.errors import ExecutionError

            raise ExecutionError(
                "This node requires an AgentRunPort, but none is "
                "available in the execution context. Ensure the "
                "composition root wired "
                "ExecutionServices.agent_runner.",
                extra={
                    "reason": "missing_service",
                    "service": "agent_runner",
                },
            )
        return self.agent_runner

    def require_session_factory(self) -> Any:
        """Return the session factory, or raise a clear error.

        Used by tools that need to persist rows outside the
        current step transaction (e.g. ``case_create``).
        """
        if self.session_factory is None:
            from omweb.automation.shared.errors import ExecutionError

            raise ExecutionError(
                "This node requires a session_factory, but none "
                "is available in the execution context. Ensure "
                "the composition root wired "
                "ExecutionServices.session_factory.",
                extra={
                    "reason": "missing_service",
                    "service": "session_factory",
                },
            )
        return self.session_factory

    def require_tool_registry(self) -> Any:
        """Return the tool registry, or raise a clear error.

        Used by nodes that invoke a built-in or bundle tool
        directly (e.g. ``web.search``). The registry is the same
        singleton the chat dispatcher uses, so tool settings,
        provider routing, and circuit breakers are identical.
        """
        if self.tool_registry is None:
            from omweb.automation.shared.errors import ExecutionError

            raise ExecutionError(
                "This node requires a tool_registry, but none is "
                "available in the execution context. Ensure the "
                "composition root wired "
                "ExecutionServices.tool_registry.",
                extra={
                    "reason": "missing_service",
                    "service": "tool_registry",
                },
            )
        return self.tool_registry


__all__ = ["ExecutionServices"]
