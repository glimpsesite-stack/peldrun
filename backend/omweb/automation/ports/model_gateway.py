# backend/omweb/automation/ports/model_gateway.py

"""Protocol for invoking LLMs from automation workflows.

This port wraps PELDRUN's existing LLM infrastructure (``peldrun.llm``)
behind a stable contract that automation code depends on. Automation
NEVER constructs a provider or dispatcher directly -- it goes through
this port. That way:

  * Automation does not import chat or agent lifecycle code.
  * Provider resolution, model vault parsing, and capability
    discovery stay owned by ``peldrun.llm`` (see plan §18).
  * Tests can substitute a ``FakeModelGateway`` without touching
    ``peldrun.llm`` at all.

Design notes
------------

1. **Reuse ``ModelSelection`` from the domain.**

   The domain already defines ``ModelSelection`` as a frozen
   dataclass in ``domain/automation/entity.py``. We import and
   re-export it here rather than declaring a second class with the
   same shape. Two value objects with identical fields would force
   every caller to convert between them, and would break the "domain
   owns the value objects" rule. The automation's default model and
   the gateway's request model are the SAME concept.

2. **Structured output is mandatory.**

   The domain requires every ``AI_TASK`` step to declare
   ``output_schema`` (see ``WorkflowStep.__post_init__``). So the
   gateway only exposes ``generate_structured`` -- there is no
   unstructured ``generate`` variant. If a future step needs free
   text, that step declares ``{"type": "string"}`` as its schema;
   the gateway still returns a dict (``{"value": "..."}``) so the
   contract stays uniform.

3. **Usage is returned, not written.**

   The gateway does NOT touch the database. It returns
   ``input_tokens`` / ``output_tokens`` and the caller
   (``StepDispatcher``, then ``WorkflowExecutor``) persists them on
   the ``StepRun`` row. Token accounting is an application concern,
   not a gateway concern.

4. **No retries, no backoff, no caching here.**

   Those belong to the step executor and the surrounding retry
   policy declared on ``WorkflowStep.retry``. The gateway is a thin
   shim: one call, one result, one error.

5. **Timeouts are enforced by the caller, not asserted here.**

   ``timeout_seconds`` in the request is a hint that the adapter
   passes down to the underlying provider. The gateway implementation
   is not required to raise if the provider ignores it -- that is
   the provider's contract, documented in ``peldrun.llm``.

No external imports from ``omweb``/``peldrun`` adapters are allowed
here beyond the domain value object. This keeps the port hexagonal.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from omweb.automation.domain.automation.entity import ModelSelection


# ---------------------------------------------------------------------------
# Request / Response
# ---------------------------------------------------------------------------


class StructuredGenerationRequest(BaseModel):
    """A single structured-output generation request.

    Attributes:
        model: Which provider/model to invoke. Reuses the domain
            ``ModelSelection`` so there is one source of truth.
        system_prompt: System-level instruction for the model.
        user_prompt: User-level message (the resolved step input).
        output_schema: JSON Schema the model output MUST validate
            against. Callers should not pass ``{}`` -- use a
            meaningful schema so structured validation is real.
        max_output_tokens: Hard cap on output tokens. Defaults to
            2000, matching the plan's initial budget.
        timeout_seconds: Wall-clock timeout hint for the provider.
            Defaults to 60, matching ``WorkflowStep.timeout_seconds``.
    """

    model_config = ConfigDict(
        frozen=True,
        arbitrary_types_allowed=True,
        # ``arbitrary_types_allowed`` lets us embed the domain
        # ``ModelSelection`` (a frozen dataclass, not a Pydantic
        # model) as a field without wrapping it. This preserves the
        # domain value object as-is through the port boundary.
    )

    model: ModelSelection
    system_prompt: str
    user_prompt: str
    output_schema: dict[str, Any]
    max_output_tokens: int = Field(default=2000, gt=0)
    timeout_seconds: int = Field(default=60, gt=0)


class StructuredGenerationResult(BaseModel):
    """The result of one structured generation.

    Attributes:
        output: The parsed, schema-validated model output.
        input_tokens: Optional input-token count reported by the
            provider. ``None`` when the provider does not report
            usage (some local providers).
        output_tokens: Optional output-token count.
        provider_request_id: Optional opaque ID from the provider,
            useful for audit and cross-referencing provider logs.
    """

    model_config = ConfigDict(frozen=True)

    output: dict[str, Any]
    input_tokens: int | None = None
    output_tokens: int | None = None
    provider_request_id: str | None = None


# ---------------------------------------------------------------------------
# Port
# ---------------------------------------------------------------------------


@runtime_checkable
class ModelGateway(Protocol):
    """Port for LLM invocation.

    Implementations must be safe to call concurrently from multiple
    workers. They must NOT mutate the request. They must translate
    provider-specific errors into ``DependencyUnavailableError`` (for
    connectivity/timeout) or ``ExecutionError`` (for schema/parse
    failures) so the executor's error handling stays uniform.
    """

    async def generate_structured(
        self,
        request: StructuredGenerationRequest,
    ) -> StructuredGenerationResult:
        """Invoke the model and return a schema-validated result.

        Raises:
            DependencyUnavailableError: provider unreachable or
                returned a transient error.
            ExecutionError: provider returned a response that does
                not match ``request.output_schema`` after parsing.
        """
        ...


__all__ = [
    "ModelGateway",
    "ModelSelection",
    "StructuredGenerationRequest",
    "StructuredGenerationResult",
]
