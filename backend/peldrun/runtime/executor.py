# backend/peldrun/runtime/executor.py
"""
PELDRUN Core Runtime Executor.

Authoritative execution gateway inside peldrun-core.
Encapsulates AgentRunner, ToolCallAgent, ExecutionState, ContextManager, and EventEmitter.
Fully instrumented with P1-05 Structured Diagnostics & Latency Telemetry.
Persists immutable invocation records into token_ledger via usage_store and pricing_store.
Adheres strictly to the Runtime V1 contract in peldrun.runtime.contract.
Faithfully extracts and propagates reasoning_effort control to the agent's LLM provider.

Hardened under Phase M3 (PR 7 Refinement):
- Scoped Budget Enforcement: enforces child delegation budget ceilings strictly on child subtasks.
  Allows root primary agent runs to operate smoothly across their configured max_steps.
- Complete Event Queue Draining: guarantees all bridged async events drain prior to terminal result emission.
- Cascading and Independent Cancellation: parent cancellation terminates active children; child cancellation is isolated.
- Complete Lineage Accounting: persists parent_run_id and root_run_id in ledger invocation records.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set
import uuid

from peldrun.agents.base import AgentConfig
from peldrun.agents.multi.coordinator import MultiAgentCoordinator
from peldrun.agents.tool_call_agent import ToolCallAgent
from peldrun.context.builder import ContextManager
from peldrun.context.sidecar import load_context_sidecar
from peldrun.engine.runner import AgentRunner, RunnerConfig
from peldrun.engine.state import ExecutionState, MessageRole
from peldrun.events.emitter import EventEmitter
from peldrun.events.schema import EventType, PeldrunEvent
from peldrun.llm.accounting import (
    InvocationContext,
    default_tracker,
)
from peldrun.llm.capability_resolver import resolve_model_capabilities
from peldrun.llm.client import LLMResponse
from peldrun.llm.contracts import (
    CapabilitySource,
    CapabilityState,
    ConnectionContext,
    ModelCapabilities,
    ReasoningMode,
)
from peldrun.llm.providers import provider_factory
from peldrun.llm.providers.custom_plugin import PLUGIN_DESCRIPTOR_KEY
from peldrun.llm.request import (
    GenerationConfig,
    LLMRequest,
    ReasoningConfig,
    ResponseFormat,
    ToolChoiceSpec,
)
from peldrun.runtime.contract import BudgetExceededError, RunRequest, RunResult, RunStatus
from peldrun.runtime.diagnostics import DiagnosticsCollector
from peldrun.runtime.ports import AgentRegistryPort, NullAgentRegistryPort
from peldrun.runtime.pricing_store import get_pricing_store
from peldrun.runtime.usage_store import LLMInvocationRecord, get_usage_store
from peldrun.tools.builtins.delegate_tool import DelegateTool
from peldrun.tools.builtins.terminate import TerminateTool
from peldrun.tools.collection import ToolCollection
from peldrun.tools.registry import ToolRegistry

logger = logging.getLogger("peldrun.runtime.executor")


def _checkpoint_safe_metadata(metadata: Any) -> Dict[str, Any]:
    """
    Return a shallow copy of ``request.metadata`` that is safe to embed in ``ExecutionState``.

    ``ExecutionState`` is snapshotted to JSON on every step (``create_checkpoint``) and
    persisted for recovery, so every value stored in ``state.metadata`` must be
    JSON-serializable. ``RunRequest.metadata`` is also the channel through which the Web
    layer hands live, in-process collaborators to Core (``agent_registry``,
    ``tool_resolver``, ``resource_monitor_hook``, ...). Those objects must stay on the
    request, where the executor and the coordinator read them, but must never be copied
    into the persisted state: a single non-serializable entry makes every checkpoint
    fail with ``PydanticSerializationError`` and kills the run after its first step.

    Entries are probed individually with the same serializer pydantic uses for
    ``model_dump(mode="json")``, so anything that would break a checkpoint is dropped
    and everything else is kept untouched. The request's own dict is never modified.
    """
    if not isinstance(metadata, dict):
        return {}

    # Imported lazily: ``pydantic_core`` always ships with pydantic v2, and this keeps
    # the module import block unchanged.
    from pydantic_core import to_jsonable_python

    safe: Dict[str, Any] = {}
    dropped: List[str] = []
    for key, value in metadata.items():
        try:
            to_jsonable_python(value)
        except Exception:  # noqa: BLE001 - any serializer failure means "not checkpoint-safe"
            dropped.append(str(key))
            continue
        safe[key] = value

    if dropped:
        logger.debug(
            "Excluded non-serializable request metadata keys from run state: %s",
            sorted(dropped),
        )
    return safe


# ---------------------------------------------------------------------------
# ToolCallAgent bridge
# ---------------------------------------------------------------------------


class _ToolCallAgentBridge:
    """
    Presents a ``ProviderAdapter`` through the ``BaseLLMProvider``
    interface that ``ToolCallAgent`` expects.

    Background
    ----------
    ``ToolCallAgent`` (in ``peldrun.agents.tool_call_agent``) calls
    ``llm.generate(messages=..., tools=..., tool_choice=...)`` on every
    step. That is the legacy ``BaseLLMProvider`` signature. The
    native adapters in ``peldrun.llm.providers`` expose the modern
    ``generate(request: LLMRequest)`` interface instead.

    This bridge absorbs the difference. It stores a base ``LLMRequest``
    template (built once at construction from the run's connection,
    model, capabilities, generation, and reasoning intent) and clones
    it per call, overriding only ``messages``, ``tools``, and any
    per-call generation overrides the agent supplies.

    Design invariants
    -----------------
    * Zero capability logic. The bridge builds a request and delegates
      to ``adapter.generate(...)``. Everything the plan says about
      "the compiler owns intersection rules" stays true.
    * Per-call overrides win. When ``ToolCallAgent`` passes
      ``temperature=`` or ``max_tokens=`` explicitly, those values
      override the base template's values, matching the pre-M7.2
      behavior of ``AsyncLLMClient.chat_completion``.
    * Reasoning overrides respected. If the agent passes
      ``reasoning_effort="low"``, the bridge reconstructs the
      ``ReasoningConfig`` for that specific call.
    """

    def __init__(
        self,
        adapter: Any,
        base_request: LLMRequest,
        on_image_persist: Optional[Callable[[Any], Awaitable[Any]]] = None,
    ) -> None:
        self._adapter = adapter
        self._base_request = base_request
        # ------------------------------------------------------------------
        # Persistence callback for generated images (Phase 3).
        #
        # When provided, this is passed through to
        # ``collect_response`` so the StreamNormalizer persists every
        # inline image to disk BEFORE the response reaches the agent.
        # The callback receives an ``LLMOutputPart`` with ``data`` set
        # and returns an ``LLMOutputPart`` with ``file_id`` set (see
        # ``GeneratedMediaStorage.persist_image``).
        #
        # ``None`` means persistence is disabled for this run (storage
        # initialisation failed, or the caller explicitly opted out).
        # In that case Phase 2 behavior applies — images stay inline
        # in ``LLMResponse.output_parts`` and are not retrievable
        # after a restart.
        # ------------------------------------------------------------------
        self._on_image_persist = on_image_persist
        # Expose a subset of the legacy attributes for any consumer
        # (ToolCallAgent internals, diagnostics) that reads them.
        self.profile = getattr(adapter, "profile", None)
        self.provider_id = getattr(adapter, "provider_id", None)
        # [FIX-MODEL-NAME] Expose the model ID so error messages and
        # diagnostics that read `self.llm.model` (e.g. the empty-
        # response error in `tool_call_agent.step`) report the real
        # model name instead of "unknown". Mirrors the legacy
        # `AsyncLLMClient.model` attribute that `ToolCallAgent`
        # historically looked up.
        self.model = base_request.model_id

    # ------------------------------------------------------------------

    def _build_request(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]],
        tool_choice: str,
        **kwargs: Any,
    ) -> LLMRequest:
        """Clone the base request with this call's overrides applied."""
        gen = self._base_request.generation
        gen_updates: Dict[str, Any] = {}
        if kwargs.get("temperature") is not None:
            gen_updates["temperature"] = float(kwargs["temperature"])
        if kwargs.get("max_tokens") is not None:
            gen_updates["max_output_tokens"] = int(kwargs["max_tokens"])
        if gen_updates:
            gen = gen.model_copy(update=gen_updates)

        reasoning = self._base_request.reasoning
        per_call_effort = kwargs.get("reasoning_effort")
        if per_call_effort is not None:
            eff = str(per_call_effort).lower().strip()
            if eff in ("none", "off", "0"):
                reasoning = ReasoningConfig(
                    enabled=False, mode=ReasoningMode.NONE,
                )
            elif eff in ("low", "medium", "high", "minimal", "xhigh"):
                reasoning = ReasoningConfig(
                    enabled=True,
                    mode=ReasoningMode.EFFORT,
                    effort=eff,
                )
            else:
                reasoning = ReasoningConfig(
                    enabled=True, mode=ReasoningMode.ADAPTIVE,
                )

        # [FIX-TOOL-CHOICE-REQUIRED] Force the model to emit a real
        # tool call instead of writing code/prose that just DESCRIBES
        # a tool invocation.
        #
        # Background: the caller (ToolCallAgent.think) passes
        # ``tool_choice="auto"`` unconditionally. On strong models
        # (GPT-4o, Claude) that is fine — "auto" plus a clean system
        # prompt almost always produces a proper function call. On
        # weaker models (Gemma, GigaChat, small local models) "auto"
        # frequently results in the model printing a shell command or
        # a JSON tool payload as PLAIN TEXT. The user then sees code
        # on screen while nothing executes.
        #
        # Engineering fix: when the caller supplies tools, ALWAYS use
        # ``required`` (= ``any``). This is the OpenAI / Anthropic /
        # Gemini native mechanism for "you MUST call one of these
        # tools in this turn". The model cannot fall back to free
        # text as long as at least one tool is present. When no tools
        # exist (pure conversational turn), we still pass ``auto`` so
        # the model is free to reply with text.
        #
        # We respect an explicit caller override (``tool_choice !=
        # "auto"``) so callers that intentionally want free-form
        # replies still get them. Only the default ``auto`` is
        # upgraded.
        has_tools = bool(tools)
        if has_tools and (tool_choice is None or tool_choice == "auto"):
            effective_tool_choice = "required"
        else:
            effective_tool_choice = tool_choice or "auto"

        return self._base_request.model_copy(
            update={
                "messages": messages,
                "tools": tools or [],
                "tool_choice": ToolChoiceSpec(mode=effective_tool_choice),
                "generation": gen,
                "reasoning": reasoning,
            }
        )

    # ------------------------------------------------------------------

    async def generate(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: str = "auto",
        **kwargs: Any,
    ) -> LLMResponse:
        """
        Execute the request through the adapter.

        Streaming vs non-streaming is decided by whether the caller
        provided per-token callbacks:

        * Callbacks present  → use ``adapter.stream()`` via
          ``StreamNormalizer.collect_response()`` so ``on_chunk`` /
          ``on_thought_chunk`` fire per token. This is what
          ``ToolCallAgent`` needs to emit live THOUGHT / STEP_PROGRESS
          events for the frontend.

        * Callbacks absent   → use ``adapter.generate()`` directly
          (non-streaming). The response shape is identical; the
          difference is only in transport efficiency.

        This mirrors the pre-M7.2 behavior of
        ``AsyncLLMClient.chat_completion``:
        - streaming when callbacks are provided (default for agent mode)
        - buffered accumulation otherwise
        """
        # Extract callbacks before they leak into ``_build_request``
        # (which would pass them as unknown kwargs to the compiled payload).
        on_chunk = kwargs.pop("on_chunk", None)
        on_thought_chunk = kwargs.pop("on_thought_chunk", None)
        # [TOOL_CALL_STARTING] Early tool-call signal. Fired by the
        # StreamNormalizer the moment the provider emits its first
        # tool-call delta, several seconds before the arguments JSON
        # is complete. ToolCallAgent uses this to emit a
        # TOOL_CALL_STARTING event so the frontend can show a
        # "preparing <tool_name>…" placeholder during the wait.
        on_tool_call_start = kwargs.pop("on_tool_call_start", None)
        # [Phase 4] Image-output callback. Fired by the
        # StreamNormalizer once per generated image (after Phase 3
        # persistence, when configured). ToolCallAgent converts each
        # invocation into an EventType.IMAGE_OUTPUT event so the
        # frontend can render the image the moment it is available.
        on_image_output = kwargs.pop("on_image_output", None)
        # ``stream`` is used by AsyncLLMClient historically. Strip it
        # here because streaming is chosen by the presence of callbacks.
        kwargs.pop("stream", None)

        request = self._build_request(messages, tools, tool_choice, **kwargs)

        if (
            on_chunk is not None
            or on_thought_chunk is not None
            or on_tool_call_start is not None
        ):
            from peldrun.llm.stream_normalizer import collect_response

            return await collect_response(
                self._adapter.stream(request),
                model=request.model_id,
                # Pass the messages so the tokenizer fallback can
                # estimate input tokens accurately when the provider
                # did not report usage (LM Studio, older Ollama, ...).
                messages=messages,
                on_chunk=on_chunk,
                on_thought_chunk=on_thought_chunk,
                on_tool_call_start=on_tool_call_start,
                # Phase 3 persistence: forward the per-run callback so
                # the StreamNormalizer commits inline images to disk
                # before they reach the agent. When ``None``, the
                # normalizer preserves Phase 2 behavior (inline bytes).
                on_image_persist=self._on_image_persist,
                # Phase 4: forward the caller's image-output callback
                # so each persisted (or inline-fallback) image is
                # surfaced to the agent as it arrives. ``None``
                # disables emission — the run still works, but images
                # remain only in ``LLMResponse.output_parts`` with no
                # streaming notification to the UI.
                on_image_output=on_image_output,
            )

        # ------------------------------------------------------------------
        # Non-streaming path.
        #
        # The adapter's ``generate()`` method does not accept callbacks
        # — it returns the fully-assembled ``LLMResponse``. When the
        # caller supplied image-output or persist callbacks, we must
        # invoke them AFTER the fact so the non-streaming path
        # produces the same observable behavior as the streaming one.
        #
        # This branch is rarely hit in agent mode (``ToolCallAgent``
        # always provides streaming callbacks), but direct callers —
        # ad-hoc scripts, tests, provider probes — may use it. Getting
        # the contract right here prevents "images work in streaming
        # mode but disappear in non-streaming mode" surprises.
        #
        # Failure of either callback is logged and swallowed. The
        # agent's final response (``response.content`` +
        # ``response.tool_calls``) is unaffected — the image is an
        # additional signal, never a replacement.
        # ------------------------------------------------------------------
        response = await self._adapter.generate(request)

        if response.output_parts and (
            on_image_output is not None
            or self._on_image_persist is not None
        ):
            for idx, part in enumerate(response.output_parts):
                if not part.is_image():
                    continue

                # Phase 3 persistence (non-streaming path).
                if (
                    self._on_image_persist is not None
                    and part.data is not None
                ):
                    try:
                        persisted = self._on_image_persist(part)
                        if asyncio.iscoroutine(persisted):
                            persisted = await persisted
                        if (
                            persisted is not None
                            and persisted.data is None
                            and persisted.file_id
                        ):
                            response.output_parts[idx] = persisted
                            part = persisted
                        else:
                            logger.warning(
                                "Non-streaming persist returned an "
                                "invalid part for index %d. Falling "
                                "back to inline bytes.",
                                idx,
                            )
                    except Exception as persist_err:
                        logger.warning(
                            "Non-streaming image persistence failed "
                            "for index %d: %s",
                            idx,
                            persist_err,
                        )

                # Phase 4 image-output notification.
                if on_image_output is not None:
                    try:
                        result = on_image_output(part)
                        if asyncio.iscoroutine(result):
                            await result
                    except Exception as emit_err:
                        logger.debug(
                            "Non-streaming on_image_output callback "
                            "error for index %d: %s",
                            idx,
                            emit_err,
                        )

        return response

    async def chat_completion(self, *args: Any, **kwargs: Any) -> LLMResponse:
        return await self.generate(*args, **kwargs)

    async def chat_complete(self, *args: Any, **kwargs: Any) -> LLMResponse:
        return await self.generate(*args, **kwargs)


