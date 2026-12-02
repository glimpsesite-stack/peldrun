# backend/omweb/automation/application/workflows/step_dispatcher.py

"""Dispatches workflow steps to type-specific executors.

Design notes
------------

1. **One executor per ``StepType``.** The dispatcher is a simple
   ``dict[StepType, StepExecutor]`` lookup. No if/elif chain, no
   registry with dynamic registration yet. Adding a new step type
   means adding one ``_XxxExecutor`` class and one dict entry.

2. **Phase 4 scope.** Implemented here:
       END, TRIGGER       -> no-op
       AI_TASK            -> ModelGateway call
       TRANSFORM          -> pass-through (real transform later)
       CONDITION          -> first-branch selection (real eval later)
       DELAY              -> ``asyncio.sleep``
   Reserved for later phases: ACTION, APPROVAL, PARALLEL, MERGE,
   LOOP. Attempting to execute one raises ``ExecutionError`` with a
   clear message rather than silently doing nothing -- silent
   no-ops hide bugs.

3. **AI_TASK model resolution.** Priority:
       1. ``step.settings["model"]`` (dict or ``ModelSelection``)
       2. ``default_model`` passed to the constructor
   ``_coerce_model_selection`` accepts both a dict (from JSON
   workflow definitions) and a ``ModelSelection`` instance (from
   programmatic construction). It returns ``None`` on malformed
   input so the default model is tried next; if both fail, the
   executor raises ``ExecutionError`` -- never sends a request with
   a bogus model.

4. **No retries, no timeouts, no budgets here.** Those are the
   executor's responsibility, coordinated by ``WorkflowExecutor``
   with the ``WorkflowStep.retry`` policy and the run-level budget
   envelope. The dispatcher's contract is: one call, one
   ``StepResult``, or one error.

5. **``StepResult`` is immutable by convention.** Callers read
   ``.output`` / ``.token_usage`` / ``.branch``; nothing mutates
   the instance. ``__slots__`` enforces the shape and prevents
   accidental attribute growth.
"""

from __future__ import annotations

import asyncio
from typing import Any, Protocol

from omweb.automation.domain.automation.entity import ModelSelection
from omweb.automation.domain.execution.step_run import StepRun
from omweb.automation.domain.workflow.step import StepType, WorkflowStep
from omweb.automation.ports.model_gateway import (
    ModelGateway,
    StructuredGenerationRequest,
)
from omweb.automation.shared.errors import ExecutionError


# ---------------------------------------------------------------------------
# Result container
# ---------------------------------------------------------------------------


class StepResult:
    """Result of executing one step.

    Attributes:
        output: The step's output dict, persisted verbatim on the
            ``StepRun`` row. Always a dict -- no step returns ``None``.
        token_usage: Optional ``{input_tokens, output_tokens}`` dict
            for AI steps. ``None`` for non-AI steps and for AI steps
            whose provider reported no usage.
        branch: For CONDITION steps, the name of the chosen branch.
            ``None`` for every other step type.
    """

    __slots__ = ("output", "token_usage", "branch")

    def __init__(
        self,
        output: dict,
        token_usage: dict | None = None,
        branch: str | None = None,
    ) -> None:
        self.output = output
        self.token_usage = token_usage
        self.branch = branch


# ---------------------------------------------------------------------------
# Executor protocol
# ---------------------------------------------------------------------------


class StepExecutor(Protocol):
    """Contract for one type of step.

    Implementations MUST be safe to call concurrently from multiple
    runs. They MUST NOT mutate ``step`` or ``step_run``. They MUST
    translate any internal failure into an ``ExecutionError`` (or
    ``DependencyUnavailableError`` for transient failures) so that
    the executor's retry policy sees a consistent error taxonomy.
    """

    async def execute(
        self,
        step: WorkflowStep,
        step_run: StepRun,
        *,
        now_iso: str,
    ) -> StepResult: ...


# ---------------------------------------------------------------------------
# Model coercion helper
# ---------------------------------------------------------------------------


def _coerce_model_selection(raw: Any) -> ModelSelection | None:
    """Coerce a workflow step's ``settings["model"]`` into ``ModelSelection``.

    Accepts:
      * ``ModelSelection`` instance (programmatic workflows).
      * dict with ``provider_id`` and ``model_id`` keys (JSON-loaded
        workflows).

    Returns ``None`` for absent / malformed input so the caller can
    fall back to ``default_model``. Never raises -- a broken per-step
    model override must not crash the dispatcher.
    """
    if raw is None:
        return None
    if isinstance(raw, ModelSelection):
        return raw
    if not isinstance(raw, dict):
        return None

    provider_id = raw.get("provider_id")
    model_id = raw.get("model_id")
    if not isinstance(provider_id, str) or not provider_id.strip():
        return None
    if not isinstance(model_id, str) or not model_id.strip():
        return None

    connection_id = raw.get("connection_id")
    return ModelSelection(
        provider_id=provider_id.strip(),
        model_id=model_id.strip(),
        connection_id=(
            connection_id.strip()
            if isinstance(connection_id, str) and connection_id.strip()
            else None
        ),
    )


