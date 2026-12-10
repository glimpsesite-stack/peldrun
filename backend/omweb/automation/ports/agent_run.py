# backend/omweb/automation/ports/agent_run.py

"""Port for invoking the PELDRUN agent runtime from Automation.

Automation nodes need to run the full agent loop (tool discovery,
multi-step reasoning, structured output) — not just a single LLM
call. The existing ``ModelGateway`` only does structured generation;
it cannot execute tools, inspect a workspace, or iterate.

This port is the bridge. It accepts a focused, self-contained
request (prompt + model + workspace + tools + budget) and returns
a structured result (output + status + deliverables + tokens).

Design decisions
----------------

1. **Does NOT depend on ``PeldrunEngine.run()``.**

   ``PeldrunEngine.run()`` is tied to the chat/job/SSE world:
   it consumes a ``job_id``, emits SSE events, calls
   ``job_manager.complete_job``, and records usage against a
   chat session. Automation has none of those. Instead, the
   adapter calls ``peldrun.runtime.executor.core_executor.execute``
   directly -- the pure, headless entry point.

2. **Headless by default.**

   ``event_listener=None`` suppresses event streaming. Advanced
   callers (Phase 4+) can request a listener via
   ``AgentRunRequest.metadata["event_listener"]`` if they want
   incremental output; today no automation node does.

3. **Deliverables are explicit.**

   The result carries a tuple of ``AgentDeliverable`` rather
   than embedding filesystem paths in free-form text. This lets
   downstream nodes iterate deterministically ("for each file
   the agent created, send it to Telegram").

4. **Failure is a value, not an exception.**

   ``AgentRunResult.status`` can be ``"succeeded"``,
   ``"failed"``, or ``"cancelled"``. The executor routes based
   on this — it does NOT catch exceptions to determine success.
   Exceptions from ``core_executor.execute`` (infrastructure,
   programming errors) propagate to the caller and are caught
   by the graph's error path.

5. **Optional, not required.**

   ``ExecutionServices.agent_runner`` is optional. Nodes that
   do not use ``agent.run`` (the entire existing catalog) are
   unaffected. Nodes that need it call
   ``services.require_agent_runner()`` and get a clear error
   when the composition root forgot to wire the adapter.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from omweb.automation.domain.automation.entity import ModelSelection
from omweb.automation.shared.security.permissions import (
    PermissionSet,
)


# ---------------------------------------------------------------------------
# Request
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AgentRunRequest:
    """Input to ``AgentRunPort.run``.

    Every field the adapter needs to execute a self-contained
    agent run. No external state, no global lookups — everything
    the agent needs is in this struct.

    Attributes:
        run_id: Automation run id (for logging/correlation).
            NOT the core executor's internal job_id; the adapter
            generates a fresh one.
        prompt: User task. Required.
        model_selection: Which provider/model to invoke. Resolved
            via ``VaultResolver`` before the request reaches the
            adapter; the adapter only consumes the resolved
            ``ConnectionContext``.
        workspace_root: Absolute path the agent will read/write.
        project_id: Automation's project scope (None for global).
        system_prompt: Override the default agent system prompt.
            When None, the adapter uses "You are peldrun, an
            autonomous specialist agent."
        agent_spec_id: Which agent from the registry to run. Only
            ``"peldrun"`` is guaranteed to exist; callers usually
            leave the default.
        allowed_tools: Explicit allowlist of tool ids. Empty tuple
            means "terminate + file_saver only". Use
            ``("__all__",)`` to expose every enabled tool (be
            careful with budget).
        max_steps: Hard cap on agent steps (1..100).
        temperature: Sampling temperature (0.0..2.0).
        timeout_seconds: Per-step timeout.
        total_timeout_seconds: Overall run timeout.
        project_rules: Free-form rules injected as a separate
            prompt block. Automation typically passes
            instructions from ``project_context``.
        metadata: Opaque passthrough. Reserved keys:
            * ``event_listener`` -- callable for streaming.
            * ``memory_context`` -- retrieved memory block.
    """

    run_id: str
    prompt: str
    model_selection: ModelSelection
    workspace_root: str
    project_id: str | None = None
    system_prompt: str | None = None
    agent_spec_id: str = "automation"
    """Identity of the agent for logging/telemetry.

    The default — ``"automation"`` — reflects that this is a
    DEDICATED automation agent, not a chat agent. The adapter
    never looks this up in ``agent_registry``; the adapter builds
    its own ``AgentSpec`` from ``AgentRunRequest`` fields. Setting
    this to a chat agent's id (``"peldrun"``) has no effect on
    chat — it only changes the label in logs.
    """
    allowed_tools: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    """Skill IDs to inject into the agent's system prompt.

    Resolved via ``omweb.skills.assignments.resolve_skill_injection_catalog``
    (the same code path chat uses). Empty tuple means "no skills"
    — the adapter does NOT auto-discover skills from a manifest
    (this agent has none).

    Skills appear in the system prompt as a ``[SKILL INSTRUCTIONS]``
    block, so the model can reference them while planning.
    """
    mcp_servers: tuple[str, ...] = ()
    """MCP server IDs whose tools should be exposed to the agent.

    Resolved via ``omweb.extensions.mcp_pool.get_tools`` (live
    discovery + persistent cache) followed by
    ``resolve_tool_runtime`` per remote tool. Empty tuple means
    "no MCP servers" — the agent runs with only the platform
    tools from ``allowed_tools``.

    Disabled servers, servers in non-``active`` state, and
    tools with ``user_enabled=False`` are silently skipped —
    the run proceeds with the remaining tools. A server-level
    discovery failure is logged but does NOT fail the run.
    """
    knowledge_source: Any | None = None
    """Optional ``KnowledgeSearchPort`` bound to the run's project.

    When set AND ``project_id`` is non-empty, the adapter wraps
    it as a ``knowledge_search`` tool and adds it to the
    agent's tool list. When ``None`` (global automations), the
    tool is NOT added — the agent has no knowledge base, and
    must say so if asked.

    The port is a protocol, not a value object: it is transient
    (in-process only) and must NEVER be serialized. Populated by
    ``agent/executor.py`` from
    ``ExecutionServices.knowledge_source``. Anything else
    (including ``None``) is a no-op.
    """
    notebook_source: Any | None = None
    """Optional ``NotebookAdapter`` bound to the run's project.

    When set AND ``notebook_list`` / ``notebook_read`` appear in
    ``allowed_tools``, the adapter builds two ``WebToolAdapter``
    instances that wrap ``list_notebooks`` and ``read_notebook``
    respectively. When ``None`` (global automations), those
    tools are silently omitted.

    Unlike ``knowledge_source``, this is NOT auto-attached — the
    workflow author must explicitly wire ``notebook.list.tools``
    and/or ``notebook.read.tools`` into ``agent.run.tools``.
    That way a project with dozens of notebooks doesn't bloat
    the agent's prompt unless the workflow actually needs them.
    """
    memory_source: Any | None = None
    """Optional ``MemorySourcePort`` bound to the run's project.

    When set AND ``memory_read`` appears in ``allowed_tools``,
    the adapter builds a ``WebToolAdapter`` that wraps
    ``retrieve``. Requires ``project_id`` to be non-empty.
    Global automations have no memory scope, so the tool is
    never attached for them.
    """
    project_context: Any | None = None
    """Optional ``ProjectContextPort`` bound to the run's project.

    When set AND ``tasks_list`` appears in ``allowed_tools``,
    the adapter builds a ``WebToolAdapter`` that wraps
    ``list_tasks``. Exposes the same ``status`` filter the
    standalone ``tasks.list`` node supports.
    """
    max_steps: int = 30
    temperature: float = 0.2
    timeout_seconds: float = 600.0
    total_timeout_seconds: float | None = 600.0
    project_rules: str | None = None
    permissions: PermissionSet | None = None
    """Automation-level authorization for RESTRICTED tools.

    When set, the adapter checks every tool in
    ``allowed_tools`` against ``permissions.allowed`` BEFORE
    resolving it. RESTRICTED tools whose ``ActionKind`` is not
    granted are dropped with a WARNING log line.

    When ``None``, RESTRICTED tools are denied (fail-closed).
    SAFE tools remain allowed regardless. This is the correct
    default: no way to prove the automation is authorized
    means no RESTRICTED tool runs.

    Populated by ``agent/executor.py`` from
    ``ExecutionServices.permission_set``. Empty
    ``PermissionSet()`` behaves like ``None`` for RESTRICTED
    tools -- the automation has no grants.
    """
    metadata: dict[str, Any] = field(default_factory=dict)
    """Opaque passthrough. Reserved keys:
        * ``event_listener`` -- callable for streaming.
        * ``memory_context`` -- retrieved memory block.
    """
    case_context: "CaseContext | None" = None
    """Support-case context available to the ``case_create`` tool.

    Populated by ``agent/executor.py`` when the run's input
    payload contains support records (``contact_id`` and
    ``case_id`` written by ``dispatch_inbound_event``). When
    ``None``, the ``case_create`` tool is not attached -- a
    global or manually-triggered run cannot create a case.

    The adapter NEVER passes this field to the underlying
    ``peldrun`` runtime; it is consumed only by the tool factory
    inside ``peldrun_agent_adapter.run``.
    """

    def __post_init__(self) -> None:
        """Fail-fast validation of invariants.

        Runs at construction time so a missing prompt or workspace
        fails BEFORE the adapter touches the filesystem or the LLM.
        Without this, a bad request propagates all the way to
        ``core_executor.execute`` and fails with an opaque error.
        """
        if not isinstance(self.run_id, str) or not self.run_id.strip():
            raise ValueError(
                "AgentRunRequest.run_id must be non-empty."
            )
        if not isinstance(self.prompt, str) or not self.prompt.strip():
            raise ValueError(
                "AgentRunRequest.prompt must be non-empty."
            )
        if (
            not isinstance(self.workspace_root, str)
            or not self.workspace_root.strip()
        ):
            raise ValueError(
                "AgentRunRequest.workspace_root must be non-empty."
            )
        if self.max_steps < 1 or self.max_steps > 100:
            raise ValueError(
                f"AgentRunRequest.max_steps must be 1..100, "
                f"got {self.max_steps!r}."
            )
        if self.temperature < 0.0 or self.temperature > 2.0:
            raise ValueError(
                f"AgentRunRequest.temperature must be 0.0..2.0, "
                f"got {self.temperature!r}."
            )


# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AgentDeliverable:
    """One file the agent created or modified during the run.

    Attributes:
        path: Path relative to ``workspace_root``.
        size_bytes: File size at the end of the run.
        mime_type: Best-effort MIME type; ``None`` when unknown.
    """

    path: str
    size_bytes: int
    mime_type: str | None = None


@dataclass(frozen=True, slots=True)
class CaseContext:
    """Support-case context handed to the agent for tool use.

    Populated by the ``agent.run`` executor from the run's
    ``input_payload`` (which carries the support records created
    by ``dispatch_inbound_event``). Never serialized across the
    process boundary -- it is a transient runtime object.

    Why this is not part of ``AgentRunRequest.metadata``: the
    fields are typed and required, not opaque strings, and the
    adapter uses them to build the ``case_create`` tool. Keeping
    them in a dedicated dataclass lets the type-checker verify
    every access and makes the tool factory's contract explicit.

    Attributes:
        session_factory: The automation DB ``async_sessionmaker``.
            The ``case_create`` tool opens its own short-lived
            session when the agent asks to create a case, so the
            new case survives even if the workflow errors
            afterwards. Typed as ``Any`` to avoid importing
            SQLAlchemy here; the tool knows how to use it.
        project_id: Project scope (None for global automations).
            ``case_create`` refuses to run in a global scope --
            the support model requires a project.
        contact_id: The support contact for this conversation.
            Already resolved by ``process_inbound_message`` and
            embedded in the run's ``input_payload``.
        connection_id: The channel connection that produced the
            inbound message. Required when creating a case (the
            ``cases.connection_id`` column is NOT NULL).
        external_thread_key: The channel-specific thread
            identifier (Telegram chat_id, email References root).
            ``case_create`` uses it to reuse an existing open
            case for the same contact instead of creating a
            duplicate.
    """

    session_factory: Any
    project_id: str | None
    contact_id: str | None
    connection_id: str | None
    external_thread_key: str | None
    case_id: str | None = None
    """The case that ``dispatch_inbound_event`` created for this
    run. The ``case_create`` tool reuses it directly instead of
    re-querying -- closes the race where the tool's own
    ``find_open_case_for_contact`` runs before the dispatch
    commit is visible.
    """


@dataclass(frozen=True, slots=True)
class AgentRunResult:
    """Output of ``AgentRunPort.run``.

    Attributes:
        output: Final text the agent produced. Empty when the
            agent failed before producing output.
        status: ``"succeeded"`` | ``"failed"`` | ``"cancelled"``.
        error: Structured error dict (``{"code", "message"}``)
            when status != "succeeded"; else ``None``.
        deliverables: Files created during the run.
        total_steps: Number of agent steps executed.
        input_tokens: Cumulative input tokens, or None if unknown.
        output_tokens: Cumulative output tokens, or None.
        cost_nano_usd: Cumulative cost in nano-USD, or None.
        duration_ms: Wall-clock duration, or None.
        metadata: Adapter-specific extras (e.g., tool call log).
    """

    output: str
    status: str
    error: dict[str, Any] | None = None
    deliverables: tuple[AgentDeliverable, ...] = ()
    total_steps: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_nano_usd: int | None = None
    duration_ms: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Port
# ---------------------------------------------------------------------------


@runtime_checkable
class AgentRunPort(Protocol):
    """Invoke the PELDRUN agent runtime."""

    async def run(self, request: AgentRunRequest) -> AgentRunResult:
        """Execute ``request`` and return the agent's result.

        Implementations MUST:
          * NEVER raise on agent-level failures (status reflects
            them). Only infrastructure errors propagate.
          * NEVER touch ``project_manager``, ``chat_storage_engine``,
            or ``job_manager`` -- this is headless.
          * Use ``workspace_root`` as the ONLY filesystem root the
            agent can read/write.

        Cancellation: if the caller cancels the coroutine, the
        adapter MUST call ``core_executor.cancel(job_id)`` in a
        ``finally`` block so a running agent does not leak.
        """
        ...


__all__ = [
    "AgentDeliverable",
    "AgentRunPort",
    "AgentRunRequest",
    "AgentRunResult",
    "CaseContext",
]