EventListener = Callable[[PeldrunEvent], Awaitable[None]]


class CoreRuntimeExecutor:
    """Public execution engine encapsulating Core agent lifecycle with telemetry instrumentation."""

    def __init__(self) -> None:
        self._active_runners: Dict[str, AgentRunner] = {}
        self._run_children: Dict[str, Set[str]] = {}
        self._run_parents: Dict[str, str] = {}
        self._job_to_run: Dict[str, str] = {}

    def cancel(self, run_or_job_id: str) -> bool:
        """Cancel an active execution supporting independent and cascading cancellation."""
        canonical_id = self._job_to_run.get(run_or_job_id, run_or_job_id)
        cancelled_any = False

        runner = self._active_runners.get(canonical_id) or self._active_runners.get(run_or_job_id)
        if runner:
            runner.cancel()
            logger.info("Cancellation signal dispatched for active execution handle: %s", canonical_id)
            cancelled_any = True

        children = list(self._run_children.get(canonical_id, set()))
        for child_id in children:
            child_runner = self._active_runners.get(child_id)
            if child_runner:
                child_runner.cancel()
                logger.info("Cascaded cancellation to child execution handle: %s", child_id)
                cancelled_any = True

        return cancelled_any

    async def execute(
        self,
        request: RunRequest,
        event_listener: Optional[EventListener] = None,
        custom_tools: Optional[List[Any]] = None,
        restored_state: Optional[ExecutionState] = None,
    ) -> RunResult:
        """
        Execute an autonomous agent task adhering strictly to canonical RunRequest.
        Orchestrates ContextManager assembly, LLM client, tool execution, telemetry, and durable token persistence.

        Parameters
        ----------
        request
            Canonical invocation request. For a resumed run,
            ``request.prompt`` should carry the ORIGINAL prompt that is
            already present in ``restored_state.messages`` -- the
            executor does NOT re-add it.
        event_listener
            Optional async listener subscribed to every PeldrunEvent.
        custom_tools
            Optional additional tools to register for this run.
        restored_state
            When provided, this is a RESUMED run (typically built by
            ``RecoveryManager.plan_resume`` or read from
            ``CheckpointManager.arestore_state``). The executor skips
            context assembly and uses ``restored_state`` verbatim as
            the ``initial_state`` handed to ``AgentRunner``. The
            state's persisted ``messages``, ``current_step``, and
            tool-call history are the single source of truth; the
            executor does NOT rebuild them from the request.
        """
        job_id = request.job_id
        run_id_str = str(request.run_id)
        parent_run_id = request.parent_run_id
        root_run_id = request.root_run_id or run_id_str
        delegation_depth = request.delegation_depth

        start_time = time.time()
        ws_root = str(request.workspace.root_path)
        chat_id = request.workspace.chat_id
        project_id = request.workspace.project_id or "default_project"
        spec = request.agent_spec
        llm_cfg_dict = request.llm_config

        self._job_to_run[job_id] = run_id_str
        if parent_run_id:
            self._run_children.setdefault(parent_run_id, set()).add(run_id_str)
            self._run_parents[run_id_str] = parent_run_id

        # 1. Initialize Diagnostics Collector
        diagnostics = DiagnosticsCollector(
            run_id=run_id_str,
            job_id=job_id,
            chat_id=chat_id,
        )

        # 2. Initialize EventEmitter and bind event listener with durable queue tracking
        emitter = EventEmitter(run_id=run_id_str)

        # [P2 FIX — ResourceMonitor optional hook]
        # The historical ``_telemetry_event_interceptor`` (below)
        # imported ``omweb.services.resource_monitor_service``
        # inline and drove span creation directly. That violated the
        # Core/OMWeb boundary (fixed in P0 Item 2). The monitor now
        # subscribes to the same emitter events from OUTSIDE Core.
        #
        # The bridge below is the contract:
        #   * ``request.metadata["resource_monitor_hook"]`` must be a
        #     synchronous callable that accepts one ``PeldrunEvent``.
        #   * ``omweb`` supplies it via ``start_run.py`` /
        #     ``peldrun_engine`` after constructing the run request.
        #   * When absent, ``emitter`` has no extra subscriber and
        #     the run behaves exactly as before the P2 fix.
        #
        # The hook is called SYNCHRONOUSLY (not awaited). Resource
        # monitoring is telemetry-only; it must NEVER block or slow
        # the agent loop. Any exception raised by the hook is
        # swallowed so a broken monitor cannot fail a run.
        _monitor_hook = (
            request.metadata.get("resource_monitor_hook")
            if isinstance(request.metadata, dict)
            else None
        )
        if callable(_monitor_hook):
            def _monitor_bridge(evt: PeldrunEvent) -> None:
                try:
                    _monitor_hook(evt)
                except Exception as _mon_exc:  # noqa: BLE001
                    logger.debug(
                        "Resource monitor hook failed for %s: %s",
                        run_id_str,
                        _mon_exc,
                    )
            emitter.subscribe_all(_monitor_bridge)

        main_loop = asyncio.get_running_loop()

        active_tool_calls: Dict[str, str] = {}
        pending_listener_futures: Set[Any] = set()

        def _telemetry_event_interceptor(evt: PeldrunEvent) -> None:
            if hasattr(evt, "step") and isinstance(evt.step, int) and evt.step > 0:
                diagnostics.set_step(evt.step)

            # [P0-2 FIX — Core/OMWeb boundary]
            # The historical implementation imported
            # ``omweb.services.resource_monitor_service`` here and drove
            # the resource monitor's span lifecycle directly from the
            # core executor. That violated the plan's architecture rule
            # that ``peldrun`` must not depend on ``omweb``.
            #
            # The omweb layer now subscribes to the same emitter events
            # (TOOL_CALL / OBSERVATION) from its own side and manages
            # span tracking there. The executor is provider-neutral and
            # remains importable in isolation (unit tests, CLI tools,
            # headless runs).

            # --- Diagnostics Collector Tracking (existing) ---
            if evt.type in (EventType.TOOL_CALL, getattr(EventType, "TOOL_CALLED", None)):
                t_name = str(evt.payload.get("tool_name") or evt.payload.get("tool") or "tool")
                call_key = diagnostics.start_tool(tool_name=t_name, step_num=evt.step)
                active_tool_calls[t_name] = call_key

            elif evt.type in (EventType.OBSERVATION, getattr(EventType, "TOOL_COMPLETED", None)):
                t_name = str(evt.payload.get("tool_name") or evt.payload.get("tool") or "")
                call_key = active_tool_calls.pop(t_name, None)
                if not call_key and active_tool_calls:
                    call_key = active_tool_calls.pop(list(active_tool_calls.keys())[-1])

                is_err = bool(evt.payload.get("error"))
                err_msg = str(evt.payload.get("error")) if is_err else None
                if call_key:
                    diagnostics.complete_tool(call_key=call_key, success=not is_err, error_message=err_msg)

        emitter.subscribe_all(_telemetry_event_interceptor)

        if event_listener:
            def _sync_listener_bridge(evt: PeldrunEvent) -> None:
                if asyncio.iscoroutinefunction(event_listener):
                    fut = asyncio.run_coroutine_threadsafe(event_listener(evt), main_loop)
                    pending_listener_futures.add(fut)
                    fut.add_done_callback(pending_listener_futures.discard)
                else:
                    event_listener(evt)

            emitter.subscribe_all(_sync_listener_bridge)

        # 3. Build Tool Registry and configure Native Delegation
        registry = ToolRegistry(workspace_root=ws_root)
        registry.register(TerminateTool(workspace_root=ws_root))

        agent_id_clean = (spec.id or "").lower().strip()
        is_lead_agent = agent_id_clean in ("peldrun", "lead", "team_lead")
        can_delegate = (
            request.delegation_allowed
            and request.delegation_depth == 0
            and is_lead_agent
        )

        if can_delegate:
            # [P2 FIX — AgentRegistryPort wiring]
            # The historical coordinator constructor omitted
            # ``agent_registry``, which caused the coordinator to fall
            # through to ``parent_request.agent_spec.tools`` whenever
            # it needed to resolve a specialist's authorized tool
            # allowlist. That fallback is correct but coarse: it uses
            # the parent's tools verbatim instead of the specialist's
            # own manifest, so a researcher's tools leak into a
            # coder's child run and vice versa.
            #
            # The registry is injected via ``request.metadata`` so
            # that the omweb layer (which owns the real registry) can
            # supply it without executor.py importing omweb. When
            # absent (unit tests, headless runs, CLI invocations),
            # ``NullAgentRegistryPort`` is used — the coordinator's
            # fallback path then runs exactly as before.
            _agent_registry: AgentRegistryPort = (
                request.metadata.get("agent_registry")
                if isinstance(request.metadata, dict)
                and isinstance(
                    request.metadata.get("agent_registry"),
                    AgentRegistryPort,
                )
                else NullAgentRegistryPort()
            )

            # [DELEGATION — child tool resolution]
            # Without a resolver the coordinator falls back to its minimal
            # built-in tool set (web_search, python_execute, bash,
            # str_replace_editor, file_saver, file_reader), so a delegated
            # specialist would lose http_fetch, browser, source control and
            # MCP tools. The Web layer injects a platform-aware resolver
            # through ``request.metadata["tool_resolver"]`` (Core must not
            # import omweb). Any non-callable value is ignored.
            _child_tool_resolver = (
                request.metadata.get("tool_resolver")
                if isinstance(request.metadata, dict)
                else None
            )
            if not callable(_child_tool_resolver):
                _child_tool_resolver = None

            # Per-run specialist model routing (composer policy). The
            # object is produced by the Web layer (``PolicyModelRouter``)
            # and passed through ``request.metadata`` so Core never
            # imports omweb. A missing router falls back to "child
            # inherits parent's model" — the exact pre-M2 behavior.
            _model_router = (
                request.metadata.get("child_model_router")
                if isinstance(request.metadata, dict)
                else None
            )
            if _model_router is not None and not hasattr(_model_router, "candidates"):
                _model_router = None

            coordinator = MultiAgentCoordinator(
                parent_emitter=emitter,
                workspace_root=ws_root,
                step_timeout_seconds=float(request.step_timeout_seconds or 120.0),
                default_max_steps=int(spec.max_steps),
                execute_fn=self.execute,
                parent_request=request,
                agent_registry=_agent_registry,
                tool_resolver=_child_tool_resolver,
                model_router=_model_router,
            )
            delegate_tool = DelegateTool(
                coordinator=coordinator,
                parent_run_id=run_id_str,
                root_run_id=root_run_id,
                delegation_depth=delegation_depth,
                budget=request.budget,
                workspace_root=ws_root,
            )
            registry.register(delegate_tool)
            logger.info("Native DelegateTool wired for Team Lead run %s", run_id_str)
        else:
            logger.debug(
                "Delegation prohibited for run %s (agent=%s, allowed=%s, depth=%s)",
                run_id_str,
                agent_id_clean,
                request.delegation_allowed,
                delegation_depth,
            )

        if custom_tools:
            for tool in custom_tools:
                registry.register(tool)

        tool_collection: ToolCollection = getattr(
            registry,
            "_collection",
            ToolCollection(registry.list_tools()),
        )

        # 4. Configure LLM Provider with Scoped Budget Enforcement
        base_url = llm_cfg_dict.get("base_url") or "http://127.0.0.1:1234/v1"
        api_key = llm_cfg_dict.get("api_key") or "EMPTY"
        # [M7.2] Removed the historical `min(..., 4096)` ceiling.
        # The value is already resolved correctly by
        # `dispatcher._resolve_model_max_output_tokens` before being
        # placed in `llm_cfg_dict["max_tokens"]`. Enforcing a second
        # hard cap here silently discarded the user's per-model budget.
        max_tokens = int(llm_cfg_dict.get("max_tokens") or 8192)
        step_timeout = float(request.step_timeout_seconds or 120.0)
        model_name = llm_cfg_dict.get("model", "default")
        provider_name = llm_cfg_dict.get("provider", "openai")

        # [FIX-LLM-REQUEST-TIMEOUT] Distinguish between the per-step
        # ceiling (``step_timeout``, enforced by AgentRunner) and the
        # per-request HTTP timeout (``llm_request_timeout``, enforced
        # by AsyncLLMClient here). Previously this function hardwired
        # ``LLMConfig.timeout = step_timeout``, which made the user's
        # dedicated ``llm_request_timeout_seconds`` setting from
        # /settings/runtime have zero effect in agent mode.
        #
        # Resolution:
        #   1. ``llm_cfg_dict["timeout"]`` — set by dispatcher from
        #      runtime_settings.json (or by an explicit per-request
        #      override, which wins at the dispatcher level).
        #   2. Fall back to ``step_timeout`` when no separate LLM
        #      timeout is configured — preserves the historical
        #      behavior for deployments that never set one.
        #
        # The outer step_timeout will still cap this value in practice
        # (a request that exceeds the step ceiling is cancelled by the
        # runner regardless of what the client's HTTP timeout says).
        # Users who want llm_request_timeout to actually bite must set
        # it <= step_timeout — otherwise the step ceiling fires first.
        _configured_llm_timeout = llm_cfg_dict.get("timeout")
        try:
            llm_request_timeout = float(
                _configured_llm_timeout
                if _configured_llm_timeout is not None
                else step_timeout
            )
        except (TypeError, ValueError):
            llm_request_timeout = step_timeout

        # ------------------------------------------------------------------
        # [M7.2 / M9] Adapter-based LLM setup.
        #
        # Two paths share a single factory entry point:
        #
        #   1. **Built-in / legacy** — ``adapter_provider_id`` is
        #      ``"openai_compat"``, which internally wraps
        #      ``OpenAICompatProvider`` → ``AsyncLLMClient``. Same
        #      watchdog timeouts, OOM fast-fail, error mapping, and
        #      SSE streaming behavior as before. The 4096-token hard
        #      ceiling is gone (the value is already resolved by
        #      ``dispatcher._resolve_model_max_output_tokens``).
        #
        #   2. **Plugin** — when the dispatcher detected that the
        #      active provider is an installed Provider Package, it
        #      stored the canonical provider ID and the plugin
        #      descriptor in ``llm_config`` under
        #      ``_peldrun_provider_id`` / ``_peldrun_extra_params``.
        #      We honor those here and pass them to the factory.
        #
        # The descriptor travels as plain data so that
        # ``peldrun.runtime`` never imports ``omweb`` — the
        # descriptor was resolved in the OMWeb layer (dispatcher)
        # and reaches us as an opaque dict.
        # ------------------------------------------------------------------
        adapter_provider_id = (
            llm_cfg_dict.get("_peldrun_provider_id") or "openai_compat"
        )
        adapter_extra_params: Dict[str, Any] = (
            llm_cfg_dict.get("_peldrun_extra_params") or {}
        )

        # Reserved overrides — populated by ``dispatcher.run_instrumented``
        # when the package has an active connection. When present, they
        # REPLACE the ``base_url`` and ``api_key`` from the run config,
        # because the package owns its own credentials.
        _base_url_override = llm_cfg_dict.get("_peldrun_base_url")
        _api_key_override = llm_cfg_dict.get("_peldrun_api_key")

        if adapter_provider_id != "openai_compat":
            _transport_hint = (
                adapter_extra_params.get(PLUGIN_DESCRIPTOR_KEY, {}).get(
                    "transport", "unknown"
                )
                if adapter_extra_params
                else "unknown"
            )
            logger.info(
                "Agent run %s routing to plugin provider %r "
                "(transport=%s, model=%s).",
                run_id_str,
                adapter_provider_id,
                _transport_hint,
                model_name,
            )

        # Resolve model capabilities honestly. When no metadata exists,
        # the resolver returns everything as UNKNOWN. We then honor any
        # explicit user intent by marking it as a manual override — this
        # matches the plan's "manual > all" priority chain.
        try:
            model_caps: ModelCapabilities = resolve_model_capabilities(
                provider_id=adapter_provider_id,
                model_id=model_name,
                connection_id=None,
            )
        except Exception as caps_err:
            logger.debug(
                "Capability resolution failed for %s: %s — treating as "
                "all-unknown.",
                model_name,
                caps_err,
            )
            model_caps = ModelCapabilities()

        # Parse the user's reasoning intent.
        raw_effort = llm_cfg_dict.get("reasoning_effort")
        user_effort_str: Optional[str] = None
        user_wants_reasoning = False
        if raw_effort:
            effort_str = str(raw_effort).lower().strip()
            if effort_str not in ("none", "off", "0", ""):
                user_wants_reasoning = True
                user_effort_str = effort_str

        # If the user explicitly wants reasoning but the resolver had no
        # information (UNKNOWN), honor the user's manual override. This
        # preserves the pre-M7.2 behavior where explicit `reasoning_effort`
        # was forwarded to the API regardless of the model's declared
        # support. Unsupported combinations still surface as provider
        # errors, same as before.
        if (
            user_wants_reasoning
            and model_caps.reasoning_details.state == CapabilityState.UNKNOWN
        ):
            model_caps.reasoning_details.state = CapabilityState.SUPPORTED
            model_caps.reasoning_details.source = CapabilitySource.MANUAL

        # Build the ReasoningConfig for the base request.
        if user_wants_reasoning and user_effort_str in (
            "low", "medium", "high", "minimal", "xhigh",
        ):
            reasoning_cfg = ReasoningConfig(
                enabled=True,
                mode=ReasoningMode.EFFORT,
                effort=user_effort_str,
            )
        elif user_wants_reasoning:
            # Explicit yes, no level — provider default (adaptive).
            reasoning_cfg = ReasoningConfig(
                enabled=True, mode=ReasoningMode.ADAPTIVE,
            )
        elif model_caps.reasoning_details.state == CapabilityState.SUPPORTED:
            # Model supports reasoning but user did not specify effort —
            # let the provider use its default.
            reasoning_cfg = ReasoningConfig(
                enabled=True, mode=ReasoningMode.ADAPTIVE,
            )
        else:
            # No reasoning intent, no model support — do not send.
            reasoning_cfg = ReasoningConfig(
                enabled=False, mode=ReasoningMode.NONE,
            )

        # Compatibility mirror: the downstream ExecutionState metadata
        # block still records "reasoning_effort" under its pre-M7.2 name.
        # We derive it from the same intent that built `reasoning_cfg`
        # so the persisted metadata stays coherent with what was actually
        # sent to the provider.
        resolved_effort: Optional[str] = (
            user_effort_str if user_wants_reasoning else "none"
        )

        # Build the connection context.
        #
        # For the legacy openai_compat path, ``extra_params`` is empty
        # (identical to pre-M9 behavior).
        #
        # For plugin providers, ``extra_params`` carries the descriptor
        # that ``PluginProviderAdapter._extract_descriptor`` expects,
        # keyed under ``PLUGIN_DESCRIPTOR_KEY``, plus every custom
        # connection field the package declared (scope, folder_id,
        # anthropic_version, ca_bundle_file, ...). The descriptor and
        # the custom fields are passed as an opaque dict — executor
        # never interprets them.
        #
        # ``base_url`` and ``api_key`` come from the package's active
        # connection when available (``_base_url_override`` /
        # ``_api_key_override``). Falls back to the run's config values
        # otherwise, preserving pre-M9 behavior for built-in providers.
        connection = ConnectionContext(
            connection_id=run_id_str,
            provider_id=adapter_provider_id,
            base_url=_base_url_override or base_url,
            api_key=_api_key_override or api_key,
            timeout=llm_request_timeout,
            extra_params=adapter_extra_params,
        )

        # Build the base LLMRequest template. The bridge clones this
        # for each ToolCallAgent call, overriding messages/tools only.
        base_llm_request = LLMRequest(
            provider_id=adapter_provider_id,
            model_id=model_name,
            connection_id=run_id_str,
            messages=[],
            system_prompt=None,
            tools=[],
            tool_choice=ToolChoiceSpec(mode="auto"),
            generation=GenerationConfig(
                temperature=float(spec.temperature),
                max_output_tokens=max_tokens,
            ),
            reasoning=reasoning_cfg,
            response_format=ResponseFormat(kind="text"),
            model_capabilities=model_caps,
            connection=connection,
        )

        # Create the adapter via factory, then wrap in the bridge.
        try:
            adapter = provider_factory.create(adapter_provider_id, connection)
        except Exception as create_err:
            logger.exception(
                "Failed to create LLM adapter for %s (%s): %s",
                adapter_provider_id,
                model_name,
                create_err,
            )
            diag = diagnostics.finalize(
                status=RunStatus.FAILED,
                failure_reason=f"Adapter creation failed: {create_err}",
            )
            return RunResult(
                run_id=run_id_str,
                job_id=job_id,
                status=RunStatus.FAILED,
                output=None,
                deliverables=[],
                total_steps=0,
                error=f"Adapter creation failed: {create_err}",
                error_code="ADAPTER_CREATION_FAILED",
                metadata={"diagnostics": diag.model_dump(mode="json")},
                created_at=start_time,
                completed_at=time.time(),
                parent_run_id=parent_run_id,
                root_run_id=root_run_id,
                delegation_depth=delegation_depth,
            )

        # ------------------------------------------------------------------
        # Phase 3 — Generated Media Storage.
        #
        # Build a per-run storage backend so that inline images produced
        # by the model are persisted to ``{workspace_root}/generated_images``
        # and registered with the artifact system BEFORE they reach any
        # downstream consumer (SSE, session.json, agent state).
        #
        # Design choices
        # --------------
        # * Lazy imports — ``peldrun.llm.generated_media_storage`` and
        #   ``peldrun.artifacts.manager`` are imported INSIDE this
        #   function so that ``executor.py`` does not pay the cost on
        #   every import and so that a bug in either module cannot
        #   prevent the executor from importing at all. A failure to
        #   build the storage is downgraded to a warning; the run
        #   proceeds with Phase 2 behavior (inline images, no
        #   post-restart retrieval).
        #
        # * No ``snapshot_baseline()`` — the baseline scan walks the
        #   entire workspace twice and SHA-256s every file, which is
        #   expensive on large workspaces. We only need
        #   ``arecord_mutation``, which reads its state from the
        #   SQLite manifest during ``ArtifactManager.__init__``
        #   (``_restore_from_store``). Skipping ``snapshot_baseline``
        #   leaves the manifest intact and avoids a redundant scan.
        #
        # * Reuse not enforced — the run does not currently own a
        #   single ``ArtifactManager`` instance for the whole run (the
        #   ``ToolRegistry`` constructs per-tool managers). Using a
        #   fresh instance here matches the existing pattern; SQLite
        #   writes are transactional, so cross-instance concurrency is
        #   safe. A future refinement could pass the same manager via
        #   ``request.metadata["artifact_manager"]`` to avoid
        #   revision-counter races — deferred until the tool layer
        #   exposes that field.
        # ------------------------------------------------------------------
        _on_image_persist: Optional[Callable[[Any], Awaitable[Any]]] = None
        try:
            from pathlib import Path as _Path
            from peldrun.artifacts.manager import (
                ArtifactManager as _ArtifactManager,
            )
            from peldrun.llm.generated_media_storage import (
                build_media_storage as _build_media_storage,
            )

            _media_workspace_id = chat_id or run_id_str
            _media_artifact_mgr = _ArtifactManager(
                workspace_root=ws_root,
                workspace_id=_media_workspace_id,
                chat_id=chat_id,
            )
            _media_storage = _build_media_storage(
                workspace_root=_Path(ws_root),
                workspace_id=_media_workspace_id,
                chat_id=chat_id,
                project_id=project_id,
                run_id=run_id_str,
                job_id=job_id,
                provider=provider_name,
                model=model_name,
                artifact_manager=_media_artifact_mgr,
            )
            _on_image_persist = _media_storage.persist_image
            logger.debug(
                "Generated media storage initialized for run %s "
                "(workspace_id=%s, chat_id=%s, project_id=%s)",
                run_id_str,
                _media_workspace_id,
                chat_id,
                project_id,
            )
        except Exception as _media_init_err:
            logger.warning(
                "Generated media storage init failed for run %s: %s. "
                "Generated images will stay inline (not persisted); "
                "they will NOT be retrievable after a restart.",
                run_id_str,
                _media_init_err,
            )
            _on_image_persist = None

        llm_provider = _ToolCallAgentBridge(
            adapter=adapter,
            base_request=base_llm_request,
            on_image_persist=_on_image_persist,
        )

        original_generate = llm_provider.generate
        usage_store = get_usage_store()
        pricing_store = get_pricing_store()

        cumulative_tokens = 0
        cumulative_cost_nano = 0
        budget = request.budget

        # Scope budget enforcement: apply subtask token/cost limits strictly to delegated children.
        # Root primary agent runs execute across their configured max_steps without premature token choking,
        # unless an explicit token/cost limit is requested via metadata.
        is_delegated_subrun = bool(parent_run_id) or (delegation_depth > 0)
        token_ceiling: Optional[int] = None
        cost_ceiling: Optional[int] = None

        if is_delegated_subrun and budget:
            token_ceiling = budget.max_total_tokens
            cost_ceiling = budget.max_cost_nano_usd
        elif not is_delegated_subrun and isinstance(request.metadata, dict):
            token_ceiling = request.metadata.get("max_total_tokens") or request.metadata.get("root_token_budget")
            cost_ceiling = request.metadata.get("max_cost_nano_usd") or request.metadata.get("root_cost_budget")

        async def _instrumented_generate(*args: Any, **kwargs: Any):
            """
            Wrap the bridge's ``generate`` with:

            * Budget enforcement (pre and post-check).
            * Unified accounting via ``default_tracker``.

            Every invocation — success, failure, or cancellation —
            produces a ``token_ledger`` record. Failures and
            cancellations are recorded with ``usage_source="unknown"``
            and ``cost_status="unknown"`` so they are not silently
            lost (the pre-M8.2 code only recorded successful calls
            that returned usage).
            """
            nonlocal cumulative_tokens, cumulative_cost_nano

            if token_ceiling is not None and cumulative_tokens >= token_ceiling:
                raise BudgetExceededError(
                    f"Cumulative token budget exhausted: {cumulative_tokens} >= {token_ceiling}",
                    current_usage=cumulative_tokens,
                    limit=token_ceiling,
                    metric="tokens",
                )

            if cost_ceiling is not None and cumulative_cost_nano >= cost_ceiling:
                raise BudgetExceededError(
                    f"Cumulative cost budget exhausted: {cumulative_cost_nano} >= {cost_ceiling}",
                    current_usage=cumulative_cost_nano,
                    limit=cost_ceiling,
                    metric="cost_nano",
                )

            inv_start = time.time()
            inv_id = f"inv_{uuid.uuid4().hex[:12]}"
            inv_step = str(diagnostics._current_step)

            # One context object per call — captures identity, lineage,
            # and step info that the tracker stores on the record.
            tracker_ctx = InvocationContext(
                provider=provider_name,
                model_requested=model_name,
                mode="agent",
                job_id=job_id,
                chat_id=chat_id,
                project_id=project_id,
                run_id=run_id_str,
                step_id=inv_step,
                base_url=base_url,
                metadata={
                    "parent_run_id": parent_run_id,
                    "root_run_id": root_run_id,
                    "delegation_depth": delegation_depth,
                },
            )

            # ---------------------------------------------------------
            # Execute the LLM call. Failures and cancellations are
            # recorded before re-raising so accounting is complete
            # even for aborted runs.
            # ---------------------------------------------------------
            try:
                resp = await original_generate(*args, **kwargs)
            except asyncio.CancelledError:
                try:
                    await default_tracker.cancel(
                        tracker_ctx,
                        started_at=inv_start,
                        invocation_id=inv_id,
                    )
                except Exception as _cancel_rec_err:
                    logger.debug(
                        "Cancellation record skipped for run %s: %s",
                        run_id_str,
                        _cancel_rec_err,
                    )
                raise
            except Exception as exc:
                try:
                    await default_tracker.fail(
                        error=exc,
                        context=tracker_ctx,
                        started_at=inv_start,
                        invocation_id=inv_id,
                    )
                except Exception as _fail_rec_err:
                    logger.debug(
                        "Failure record skipped for run %s: %s",
                        run_id_str,
                        _fail_rec_err,
                    )
                raise

            inv_end = time.time()

            # ---------------------------------------------------------
            # Record success via the unified tracker. This writes to
            # `token_ledger` with `cost_status` explicitly set inside
            # `metadata` (known / free / unknown). Works even when
            # `resp.usage` is None.
            # ---------------------------------------------------------
            record = await default_tracker.complete(
                response=resp,
                context=tracker_ctx,
                started_at=inv_start,
                invocation_id=inv_id,
            )

            # ---------------------------------------------------------
            # Budget accumulation. Sources of truth:
            # * tokens: `resp.usage.total_tokens` when present, else
            #   leave the counter unchanged (unknown usage cannot be
            #   charged).
            # * cost:   `record.cost_nano_usd` which the tracker
            #   computed. Zero means free / unknown — either way we do
            #   not increment (there is nothing to charge).
            # ---------------------------------------------------------
            u = resp.usage
            if u and u.total_tokens:
                cumulative_tokens += int(u.total_tokens)
            if record.cost_nano_usd:
                cumulative_cost_nano += int(record.cost_nano_usd)

            # ---------------------------------------------------------
            # Diagnostics telemetry (unchanged semantics).
            # ---------------------------------------------------------
            diagnostics.record_llm_invocation(
                invocation_id=inv_id,
                provider=provider_name,
                model=model_name,
                started_at=inv_start,
                completed_at=inv_end,
                first_token_at=getattr(resp, "first_token_at", None),
                input_tokens=u.input_tokens if u else None,
                output_tokens=u.output_tokens if u else None,
                total_tokens=u.total_tokens if u else None,
                cached_tokens=u.cached_input_tokens if u else None,
                reasoning_tokens=u.reasoning_output_tokens if u else None,
                cost_nano_usd=record.cost_nano_usd,
                finish_reason=resp.finish_reason,
            )

            # ---------------------------------------------------------
            # Post-call budget check. Kept in the same place as
            # pre-M8.2 so a single over-budget call still fails the
            # run without dispatching another LLM request.
            # ---------------------------------------------------------
            if token_ceiling is not None and cumulative_tokens > token_ceiling:
                raise BudgetExceededError(
                    f"Cumulative token budget exceeded: {cumulative_tokens} > {token_ceiling}",
                    current_usage=cumulative_tokens,
                    limit=token_ceiling,
                    metric="tokens",
                )

            if cost_ceiling is not None and cumulative_cost_nano > cost_ceiling:
                raise BudgetExceededError(
                    f"Cumulative cost budget exceeded: {cumulative_cost_nano} > {cost_ceiling}",
                    current_usage=cumulative_cost_nano,
                    limit=cost_ceiling,
                    metric="cost_nano",
                )

            return resp

        llm_provider.generate = _instrumented_generate

        # 5. Instantiate Autonomous Agent with explicit LLM provider binding
        agent_config = AgentConfig(
            name=spec.name or spec.id,
            system_prompt=spec.system_prompt,
            max_steps=spec.max_steps,
        )
        if hasattr(agent_config, "workspace_root"):
            agent_config.workspace_root = ws_root

        agent = ToolCallAgent(
            config=agent_config,
            llm=llm_provider,
            tool_registry=registry,
            tool_collection=tool_collection,
            emitter=emitter,
            workspace_dir=ws_root,
        )
        agent.set_system_prompt(spec.system_prompt)
        agent.name = agent_config.name

        # 6. Assemble Context & Initialize Execution State via ContextManager
        sidecar = getattr(request, "context_sidecar", None)
        if sidecar is None and isinstance(request.metadata, dict):
            sidecar = request.metadata.get("context_sidecar") or request.metadata.get("sidecar")

        if sidecar is None and chat_id:
            try:
                session_dir_cand = (
                    request.metadata.get("session_dir")
                    if isinstance(request.metadata, dict)
                    else None
                )
                if session_dir_cand and Path(session_dir_cand).exists():
                    sidecar = load_context_sidecar(Path(session_dir_cand))
            except Exception as sidecar_err:
                logger.debug("Core executor sidecar auto-resolution notice: %s", sidecar_err)

        project_rules = getattr(request, "project_rules", None)
        if not project_rules and isinstance(request.metadata, dict):
            project_rules = request.metadata.get("project_rules")

        # ─────────────────────────────────────────────────────────────
        # [B14 FIX — Single Execution Authority for Context Assembly]
        #
        # This is the ONE AND ONLY place in the entire pipeline that
        # builds the LLM message list. The engine
        # (``PeldrunEngine.run``) deliberately does NOT assemble
        # messages anymore — it forwards only raw inputs
        # (sidecar, prompt, project_rules, system_prompt, and
        # memory_context) via ``RunRequest``, and this call
        # materialises the actual payload the model will see.
        #
        # Prior to this fix, both the engine and the executor built
        # the message list independently, with different
        # ``include_execution`` flags. Any UI surface that rendered
        # the engine's copy (via ``run_metadata["context_messages"]``)
        # showed a different message list from what the model
        # actually received. That divergence was B14.
        #
        # ``include_execution=True`` is the correct value HERE
        # because this is the agent-mode executor: the model needs
        # to see the current turn's tool-call telemetry so it can
        # continue the loop coherently. ``build_context_sidecar``
        # already strips stale ``current_execution`` blocks when the
        # turn is not running, so a resumed run cannot see tool
        # calls the crash invalidated.
        #
        # [P1.5] memory_context forwarding.
        #
        # ``request.memory_context`` carries the retrieved memory
        # block for this turn (produced by the dispatcher via
        # ``MemoryService.retrieve()`` before constructing the
        # RunRequest). It is forwarded here so the memory block
        # lands in the assembled system prompt as Tier 1D.
        #
        # For a FRESH run, this is the only injection point --
        # ``build_messages`` passes the block to
        # ``fit_all(memory_msgs=...)``, which merges it into the
        # first system message.
        #
        # For a RESUMED run (``restored_state is not None``), the
        # context assembly below still RUNS -- the ``build_messages``
        # call is unconditional, matching the pre-P1.5 structure --
        # but its OUTPUT IS DISCARDED. The restored state's
        # ``messages`` were built during the original run and
        # already contain whatever memory block was injected then;
        # ``initial_state = restored_state`` (in the resume branch
        # below) makes those the source of truth for the agent.
        #
        # Consequence: the ``memory_context`` forwarded here is
        # effectively ignored on resume. That is the correct
        # behavior, not a bug. Re-injecting it into
        # ``restored_state.messages`` would DUPLICATE the memory
        # block in the prompt. The ``MemoryContext`` transience
        # contract (memory_context is NEVER persisted) ensures a
        # resume cannot "remember" the old one, and the executor
        # intentionally does NOT attempt to reconstruct it.
        #
        # Do NOT add a metadata-based bypass here. If a future
        # caller wants to pre-build the context, they must pass it
        # through ``request.metadata["prebuilt_context"]`` under a
        # dedicated contract — NOT reuse the historical
        # ``context_messages`` key, whose removal is part of this
        # fix's guarantee.
        # ─────────────────────────────────────────────────────────────
        context_mgr = ContextManager()
        assembled_messages, budget_usage = context_mgr.build_messages(
            sidecar=sidecar,
            current_user_message=request.prompt,
            system_prompt=spec.system_prompt,
            project_rules=project_rules,
            include_execution=True,
            memory_context=request.memory_context,
        )

        # [P1.5] The log line now reports ``memory_tokens`` separately
        # so an operator can see how much of the active prompt budget
        # was spent on retrieved memory. ``memory_tokens=0`` for the
        # DISABLED / NO_NEED / empty-result cases -- see
        # ``TokenBudgetController.fit_all``'s docstring for the
        # accounting semantics.
        logger.info(
            "Context assembled for agent job %s (run %s) | model: %s | "
            "active tokens: %s / %s (memory: %s)",
            job_id,
            run_id_str,
            model_name,
            budget_usage.get("total_tokens", 0),
            budget_usage.get("effective_limit", 0),
            budget_usage.get("memory_tokens", 0),
        )

        # ─────────────────────────────────────────────────────────────
        # [FIX-MULTIMODAL] Inject multimodal attachment references into
        # the last user message before the agent sees the payload.
        #
        # The context manager builds messages from a plain-text prompt
        # only. Multimodal attachments (uploaded via /api/files/upload-temp)
        # are carried as lightweight ``fileId`` references and must be
        # resolved to inline ``image_url`` parts HERE, at the last
        # responsible boundary, so that every provider path (streaming,
        # non-streaming, tool loops, retries) sees the same multimodal
        # content without duplicating the resolution logic.
        #
        # Source precedence for the attachments list:
        #   1. request.llm_config["attachments"]  — set by dispatcher
        #      when the caller supplied attachments in llm_override.
        #      This is the historical path; retained for compatibility.
        #   2. request.metadata["attachments"]    — forwarded by
        #      peldrun_engine from context.attachments after File 26.
        #   3. Nothing.
        #
        # Filesystem resolution targets the canonical temp artifact
        # store under <storage_root>/artifacts/temp/<fileId>.
        # Rejections (bad id, missing file, unreadable bytes) are logged
        # and skipped — never fatal.
        # ─────────────────────────────────────────────────────────────
        _attachments_raw = None
        if isinstance(request.llm_config, dict):
            _attachments_raw = request.llm_config.get("attachments")
        if not _attachments_raw and isinstance(request.metadata, dict):
            _attachments_raw = request.metadata.get("attachments")

        if _attachments_raw and isinstance(assembled_messages, list) and assembled_messages:
            try:
                import base64 as _b64
                from peldrun.storage_paths import get_storage_root as _get_root

                _MIME_BY_EXT = {
                    "png": "image/png",
                    "jpg": "image/jpeg",
                    "jpeg": "image/jpeg",
                    "webp": "image/webp",
                    "gif": "image/gif",
                }
                _temp_dir = _get_root() / "artifacts" / "temp"

                # [FIX-WORKSPACE-FIRST] Resolve attachments from the
                # workspace copy first, temp as fallback.
                #
                # Why this ordering matters:
                #   * ``start_run.py`` copies every attachment to
                #     ``<chat_files>/.peldrun/user_uploads/<fileId>`` and
                #     (after the companion change in ``start_run.py``)
                #     deletes the temp original as soon as the copy
                #     succeeds. Reading temp first would therefore fail
                #     for any attachment that has already been persisted
                #     once — including regeneration runs, follow-up turns
                #     that reuse the same fileId, and any page reload
                #     past 24h when the periodic sweeper has run.
                #   * Reading workspace first is also faster (no need to
                #     fall back), and more resilient (temp may be
                #     cleaned up mid-run by the background cleaner).
                #
                # Both directories are content-scoped, and fileIds are
                # opaque UUIDs, so the same fileId in a different chat's
                # workspace is either the same image (safe) or a hash
                # collision (astronomically improbable).
                _workspace_upload_dir: Optional[Path] = None
                try:
                    # ws_root already points at <chat_files>.
                    _workspace_upload_dir = (
                        Path(ws_root) / ".peldrun" / "user_uploads"
                    )
                except Exception:
                    _workspace_upload_dir = None

                _image_parts: List[Dict[str, Any]] = []
                for _att in _attachments_raw:
                    if not isinstance(_att, dict):
                        continue
                    _fid = _att.get("fileId") or _att.get("file_id")
                    if not isinstance(_fid, str) or not _fid:
                        continue
                    # Reject traversal attempts. fileId is an opaque token
                    # like ``img_<hex>.<ext>``; anything else is a caller
                    # bug or attack.
                    if "/" in _fid or "\\" in _fid or ".." in _fid:
                        logger.warning(
                            "Skipping attachment with unsafe fileId %r", _fid
                        )
                        continue

                    # Resolve: workspace first, temp fallback.
                    _path: Optional[Path] = None
                    if _workspace_upload_dir is not None:
                        _ws_candidate = _workspace_upload_dir / _fid
                        if _ws_candidate.is_file():
                            _path = _ws_candidate
                    if _path is None:
                        _temp_candidate = _temp_dir / _fid
                        if _temp_candidate.is_file():
                            _path = _temp_candidate

                    if _path is None:
                        logger.warning(
                            "Attachment fileId %r not found in workspace "
                            "or temp store",
                            _fid,
                        )
                        continue
                    try:
                        _raw = _path.read_bytes()
                    except Exception as _read_exc:
                        logger.warning(
                            "Failed to read attachment %r: %s", _fid, _read_exc
                        )
                        continue
                    _ext = _path.suffix.lower().lstrip(".")
                    _mime = _MIME_BY_EXT.get(_ext, "image/png")
                    _encoded = _b64.b64encode(_raw).decode("ascii")
                    _image_parts.append({
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:{_mime};base64,{_encoded}",
                            "detail": "auto",
                        },
                    })

                if _image_parts:
                    # The last user message is the current turn's prompt
                    # (assembled_messages ends with the current user turn).
                    # Convert its content from a plain string into a
                    # multimodal parts list.
                    for _i in range(len(assembled_messages) - 1, -1, -1):
                        _msg = assembled_messages[_i]
                        if (
                            isinstance(_msg, dict)
                            and _msg.get("role") == "user"
                            and isinstance(_msg.get("content"), str)
                        ):
                            _text = _msg["content"]
                            _msg["content"] = (
                                [{"type": "text", "text": _text}]
                                + _image_parts
                            )
                            logger.info(
                                "Injected %d multimodal image(s) into "
                                "context for job %s (fileIds: %s)",
                                len(_image_parts),
                                job_id,
                                ", ".join(
                                    str(_att.get("fileId"))
                                    for _att in _attachments_raw
                                    if isinstance(_att, dict)
                                ),
                            )
                            break
                else:
                    logger.info(
                        "Multimodal attachments present for job %s but "
                        "none resolved to readable files. Continuing with "
                        "text-only context.",
                        job_id,
                    )
            except Exception as _mm_exc:
                # Multimodal injection is best-effort: if it fails for any
                # reason, fall back to the text-only context so the run
                # still proceeds. The user sees no image analysis but the
                # agent works normally.
                logger.warning(
                    "Multimodal attachment injection failed for job %s: %s",
                    job_id,
                    _mm_exc,
                )

        # [P0-2 FIX — Resume path]
        # When ``restored_state`` is supplied the executor MUST NOT
        # rebuild context from the request: the persisted state already
        # carries the full message history, tool results, and progress.
        # Rebuilding would duplicate the original user prompt and lose
        # the completed steps. The Runner rehydrates ``agent.messages``
        # from ``state.messages`` at each step, so ``restored_state`` IS
        # the source of truth on resume.
        if restored_state is not None:
            if str(restored_state.run_id) != run_id_str:
                logger.error(
                    "restored_state.run_id (%s) does not match "
                    "request.run_id (%s). Using restored_state verbatim; "
                    "downstream lineage tracking may be inconsistent.",
                    restored_state.run_id,
                    run_id_str,
                )
            initial_state = restored_state
            # Enrich metadata with the CURRENT run's context (job_id
            # can change if the operator resumed under a different
            # session). Preserve every field the checkpoint carried so
            # that nothing the original run recorded is lost.
            initial_state.metadata.update({
                "job_id": job_id,
                "parent_run_id": parent_run_id,
                "root_run_id": root_run_id,
                "delegation_depth": delegation_depth,
                "resumed": True,
            })
            logger.info(
                "Resuming run %s from restored_state at step %d with "
                "%d persisted message(s). Context assembly skipped.",
                run_id_str,
                initial_state.current_step,
                len(initial_state.messages or []),
            )
            # Best-effort pre-rehydration of ``agent.messages`` from
            # the restored state. The Runner also rehydrates per step,
            # but pre-populating avoids a blank first-call frame if the
            # Runner reads ``agent.messages`` before its own rehydration
            # runs. Failure here is not fatal: the Runner's rehydration
            # will still fire on the first step.
            try:
                _restored_msgs = list(initial_state.messages or [])
                _rehydrated = []
                for _m in _restored_msgs:
                    if isinstance(_m, dict):
                        _role = _m.get("role", "user")
                        _content = _m.get("content", "")
                    else:
                        _role_obj = getattr(_m, "role", "user")
                        _role = (
                            _role_obj.value
                            if hasattr(_role_obj, "value")
                            else str(_role_obj)
                        )
                        _content = getattr(_m, "content", "")
                    _rehydrated.append({"role": _role, "content": _content})
                agent.messages = _rehydrated
            except Exception as rehydrate_err:
                logger.warning(
                    "Could not pre-rehydrate agent.messages from "
                    "restored_state (Runner will rehydrate per step): %s",
                    rehydrate_err,
                )
        else:
            initial_state = ExecutionState(
                run_id=run_id_str,
                task_prompt=request.prompt,
                agent_name=agent.name,
                max_steps=spec.max_steps,
                workspace_root=ws_root,
                metadata={
                    "run_id": run_id_str,
                    "job_id": job_id,
                    "parent_run_id": parent_run_id,
                    "root_run_id": root_run_id,
                    "delegation_depth": delegation_depth,
                    # Live collaborators injected by the Web layer (agent_registry,
                    # tool_resolver, ...) stay on ``request.metadata`` but must not be
                    # copied into the checkpointed state, which is serialized to JSON.
                    "request_metadata": _checkpoint_safe_metadata(request.metadata),
                    "reasoning_effort": resolved_effort,
                    "context_budget": budget_usage,
                },
            )

            for msg in assembled_messages:
                role_str = str(msg.get("role", "user")).lower()
                if role_str == "system":
                    role_enum = MessageRole.SYSTEM
                elif role_str == "assistant":
                    role_enum = MessageRole.ASSISTANT
                else:
                    role_enum = MessageRole.USER

                _raw_content = msg.get("content", "")

                # [FIX-MULTIMODAL-STATE] Preserve the full multimodal payload
                # in ``ExecutionState.messages`` too — NOT just in
                # ``agent.messages``. The AgentRunner uses
                # ``initial_state.messages`` as the source of truth for each
                # LLM call: it rehydrates ``agent.messages`` from
                # ``state.messages`` at the start of every step. If we
                # flatten here, the model loses the ``image_url`` parts
                # entirely and reports that it cannot see any image, while
                # chat mode (which bypasses ExecutionState) works correctly.
                #
                # Trade-off:
                #   * Checkpoints for image turns become larger (base64 image
                #     data is serialized into the checkpoint JSON). This is
                #     bounded — checkpoints are overwritten each step, and
                #     turns with images are typically single-LLM-call runs.
                #   * If ``add_message`` type-checks content as ``str`` and
                #     rejects the multimodal list, we fall back to the
                #     flattened summary so the run still proceeds. A warning
                #     is logged so the failure is diagnosable.
                if isinstance(_raw_content, list):
                    try:
                        initial_state.add_message(
                            role=role_enum, content=_raw_content
                        )
                        logger.info(
                            "[FIX-MULTIMODAL-STATE] Preserved %d multimodal "
                            "part(s) in ExecutionState for role=%s (job=%s)",
                            len(_raw_content),
                            role_enum.value,
                            job_id,
                        )
                        continue
                    except (TypeError, ValueError, AttributeError) as state_add_err:
                        logger.warning(
                            "[FIX-MULTIMODAL-STATE] ExecutionState rejected "
                            "multimodal content for job %s: %s — falling "
                            "back to flattened summary (model will NOT "
                            "receive image parts this turn).",
                            job_id,
                            state_add_err,
                        )

                    # Fallback: flatten with a clear marker.
                    _text_fragments = [
                        str(_p.get("text", ""))
                        for _p in _raw_content
                        if isinstance(_p, dict)
                        and _p.get("type") == "text"
                        and _p.get("text")
                    ]
                    _img_count = sum(
                        1
                        for _p in _raw_content
                        if isinstance(_p, dict) and _p.get("type") == "image_url"
                    )
                    _flattened = " ".join(_text_fragments)
                    if _img_count > 0:
                        _flattened += f" [{_img_count} image(s) attached]"
                    initial_state.add_message(role=role_enum, content=_flattened)
                else:
                    initial_state.add_message(role=role_enum, content=str(_raw_content))

            agent.messages = [dict(m) for m in assembled_messages]

        # 7. Configure Runner Lifecycle with explicit total_timeout_seconds propagation
        runner_config = RunnerConfig(
            max_steps=spec.max_steps,
            step_timeout_seconds=step_timeout,
            total_timeout_seconds=request.total_timeout_seconds,
            enable_checkpointing=True,
            checkpoint_interval=1,
        )
        runner = AgentRunner(
            agent=agent,
            emitter=emitter,
            config=runner_config,
        )

        self._active_runners[run_id_str] = runner
        if job_id != run_id_str:
            self._active_runners[job_id] = runner

        # 8. Execute Autonomous Loop with Diagnostic Catching
        execution_state: Optional[ExecutionState] = None
        try:
            execution_state = await runner.run(
                task_prompt=request.prompt,
                state=initial_state,
                workspace_root=ws_root,
                agent=agent,
            )
        except asyncio.CancelledError:
            runner.cancel()
            # [F.6 FIX] Respect the state's ACTUAL terminal status
            # when it already ended before the outer cancellation
            # arrived.
            #
            # Pre-fix behavior: on any ``CancelledError``, this block
            # unconditionally returned ``RunStatus.CANCELLED`` — even
            # when the state had already transitioned to FAILED or
            # COMPLETED internally. Real-world impact
            # (job_c51fe6d34774): a run failed mid-step, the operator
            # clicked Stop a moment later, and the executor reported
            # "CANCELLED" while the state's transition_history showed
            # FAILED. The UI displayed "Cancelled" but the logs showed
            # the actual failure — an inconsistency operators had to
            # reconcile manually.
            #
            # Post-fix: check ``initial_state.is_terminal`` before
            # deciding the response status:
            #
            #   * COMPLETED → report COMPLETED (the run finished; the
            #     cancellation was too late to matter)
            #   * FAILED    → report FAILED with the original error
            #   * otherwise → report CANCELLED (standard path)
            #
            # The ordering (COMPLETED before FAILED before CANCELLED)
            # is explicit so the behavior is unambiguous.
            if initial_state.is_terminal:
                if initial_state.is_completed:
                    logger.warning(
                        "Outer cancellation arrived for run %s, but "
                        "the state was already COMPLETED. Reporting "
                        "COMPLETED.",
                        run_id_str,
                    )
                    diag = diagnostics.finalize(
                        status=RunStatus.COMPLETED,
                        failure_reason="Cancelled after completion.",
                    )
                    return RunResult(
                        run_id=run_id_str,
                        job_id=job_id,
                        status=RunStatus.COMPLETED,
                        output=initial_state.final_output,
                        deliverables=list(initial_state.deliverables),
                        total_steps=initial_state.current_step,
                        error=None,
                        error_code=None,
                        metadata={"diagnostics": diag.model_dump(mode="json")},
                        created_at=start_time,
                        completed_at=time.time(),
                        parent_run_id=parent_run_id,
                        root_run_id=root_run_id,
                        delegation_depth=delegation_depth,
                    )
                elif initial_state.is_failed:
                    err = (
                        initial_state.metadata.get("error")
                        or "Execution failed before cancellation."
                    )
                    logger.warning(
                        "Outer cancellation arrived for run %s, but "
                        "the state was already FAILED (%s). "
                        "Reporting FAILED.",
                        run_id_str,
                        err[:100],
                    )
                    diag = diagnostics.finalize(
                        status=RunStatus.FAILED,
                        failure_reason=err,
                    )
                    return RunResult(
                        run_id=run_id_str,
                        job_id=job_id,
                        status=RunStatus.FAILED,
                        output=initial_state.final_output,
                        deliverables=list(initial_state.deliverables),
                        total_steps=initial_state.current_step,
                        error=err,
                        error_code=initial_state.metadata.get(
                            "error_code", "RUNTIME_ERROR"
                        ),
                        metadata={"diagnostics": diag.model_dump(mode="json")},
                        created_at=start_time,
                        completed_at=time.time(),
                        parent_run_id=parent_run_id,
                        root_run_id=root_run_id,
                        delegation_depth=delegation_depth,
                    )

            # Standard cancellation path — the state was NOT terminal.
            logger.warning(
                "Execution cancelled for run %s (job %s)",
                run_id_str,
                job_id,
            )
            diag = diagnostics.finalize(
                status=RunStatus.CANCELLED,
                failure_reason="Cancelled by operator.",
            )
            return RunResult(
                run_id=run_id_str,
                job_id=job_id,
                status=RunStatus.CANCELLED,
                output=None,
                deliverables=[],
                total_steps=diagnostics._current_step,
                error="Execution was cancelled by operator.",
                error_code="CANCELLED_BY_OPERATOR",
                metadata={"diagnostics": diag.model_dump(mode="json")},
                created_at=start_time,
                completed_at=time.time(),
                parent_run_id=parent_run_id,
                root_run_id=root_run_id,
                delegation_depth=delegation_depth,
            )
        except BudgetExceededError as b_err:
            logger.warning("Execution halted due to budget overrun for run %s: %s", run_id_str, b_err)
            diag = diagnostics.finalize(status=RunStatus.FAILED, failure_reason=str(b_err))
            code = "TOKEN_BUDGET_EXCEEDED" if b_err.metric == "tokens" else "COST_BUDGET_EXCEEDED"
            return RunResult(
                run_id=run_id_str,
                job_id=job_id,
                status=RunStatus.FAILED,
                output=None,
                deliverables=[],
                total_steps=diagnostics._current_step,
                error=str(b_err),
                error_code=code,
                metadata={"diagnostics": diag.model_dump(mode="json")},
                created_at=start_time,
                completed_at=time.time(),
                parent_run_id=parent_run_id,
                root_run_id=root_run_id,
                delegation_depth=delegation_depth,
            )
        except Exception as exc:
            logger.error("Core execution failure for run %s (job %s): %s", run_id_str, job_id, exc, exc_info=True)
            diag = diagnostics.finalize(status=RunStatus.FAILED, failure_reason=str(exc))
            return RunResult(
                run_id=run_id_str,
                job_id=job_id,
                status=RunStatus.FAILED,
                output=None,
                deliverables=[],
                total_steps=diagnostics._current_step,
                error=str(exc),
                error_code="EXECUTION_EXCEPTION",
                metadata={"diagnostics": diag.model_dump(mode="json")},
                created_at=start_time,
                completed_at=time.time(),
                parent_run_id=parent_run_id,
                root_run_id=root_run_id,
                delegation_depth=delegation_depth,
            )
        finally:
            # [M7.2] Close the adapter's underlying HTTP client.
            #
            # Every `provider_factory.create(...)` opens a fresh
            # httpx.AsyncClient (or AsyncOpenAI) instance. Without an
            # explicit close, those connections survive until process
            # exit, accumulating one socket per run. On Linux this
            # trips "too many open files" after roughly 10k runs; on
            # Windows it triggers WinError 10048. Closing in the
            # `finally` block guarantees release regardless of exit
            # path (success, cancellation, budget-exceeded, unexpected
            # exception).
            try:
                await adapter.close()
            except Exception as close_err:
                logger.debug(
                    "Adapter close raised for run %s: %s",
                    run_id_str,
                    close_err,
                )

            self._active_runners.pop(run_id_str, None)
            self._active_runners.pop(job_id, None)
            self._job_to_run.pop(job_id, None)
            if parent_run_id and parent_run_id in self._run_children:
                self._run_children[parent_run_id].discard(run_id_str)
            self._run_parents.pop(run_id_str, None)

            if pending_listener_futures:
                try:
                    await asyncio.wait(
                        [asyncio.wrap_future(f) for f in list(pending_listener_futures)],
                        timeout=2.0,
                    )
                except Exception as drain_err:
                    logger.debug("Event drain cleanup notice for run %s: %s", run_id_str, drain_err)

        completed_time = time.time()

        if execution_state is None:
            diag = diagnostics.finalize(status=RunStatus.FAILED, failure_reason="No state produced.")
            return RunResult(
                run_id=run_id_str,
                job_id=job_id,
                status=RunStatus.FAILED,
                output=None,
                deliverables=[],
                total_steps=0,
                error="Runner exited without producing an execution state.",
                error_code="NO_STATE_PRODUCED",
                metadata={"diagnostics": diag.model_dump(mode="json")},
                created_at=start_time,
                completed_at=completed_time,
                parent_run_id=parent_run_id,
                root_run_id=root_run_id,
                delegation_depth=delegation_depth,
            )

        if execution_state.is_failed:
            err = execution_state.metadata.get("error") or "Execution failed during task execution."
            err_code = "AGENT_EXECUTION_FAILED"
            if "token budget" in err.lower():
                err_code = "TOKEN_BUDGET_EXCEEDED"
            elif "cost budget" in err.lower():
                err_code = "COST_BUDGET_EXCEEDED"

            diag = diagnostics.finalize(status=RunStatus.FAILED, failure_reason=err)
            meta = dict(execution_state.metadata)
            meta["diagnostics"] = diag.model_dump(mode="json")
            return RunResult(
                run_id=run_id_str,
                job_id=job_id,
                status=RunStatus.FAILED,
                output=execution_state.final_output,
                deliverables=list(execution_state.deliverables),
                total_steps=execution_state.current_step,
                error=err,
                error_code=err_code,
                metadata=meta,
                created_at=start_time,
                completed_at=completed_time,
                parent_run_id=parent_run_id,
                root_run_id=root_run_id,
                delegation_depth=delegation_depth,
            )

        if execution_state.is_cancelled:
            diag = diagnostics.finalize(status=RunStatus.CANCELLED, failure_reason="Cancelled by operator.")
            meta = dict(execution_state.metadata)
            meta["diagnostics"] = diag.model_dump(mode="json")
            return RunResult(
                run_id=run_id_str,
                job_id=job_id,
                status=RunStatus.CANCELLED,
                output=execution_state.final_output,
                deliverables=list(execution_state.deliverables),
                total_steps=execution_state.current_step,
                error="Execution was cancelled by operator.",
                error_code="CANCELLED_BY_OPERATOR",
                metadata=meta,
                created_at=start_time,
                completed_at=completed_time,
                parent_run_id=parent_run_id,
                root_run_id=root_run_id,
                delegation_depth=delegation_depth,
            )

        diag = diagnostics.finalize(status=RunStatus.COMPLETED)
        meta = dict(execution_state.metadata)
        meta["diagnostics"] = diag.model_dump(mode="json")

        return RunResult(
            run_id=run_id_str,
            job_id=job_id,
            status=RunStatus.COMPLETED,
            output=execution_state.final_output,
            deliverables=list(execution_state.deliverables),
            total_steps=execution_state.current_step,
            error=None,
            error_code=None,
            metadata=meta,
            created_at=start_time,
            completed_at=completed_time,
            parent_run_id=parent_run_id,
            root_run_id=root_run_id,
            delegation_depth=delegation_depth,
        )


core_executor = CoreRuntimeExecutor()

__all__ = ["CoreRuntimeExecutor", "core_executor"]
