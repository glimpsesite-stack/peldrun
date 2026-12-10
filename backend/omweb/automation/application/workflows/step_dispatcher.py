# backend/omweb/automation/application/workflows/step_dispatcher.py

"""Dispatches workflow steps to type-specific executors.

Design notes
------------

1. **One executor per ``StepType``.** Simple ``dict[StepType,
   StepExecutor]`` lookup. Adding a new step type means adding one
   ``_XxxExecutor`` class and one dict entry.

2. **Phase 4 scope.** Implemented: END, TRIGGER, AI_TASK, TRANSFORM,
   CONDITION, DELAY, ACTION. APPROVAL, PARALLEL, MERGE, LOOP still
   reserved.

3. **Template substitution.** Every executor receives a
   ``context`` dict: ``{"trigger": <run.input_payload>, **step_outputs}``.
   AI_TASK substitutes ``settings.system_prompt`` and
   ``settings.user_prompt``. ACTION substitutes ``settings.payload``.
   This makes workflows actually dynamic -- a step can reference
   ``{{trigger.content}}`` or ``{{previous_step_id.field}}``.

4. **AI_TASK model resolution.** Priority: ``step.settings["model"]``
   (dict or ``ModelSelection``), then ``default_model``. Never sends
   a request with a bogus model.

5. **No retries, no timeouts, no budgets here.** Those belong to
   ``WorkflowExecutor`` with the ``WorkflowStep.retry`` policy.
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
from omweb.automation.application.workflows.template import substitute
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
    """Result of executing one step."""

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

    ``context`` is the run-level substitution context:
        {"trigger": <run.input_payload>, "<step_id>": <output>, ...}
    Executors that use templates (AI_TASK, ACTION) read from it.
    Executors that don't (END, TRIGGER, CONDITION, DELAY) ignore it.
    """

    async def execute(
        self,
        step: WorkflowStep,
        step_run: StepRun,
        *,
        now_iso: str,
        context: dict[str, Any] | None = None,
    ) -> StepResult: ...


# ---------------------------------------------------------------------------
# Model coercion helper (unchanged)
# ---------------------------------------------------------------------------


def _coerce_model_selection(raw: Any) -> ModelSelection | None:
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
    async def execute(
        self,
        step: WorkflowStep,
        step_run: StepRun,
        *,
        now_iso: str,
        context: dict[str, Any] | None = None,
    ) -> StepResult:
        return StepResult(
            output={"step_id": step.id, "step_type": step.type.value}
        )


class _AiTaskExecutor:
    """Executes AI_TASK steps -- with template substitution on prompts."""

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
        context: dict[str, Any] | None = None,
    ) -> StepResult:
        model = (
            _coerce_model_selection(step.settings.get("model"))
            or self._default_model
        )

        # Substitute {{path}} placeholders in prompt templates using
        # the run context. A step without context (e.g. test harness)
        # passes None; we treat it as an empty dict so substitution is
        # a no-op on any placeholder (leaves it visible).
        ctx = context or {}

        raw_system = step.settings.get("system_prompt", "")
        raw_user = step.settings.get("user_prompt", "")
        system_prompt = (
            substitute(raw_system, ctx)
            if isinstance(raw_system, str)
            else str(raw_system)
        )
        user_prompt = (
            substitute(raw_user, ctx)
            if isinstance(raw_user, str)
            else str(raw_user)
        )

        request = StructuredGenerationRequest(
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            output_schema=step.output_schema or {"type": "object"},
            max_output_tokens=int(
                step.settings.get("max_output_tokens", 2000)
            ),
            timeout_seconds=step.timeout_seconds,
        )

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
    async def execute(
        self,
        step: WorkflowStep,
        step_run: StepRun,
        *,
        now_iso: str,
        context: dict[str, Any] | None = None,
    ) -> StepResult:
        raw = step.settings.get("transform")
        output = dict(raw) if isinstance(raw, dict) else {}
        # Transform supports substitution so it can copy fields from
        # the trigger or prior steps (e.g. {"text": "{{trigger.content}}"}).
        if context:
            output = substitute(output, context)
        return StepResult(output=output)


class _ConditionExecutor:
    async def execute(
        self,
        step: WorkflowStep,
        step_run: StepRun,
        *,
        now_iso: str,
        context: dict[str, Any] | None = None,
    ) -> StepResult:
        branches = list((step.branches or {}).keys())
        return StepResult(
            output={"branches": branches},
            branch=branches[0] if branches else None,
        )


class _DelayExecutor:
    async def execute(
        self,
        step: WorkflowStep,
        step_run: StepRun,
        *,
        now_iso: str,
        context: dict[str, Any] | None = None,
    ) -> StepResult:
        raw_seconds = step.settings.get("seconds", 0)
        seconds = float(raw_seconds) if isinstance(
            raw_seconds, (int, float)
        ) else 0.0
        if seconds > 0:
            await asyncio.sleep(seconds)
        return StepResult(output={"delayed_seconds": seconds})


class _ActionExecutor:
    """Authorizes ACTION steps and enqueues delivery (with substitution)."""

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
        context: dict[str, Any] | None = None,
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

        # Substitute templates in the payload BEFORE handing it to
        # the broker. The broker's policies might inspect actual
        # field values (e.g. block sends to certain recipients),
        # so it must see the resolved values, not the placeholders.
        if context:
            payload = substitute(payload, context)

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

        # Resolve the support case this run belongs to (when any).
        # ``dispatch_inbound_event`` writes ``case_id`` onto the
        # trigger payload when the event matched a support
        # subscription, so the action node can attach its
        # outbound message to the same case timeline. Missing
        # case_id is legitimate (an automation without support
        # integration) -- enqueue_delivery accepts a run-only
        # delivery in that case.
        _case_id: str | None = None
        if context:
            _trigger = context.get("trigger")
            if isinstance(_trigger, dict):
                _raw_case_id = _trigger.get("case_id")
                if (
                    isinstance(_raw_case_id, str)
                    and _raw_case_id.strip()
                ):
                    _case_id = _raw_case_id.strip()

        item = await enqueue_delivery(
            run_id=step_run.run_id,
            case_id=_case_id,
            connection_id=connection_id,
            channel_kind=channel_kind,
            payload=payload,
            idempotency_key=idempotency_key,
            delivery_port=self._delivery_port,
            now_iso=now_iso,
            # The mirror creates a CaseMessage(OUTBOUND) so the
            # operator sees what the agent sent. When _case_id
            # is None, no mirror is created (safe).
            create_case_message=True,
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
    """Dispatches steps to executors by ``StepType``."""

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
        context: dict[str, Any] | None = None,
    ) -> StepResult:
        executor = self._executors.get(step.type)
        if executor is None:
            raise ExecutionError(
                f"No executor registered for step type "
                f"'{step.type.value}'. Reserved for a later phase.",
                extra={
                    "step_id": step.id,
                    "step_type": step.type.value,
                },
            )
        return await executor.execute(
            step, step_run, now_iso=now_iso, context=context
        )


__all__ = ["StepDispatcher", "StepExecutor", "StepResult"]
