# backend/omweb/automation/tests/unit/test_step_dispatcher.py

"""Unit tests for ``StepDispatcher``.

Covers all six Phase 4 step types plus the error paths:
  * END / TRIGGER dispatch to the no-op executor.
  * AI_TASK uses the default model when the step declares none.
  * AI_TASK prefers the step-level model override.
  * AI_TASK accepts a ``ModelSelection`` instance OR a dict.
  * AI_TASK propagates gateway errors unmodified.
  * TRANSFORM returns the configured dict verbatim.
  * CONDITION picks the first declared branch.
  * DELAY calls ``asyncio.sleep`` only when seconds > 0.
  * Unsupported step types raise ``ExecutionError``.

No real LLM or filesystem access -- everything is a fake.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest

from omweb.automation.application.workflows.step_dispatcher import (
    StepDispatcher,
    StepResult,
    _coerce_model_selection,
)
from omweb.automation.domain.automation.entity import ModelSelection
from omweb.automation.domain.execution.step_run import new_step_run
from omweb.automation.domain.workflow.step import StepType, WorkflowStep
from omweb.automation.ports.model_gateway import (
    StructuredGenerationRequest,
    StructuredGenerationResult,
)
from omweb.automation.shared.errors import ExecutionError


# ---------------------------------------------------------------------------
# Fixtures and fakes
# ---------------------------------------------------------------------------


_NOW = "2025-01-01T10:00:00Z"


class _FakeModelGateway:
    """Deterministic ``ModelGateway`` for tests.

    Records every request so assertions can inspect the model,
    system prompt, user prompt, and schema passed through.
    """

    def __init__(
        self,
        response: dict | None = None,
        input_tokens: int | None = 100,
        output_tokens: int | None = 50,
        raises: Exception | None = None,
    ) -> None:
        self._response = response if response is not None else {"answer": "42"}
        self._input_tokens = input_tokens
        self._output_tokens = output_tokens
        self._raises = raises
        self.calls: list[StructuredGenerationRequest] = []

    async def generate_structured(
        self,
        request: StructuredGenerationRequest,
    ) -> StructuredGenerationResult:
        self.calls.append(request)
        if self._raises is not None:
            raise self._raises
        return StructuredGenerationResult(
            output=self._response,
            input_tokens=self._input_tokens,
            output_tokens=self._output_tokens,
            provider_request_id="fake-req-1",
        )


def _default_model() -> ModelSelection:
    return ModelSelection(provider_id="fake-provider", model_id="fake-model")


def _step_run():
    return new_step_run(
        run_id="run-1",
        step_id="step-1",
        attempt=1,
        idempotency_key="key-1",
        now_iso=_NOW,
    )


def _dispatcher(gateway: Any | None = None) -> StepDispatcher:
    return StepDispatcher(
        model_gateway=gateway or _FakeModelGateway(),
        default_model=_default_model(),
    )


# ---------------------------------------------------------------------------
# _coerce_model_selection
# ---------------------------------------------------------------------------


class TestCoerceModelSelection:
    def test_none_returns_none(self) -> None:
        assert _coerce_model_selection(None) is None

    def test_model_selection_passthrough(self) -> None:
        original = ModelSelection(
            provider_id="p", model_id="m", connection_id="c"
        )
        assert _coerce_model_selection(original) is original

    def test_dict_converted(self) -> None:
        result = _coerce_model_selection(
            {"provider_id": "p", "model_id": "m"}
        )
        assert result is not None
        assert result.provider_id == "p"
        assert result.model_id == "m"
        assert result.connection_id is None

    def test_dict_with_connection_id(self) -> None:
        result = _coerce_model_selection(
            {"provider_id": "p", "model_id": "m", "connection_id": "c"}
        )
        assert result is not None
        assert result.connection_id == "c"

    def test_dict_missing_model_id_returns_none(self) -> None:
        assert _coerce_model_selection(
            {"provider_id": "p"}
        ) is None

    def test_dict_with_empty_strings_returns_none(self) -> None:
        assert _coerce_model_selection(
            {"provider_id": "", "model_id": "m"}
        ) is None

    def test_non_dict_non_selection_returns_none(self) -> None:
        assert _coerce_model_selection("just-a-string") is None
        assert _coerce_model_selection(123) is None


# ---------------------------------------------------------------------------
# StepDispatcher: successful paths
# ---------------------------------------------------------------------------


class TestStepDispatcherNoop:
    @pytest.mark.asyncio
    async def test_end_step_returns_noop(self) -> None:
        dispatcher = _dispatcher()
        step = WorkflowStep(id="end", type=StepType.END)

        result = await dispatcher.execute(step, _step_run(), now_iso=_NOW)

        assert isinstance(result, StepResult)
        assert result.output == {
            "step_id": "end",
            "step_type": "end",
        }
        assert result.token_usage is None
        assert result.branch is None

    @pytest.mark.asyncio
    async def test_trigger_step_returns_noop(self) -> None:
        dispatcher = _dispatcher()
        step = WorkflowStep(id="trig", type=StepType.TRIGGER)

        result = await dispatcher.execute(step, _step_run(), now_iso=_NOW)

        assert result.output["step_type"] == "trigger"


class TestStepDispatcherAiTask:
    @pytest.mark.asyncio
    async def test_invokes_gateway_and_returns_output(self) -> None:
        gateway = _FakeModelGateway(response={"answer": "42"})
        dispatcher = _dispatcher(gateway)
        step = WorkflowStep(
            id="ai",
            type=StepType.AI_TASK,
            output_schema={"type": "object"},
            settings={
                "system_prompt": "You are helpful.",
                "user_prompt": "What is the answer?",
            },
        )

        result = await dispatcher.execute(step, _step_run(), now_iso=_NOW)

        assert result.output == {"answer": "42"}
        assert result.token_usage == {
            "input_tokens": 100,
            "output_tokens": 50,
        }
        assert len(gateway.calls) == 1

        captured = gateway.calls[0]
        assert captured.model == _default_model()
        assert captured.system_prompt == "You are helpful."
        assert captured.user_prompt == "What is the answer?"

    @pytest.mark.asyncio
    async def test_step_level_model_overrides_default(self) -> None:
        gateway = _FakeModelGateway()
        dispatcher = _dispatcher(gateway)
        step = WorkflowStep(
            id="ai",
            type=StepType.AI_TASK,
            output_schema={"type": "object"},
            settings={
                "model": {
                    "provider_id": "override-p",
                    "model_id": "override-m",
                },
                "system_prompt": "sys",
                "user_prompt": "usr",
            },
        )

        await dispatcher.execute(step, _step_run(), now_iso=_NOW)

        captured = gateway.calls[0]
        assert captured.model.provider_id == "override-p"
        assert captured.model.model_id == "override-m"

    @pytest.mark.asyncio
    async def test_schema_passed_to_gateway_verbatim(self) -> None:
        """The step's output_schema is forwarded to the gateway unchanged.

        The domain validator (``WorkflowStep.__post_init__``) forbids
        AI_TASK steps without an output_schema, so the dispatcher's
        ``or {"type": "object"}`` fallback is unreachable through the
        public API. What we CAN verify is that a valid schema arrives
        at the gateway unchanged -- which is the actual contract.
        """
        schema = {
            "type": "object",
            "properties": {"answer": {"type": "integer"}},
        }
        gateway = _FakeModelGateway()
        dispatcher = _dispatcher(gateway)
        step = WorkflowStep(
            id="ai",
            type=StepType.AI_TASK,
            output_schema=schema,
            settings={"system_prompt": "s", "user_prompt": "u"},
        )

        await dispatcher.execute(step, _step_run(), now_iso=_NOW)

        assert gateway.calls[0].output_schema == schema

    @pytest.mark.asyncio
    async def test_no_usage_from_gateway_leaves_token_usage_none(
        self,
    ) -> None:
        gateway = _FakeModelGateway(
            input_tokens=None, output_tokens=None
        )
        dispatcher = _dispatcher(gateway)
        step = WorkflowStep(
            id="ai",
            type=StepType.AI_TASK,
            output_schema={"type": "object"},
            settings={"system_prompt": "s", "user_prompt": "u"},
        )

        result = await dispatcher.execute(step, _step_run(), now_iso=_NOW)

        assert result.token_usage is None

    @pytest.mark.asyncio
    async def test_gateway_error_propagates(self) -> None:
        boom = ExecutionError("upstream failed")
        gateway = _FakeModelGateway(raises=boom)
        dispatcher = _dispatcher(gateway)
        step = WorkflowStep(
            id="ai",
            type=StepType.AI_TASK,
            output_schema={"type": "object"},
            settings={"system_prompt": "s", "user_prompt": "u"},
        )

        with pytest.raises(ExecutionError, match="upstream failed"):
            await dispatcher.execute(step, _step_run(), now_iso=_NOW)


class TestStepDispatcherOtherTypes:
    @pytest.mark.asyncio
    async def test_transform_passthrough(self) -> None:
        dispatcher = _dispatcher()
        step = WorkflowStep(
            id="t",
            type=StepType.TRANSFORM,
            settings={"transform": {"key": "value"}},
        )

        result = await dispatcher.execute(step, _step_run(), now_iso=_NOW)

        assert result.output == {"key": "value"}

    @pytest.mark.asyncio
    async def test_transform_empty_when_unset(self) -> None:
        dispatcher = _dispatcher()
        step = WorkflowStep(id="t", type=StepType.TRANSFORM)

        result = await dispatcher.execute(step, _step_run(), now_iso=_NOW)

        assert result.output == {}

    @pytest.mark.asyncio
    async def test_condition_chooses_first_branch(self) -> None:
        dispatcher = _dispatcher()
        step = WorkflowStep(
            id="c",
            type=StepType.CONDITION,
            branches={"yes": "next-1", "no": "next-2"},
        )

        result = await dispatcher.execute(step, _step_run(), now_iso=_NOW)

        assert result.branch == "yes"
        assert result.output["branches"] == ["yes", "no"]

    # ``test_condition_without_branches_returns_none`` was removed:
    # ``WorkflowStep.__post_init__`` forbids CONDITION steps without
    # branches, so the executor's defensive ``branches or {}`` guard
    # is unreachable through the public API. The guard stays in the
    # dispatcher as belt-and-braces; no test exercises it.

    @pytest.mark.asyncio
    async def test_delay_zero_does_not_sleep(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sleep_mock = AsyncMock()
        monkeypatch.setattr("asyncio.sleep", sleep_mock)
        dispatcher = _dispatcher()
        step = WorkflowStep(
            id="d", type=StepType.DELAY, settings={"seconds": 0}
        )

        result = await dispatcher.execute(step, _step_run(), now_iso=_NOW)

        sleep_mock.assert_not_awaited()
        assert result.output == {"delayed_seconds": 0.0}

    @pytest.mark.asyncio
    async def test_delay_positive_sleeps(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sleep_mock = AsyncMock()
        monkeypatch.setattr("asyncio.sleep", sleep_mock)
        dispatcher = _dispatcher()
        step = WorkflowStep(
            id="d", type=StepType.DELAY, settings={"seconds": 0.5}
        )

        result = await dispatcher.execute(step, _step_run(), now_iso=_NOW)

        sleep_mock.assert_awaited_once_with(0.5)
        assert result.output == {"delayed_seconds": 0.5}


class TestStepDispatcherUnsupported:
    @pytest.mark.asyncio
    async def test_parallel_step_raises(self) -> None:
        """PARALLEL is reserved -- executing it must fail loudly."""
        dispatcher = _dispatcher()
        step = WorkflowStep(id="p", type=StepType.PARALLEL)

        with pytest.raises(ExecutionError) as exc_info:
            await dispatcher.execute(step, _step_run(), now_iso=_NOW)

        assert exc_info.value.extra["step_type"] == "parallel"
        assert exc_info.value.extra["step_id"] == "p"

    @pytest.mark.asyncio
    async def test_action_step_raises(self) -> None:
        """ACTION is reserved -- same guarantee.

        The step MUST declare a permission (domain validator), so we
        supply one. The dispatcher still has no ACTION executor, so
        execution must raise.
        """
        dispatcher = _dispatcher()
        step = WorkflowStep(
            id="a",
            type=StepType.ACTION,
            permission="test-perm",
        )

        with pytest.raises(ExecutionError):
            await dispatcher.execute(step, _step_run(), now_iso=_NOW)
