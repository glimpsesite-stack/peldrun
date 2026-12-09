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
    agent_spec_id: str = "peldrun"
    allowed_tools: tuple[str, ...] = ()
    max_steps: int = 30
    temperature: float = 0.2
    timeout_seconds: float = 600.0
    total_timeout_seconds: float | None = 600.0
    project_rules: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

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
]