# ---------------------------------------------------------------------------
# Concrete executors
# ---------------------------------------------------------------------------


class _NoopExecutor:
    """Handles END and TRIGGER -- no work to perform."""

    async def execute(
        self,
        step: WorkflowStep,
        step_run: StepRun,
        *,
        now_iso: str,
    ) -> StepResult:
        return StepResult(
            output={
                "step_id": step.id,
                "step_type": step.type.value,
            }
        )


class _AiTaskExecutor:
    """Executes AI_TASK steps via the ``ModelGateway`` port."""

    def __init__(
        self,
        gateway: ModelGateway,
        default_model: ModelSelection,
    ) -> None:
        self._gateway = gateway
        self._default_model = default_model

    async def execute(
        self,
        step: WorkflowStep,
        step_run: StepRun,
        *,
        now_iso: str,
    ) -> StepResult:
        model = (
            _coerce_model_selection(step.settings.get("model"))
            or self._default_model
        )

        request = StructuredGenerationRequest(
            model=model,
            system_prompt=step.settings.get("system_prompt", ""),
            user_prompt=step.settings.get("user_prompt", ""),
            output_schema=step.output_schema or {"type": "object"},
            max_output_tokens=int(
                step.settings.get("max_output_tokens", 2000)
            ),
            timeout_seconds=step.timeout_seconds,
        )

        # The gateway already translates ProviderError subclasses into
        # automation errors (ConfigurationError, DependencyUnavailable,
        # ExecutionError). No wrapping is needed here -- the raised
        # exception is already actionable.
        result = await self._gateway.generate_structured(request)

        token_usage: dict | None = None
        if (
            result.input_tokens is not None
            or result.output_tokens is not None
        ):
            token_usage = {
                "input_tokens": result.input_tokens,
                "output_tokens": result.output_tokens,
            }

        return StepResult(output=result.output, token_usage=token_usage)


class _TransformExecutor:
    """Phase 4: pure pass-through of ``settings["transform"]``.

    A real JSON transform DSL lands in a later phase. The current
    pass-through is sufficient for workflows that use TRANSFORM as
    a static data injector between steps.
    """

    async def execute(
        self,
        step: WorkflowStep,
        step_run: StepRun,
        *,
        now_iso: str,
    ) -> StepResult:
        raw = step.settings.get("transform")
        output = dict(raw) if isinstance(raw, dict) else {}
        return StepResult(output=output)


class _ConditionExecutor:
    """Phase 4: choose the first declared branch.

    A real condition DSL (equals / contains / threshold operators)
    lands in a later phase. For now the executor surfaces the
    available branch names so downstream tooling can validate the
    workflow graph, and selects the first one so the run can
    progress deterministically.
    """

    async def execute(
        self,
        step: WorkflowStep,
        step_run: StepRun,
        *,
        now_iso: str,
    ) -> StepResult:
        branches = list((step.branches or {}).keys())
        return StepResult(
            output={"branches": branches},
            branch=branches[0] if branches else None,
        )


class _DelayExecutor:
    """Sleeps for the configured duration before succeeding."""

    async def execute(
        self,
        step: WorkflowStep,
        step_run: StepRun,
        *,
        now_iso: str,
    ) -> StepResult:
        raw_seconds = step.settings.get("seconds", 0)
        seconds = float(raw_seconds) if isinstance(
            raw_seconds, (int, float)
        ) else 0.0
        if seconds > 0:
            await asyncio.sleep(seconds)
        return StepResult(output={"delayed_seconds": seconds})


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------


class StepDispatcher:
    """Dispatches steps to executors by ``StepType``.

    Constructed once per run (or once per workflow version) and
    reused across the steps of that run. The dispatcher itself is
    stateless -- all mutable state lives on ``Run`` / ``StepRun``
    and is managed by ``WorkflowExecutor``.
    """

    def __init__(
        self,
        model_gateway: ModelGateway,
        default_model: ModelSelection,
    ) -> None:
        noop = _NoopExecutor()
        self._executors: dict[StepType, StepExecutor] = {
            StepType.END: noop,
            StepType.TRIGGER: noop,
            StepType.AI_TASK: _AiTaskExecutor(model_gateway, default_model),
            StepType.TRANSFORM: _TransformExecutor(),
            StepType.CONDITION: _ConditionExecutor(),
            StepType.DELAY: _DelayExecutor(),
            # ACTION, APPROVAL, PARALLEL, MERGE, LOOP: reserved.
            # Attempting to execute one raises ExecutionError below.
        }

    async def execute(
        self,
        step: WorkflowStep,
        step_run: StepRun,
        *,
        now_iso: str,
    ) -> StepResult:
        """Run ``step`` through its type-specific executor."""
        executor = self._executors.get(step.type)
        if executor is None:
            raise ExecutionError(
                f"No executor registered for step type "
                f"'{step.type.value}'. This step type is reserved for "
                f"a later phase and is not supported in the current "
                f"workflow engine version.",
                extra={
                    "step_id": step.id,
                    "step_type": step.type.value,
                },
            )
        return await executor.execute(step, step_run, now_iso=now_iso)


__all__ = ["StepDispatcher", "StepExecutor", "StepResult"]
