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
from omweb.automation.application.delivery.enqueue import (
    enqueue_delivery,
)
from omweb.automation.ports.delivery import DeliveryPort
from omweb.automation.ports.model_gateway import (
    ModelGateway,
    StructuredGenerationRequest,
)
from omweb.automation.ports.policy import (
    ActionRequest,
    PolicyBrokerPort,
)
from omweb.automation.shared.errors import ExecutionError
from omweb.automation.shared.signals import (
    RunPausedForApproval,
)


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


class _ActionExecutor:
    """Authorizes ACTION steps and, when configured, enqueues delivery.

    Phase 10 scope:

      * ``allow``:
          - when the step declares ``connection_id`` and
            ``channel_kind`` in its settings AND a
            ``DeliveryPort`` was injected -> the step enqueues
            an outbox item representing the actual side effect.
            The outbox worker will deliver it asynchronously.
          - otherwise (Phase 9 fallback) -> the step succeeds
            with the decision recorded but no side effect is
            dispatched. Backward-compatible with existing
            Phase 9 tests.

      * ``deny``:
          - raises ``ExecutionError(code="action_denied")``;
            the executor fails the run.

      * ``require_approval``:
          - raises ``RunPausedForApproval`` -- the executor
            transitions the run to ``WAITING_APPROVAL`` (NOT
            FAILED). The approval UI drives the resume.

    The outbox idempotency key is ``f"{run_id}:{step_id}"``.
    Re-running the same step (after approval, after a crash, or
    after any retry) reuses the same key, so the outbox's own
    idempotency contract guarantees exactly one delivery per
    ``(run, step)`` pair.
    """

    def __init__(
        self,
        broker: PolicyBrokerPort,
        automation_id: str,
        project_id: str | None,
        delivery_port: DeliveryPort | None = None,
    ) -> None:
        if not automation_id:
            raise ValueError(
                "automation_id is required for the action executor."
            )
        self._broker = broker
        self._automation_id = automation_id
        self._project_id = project_id
        self._delivery_port = delivery_port

    async def execute(
        self,
        step: WorkflowStep,
        step_run: StepRun,
        *,
        now_iso: str,
    ) -> StepResult:
        settings = step.settings or {}
        action_type = settings.get("action_type") or step.permission
        if not isinstance(action_type, str) or not action_type.strip():
            raise ExecutionError(
                f"ACTION step {step.id!r} must declare an "
                f"action_type in settings or a permission.",
                extra={
                    "step_id": step.id,
                    "step_type": "action",
                },
            )
        action_type = action_type.strip()

        action_ref = settings.get("action_ref")
        if not isinstance(action_ref, str):
            action_ref = None
        raw_payload = settings.get("payload")
        payload = (
            dict(raw_payload)
            if isinstance(raw_payload, dict)
            else {}
        )

        raw_connection_id = settings.get("connection_id")
        connection_id: str | None = (
            raw_connection_id.strip()
            if isinstance(raw_connection_id, str)
            and raw_connection_id.strip()
            else None
        )
        raw_channel_kind = settings.get("channel_kind")
        channel_kind: str | None = (
            raw_channel_kind.strip()
            if isinstance(raw_channel_kind, str)
            and raw_channel_kind.strip()
            else None
        )

        request = ActionRequest(
            run_id=step_run.run_id,
            automation_id=self._automation_id,
            project_id=self._project_id,
            action_type=action_type,
            action_ref=action_ref,
            payload=payload,
        )
        decision = await self._broker.authorize_action(
            request, now_iso=now_iso
        )

        if decision.is_allow:
            return await self._handle_allow(
                step=step,
                step_run=step_run,
                action_type=action_type,
                connection_id=connection_id,
                channel_kind=channel_kind,
                payload=payload,
                decision_id=decision.decision_id,
                reason_code=decision.reason_code,
                now_iso=now_iso,
            )

        if decision.requires_approval:
            raise RunPausedForApproval(
                approval_id=decision.approval_id or "",
                decision_id=decision.decision_id,
                action_type=action_type,
                step_id=step.id,
            )

        raise ExecutionError(
            f"Action {action_type!r} denied by policy "
            f"({decision.reason_code}).",
            extra={
                "code": "action_denied",
                "step_id": step.id,
                "action_type": action_type,
                "decision_id": decision.decision_id,
                "reason_code": decision.reason_code,
            },
        )

    async def _handle_allow(
        self,
        *,
        step: WorkflowStep,
        step_run: StepRun,
        action_type: str,
        connection_id: str | None,
        channel_kind: str | None,
        payload: dict,
        decision_id: str,
        reason_code: str,
        now_iso: str,
    ) -> StepResult:
        output_base = {
            "step_id": step.id,
            "step_type": "action",
            "action_type": action_type,
            "decision": "allow",
            "decision_id": decision_id,
            "reason_code": reason_code,
        }

        if (
            connection_id is None
            or channel_kind is None
            or self._delivery_port is None
        ):
            return StepResult(output=output_base)

        idempotency_key = f"{step_run.run_id}:{step.id}"
        item = await enqueue_delivery(
            run_id=step_run.run_id,
            connection_id=connection_id,
            channel_kind=channel_kind,
            payload=payload,
            idempotency_key=idempotency_key,
            delivery_port=self._delivery_port,
            now_iso=now_iso,
        )
        return StepResult(
            output={
                **output_base,
                "outbox_item_id": item.id,
                "outbox_status": item.status,
                "connection_id": connection_id,
                "channel_kind": channel_kind,
            }
        )


class StepDispatcher:
    """Dispatches steps to executors by ``StepType``.

    Constructed once per run (or once per workflow version) and
    reused across the steps of that run. The dispatcher itself is
    stateless -- all mutable state lives on ``Run`` / ``StepRun``
    and is managed by ``WorkflowExecutor``.

    Optional ``policy_broker``: when provided together with
    ``automation_id``, the dispatcher registers an ACTION
    executor. When either is missing, ACTION remains unsupported
    and raises ``ExecutionError`` exactly as in earlier phases
    (guaranteed backward compatibility with existing tests).
    """

    def __init__(
        self,
        model_gateway: ModelGateway,
        default_model: ModelSelection,
        policy_broker: PolicyBrokerPort | None = None,
        *,
        automation_id: str | None = None,
        project_id: str | None = None,
        delivery_port: DeliveryPort | None = None,
    ) -> None:
        noop = _NoopExecutor()
        self._executors: dict[StepType, StepExecutor] = {
            StepType.END: noop,
            StepType.TRIGGER: noop,
            StepType.AI_TASK: _AiTaskExecutor(model_gateway, default_model),
            StepType.TRANSFORM: _TransformExecutor(),
            StepType.CONDITION: _ConditionExecutor(),
            StepType.DELAY: _DelayExecutor(),
            # ACTION registered only when the broker is wired.
            # APPROVAL, PARALLEL, MERGE, LOOP still reserved.
        }
        if policy_broker is not None and automation_id:
            self._executors[StepType.ACTION] = _ActionExecutor(
                broker=policy_broker,
                automation_id=automation_id,
                project_id=project_id,
                delivery_port=delivery_port,
            )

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
