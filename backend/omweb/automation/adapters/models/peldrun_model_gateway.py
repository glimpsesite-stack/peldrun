# backend/omweb/automation/adapters/models/peldrun_model_gateway.py

"""Adapter: bridges Automation to the peldrun.llm infrastructure.

Implements the ``ModelGateway`` port by delegating to PELDRUN's
existing ``provider_factory``. Three responsibilities, nothing else:

  1. Resolve ``ModelSelection`` to a live ``ConnectionContext``
     (delegated to ``VaultResolver``).
  2. Build an ``LLMRequest``, invoke the adapter, close it.
  3. Parse the JSON output and translate provider errors into
     the automation error taxonomy.

Design notes
------------

1. **No caching.** Adapter created and closed per call. Mirrors the
   factory's own no-caching policy (see ``factory.py`` invariant 2).
   Long-running workflows pay a small setup cost per AI step, which
   is negligible compared to inference time.

2. **No retry, no backoff, no circuit breaker.**

   Those belong to the step executor and the surrounding retry
   policy declared on ``WorkflowStep.retry``. This adapter is a thin
   shim: one call, one result, one error. Retrying here would
   double-count retries and confuse the executor's state machine.

3. **Structured output: response_format + prompt fallback.**

   V1 adapters (``openai_native``, ``anthropic``, ``google_genai``)
   honour ``LLMRequest.response_format`` directly. Legacy adapters
   (``openai_compat``, ``lmstudio``, ``ollama``) accept it via the
   bridge but the underlying ``AsyncLLMClient`` silently drops it
   (see ``request.py`` notes and ``_LegacyAdapterBridge``).

   To work with both, the system prompt is ALWAYS augmented with
   a JSON-schema instruction and the response is parsed defensively
   (``json.loads`` -> markdown fence fallback). The tradeoff is a
   few extra prompt tokens; the benefit is deterministic structured
   output across every provider, including custom OpenAI-compatible
   endpoints that were never wired to ``response_format``.

4. **Error translation must respect the class hierarchy.**

   ``ProviderPermissionError`` subclasses ``ProviderAuthError``,
   ``ProviderConnectionError`` subclasses ``ProviderUnavailableError``,
   and ``ProviderContextLengthError`` subclasses
   ``ProviderInvalidRequestError``. ``except`` clauses are therefore
   ordered most-specific-first. ``ProviderQuotaExceededError`` is
   NOT a subclass of ``ProviderRateLimitError`` -- both are direct
   subclasses of ``ProviderError`` -- so the quota check can live
   anywhere before the generic ``ProviderError`` clause.

5. **Cancellation propagates unwrapped.**

   ``asyncio.CancelledError`` is a ``BaseException`` in Python 3.8+,
   so ``except Exception`` does not catch it. But some SDKs raise
   ``concurrent.futures.CancelledError`` (an ``Exception``) when a
   request is aborted. The ``is_cancellation`` helper covers both.
   A user Stop button MUST NOT be reported as a provider failure.

6. **Token usage is passed through honestly.**

   ``None`` remains ``None``. The provider may legitimately omit
   ``usage`` (many local engines do). Fabricating zeros would
   corrupt the accounting ledger and cause budget reconciliation
   to drift.

7. **``adapter.close()`` in ``finally``.**

   Every ``provider_factory.create`` call is paired with a
   ``close()`` in ``finally``. Missing this leaks the underlying
   ``httpx`` client between steps.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from peldrun.llm.errors import (
    ProviderAuthError,
    ProviderContextLengthError,
    ProviderDisabledError,
    ProviderError,
    ProviderInvalidRequestError,
    ProviderNotRegisteredError,
    ProviderQuotaExceededError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    is_cancellation,
)
from peldrun.llm.providers import provider_factory
from peldrun.llm.request import (
    GenerationConfig,
    LLMRequest,
    ReasoningConfig,
    ResponseFormat,
)

from omweb.automation.adapters.models.vault_resolver import VaultResolver
from omweb.automation.ports.model_gateway import (
    ModelGateway,
    StructuredGenerationRequest,
    StructuredGenerationResult,
)
from omweb.automation.shared.errors import (
    ConfigurationError,
    DependencyUnavailableError,
    ExecutionError,
)
from omweb.automation.shared.security.untrusted import (
    with_security_preamble,
)

logger = logging.getLogger("omweb.automation.model_gateway")


#: Matches a ```json ... ``` or ``` ... ``` fenced block, capturing the
#: inner text. ``re.DOTALL`` so multi-line JSON is captured intact.
_JSON_FENCE_RE = re.compile(
    r"```(?:json)?\s*\n?(.*?)\n?```", re.DOTALL
)


class PeldrunModelGateway:
    """``ModelGateway`` backed by ``peldrun.llm``."""

    def __init__(self, vault_resolver: VaultResolver) -> None:
        self._vault = vault_resolver

    # ------------------------------------------------------------------
    # ModelGateway implementation
    # ------------------------------------------------------------------

    async def generate_structured(
        self,
        request: StructuredGenerationRequest,
    ) -> StructuredGenerationResult:
        """Invoke the model and return a parsed JSON object.

        See ``ModelGateway.generate_structured`` for the contract.
        """
        connection = await self._vault.resolve(request.model)

        system_prompt = self._augment_system_prompt(
            request.system_prompt, request.output_schema
        )

        llm_request = LLMRequest(
            provider_id=request.model.provider_id,
            model_id=request.model.model_id,
            connection_id=request.model.connection_id,
            messages=[{"role": "user", "content": request.user_prompt}],
            system_prompt=system_prompt,
            generation=GenerationConfig(
                max_output_tokens=request.max_output_tokens,
            ),
            reasoning=ReasoningConfig(enabled=False),
            response_format=ResponseFormat(
                kind="json_schema",
                schema=request.output_schema,
                name="response",
                strict=False,
            ),
            connection=connection,
        )

        adapter = self._create_adapter(request, connection)

        try:
            response = await adapter.generate(llm_request)
        except ProviderError as exc:
            raise self._translate_provider_error(exc, request) from exc
        except Exception as exc:
            if is_cancellation(exc):
                raise
            raise ExecutionError(
                f"Model invocation failed: {exc}",
                extra={
                    "provider_id": request.model.provider_id,
                    "model_id": request.model.model_id,
                    "exception_type": type(exc).__name__,
                },
            ) from exc
        finally:
            try:
                await adapter.close()
            except Exception:
                # Close failures are never actionable -- they mean the
                # underlying client was already released or in a bad
                # state. Swallow and move on.
                pass

        parsed = self._parse_json_response(response)

        return StructuredGenerationResult(
            output=parsed,
            input_tokens=self._read_usage(response, "input_tokens"),
            output_tokens=self._read_usage(response, "output_tokens"),
            provider_request_id=self._read_request_id(response),
        )

    # ------------------------------------------------------------------
    # Adapter construction
    # ------------------------------------------------------------------

    def _create_adapter(
        self,
        request: StructuredGenerationRequest,
        connection: Any,
    ) -> Any:
        """Create the live ``ProviderAdapter`` via the factory.

        Factory-level errors (unknown / disabled provider) are mapped
        to ``ConfigurationError`` because they are permanent
        configuration problems, not transient failures -- retrying
        without operator intervention will never succeed.
        """
        try:
            return provider_factory.create(
                request.model.provider_id, connection
            )
        except (ProviderNotRegisteredError, ProviderDisabledError) as exc:
            raise ConfigurationError(
                f"Provider '{request.model.provider_id}' is not "
                f"available: {exc.message}",
                extra={
                    "provider_id": request.model.provider_id,
                    "model_id": request.model.model_id,
                    "provider_code": exc.code,
                },
            ) from exc
        except ProviderError as exc:
            raise ConfigurationError(
                f"Could not create adapter for provider "
                f"'{request.model.provider_id}': {exc.message}",
                extra={
                    "provider_id": request.model.provider_id,
                    "provider_code": exc.code,
                },
            ) from exc

    # ------------------------------------------------------------------
    # Error translation
    # ------------------------------------------------------------------

    def _translate_provider_error(
        self,
        exc: ProviderError,
        request: StructuredGenerationRequest,
    ) -> Exception:
        """Map a ``ProviderError`` into an automation error.

        Returns the exception instead of raising so the caller can
        use ``raise ... from exc`` for a clean traceback chain.
        """
        provider = request.model.provider_id
        model = request.model.model_id

        # Auth / permission (401, 403) -- permanent.
        if isinstance(exc, ProviderAuthError):
            return ConfigurationError(
                f"Authentication failed for provider '{provider}': "
                f"{exc.message}",
                extra={
                    "provider_id": provider,
                    "model_id": model,
                    "provider_code": exc.code,
                },
            )

        # Quota (permanent, distinct from rate limit).
        if isinstance(exc, ProviderQuotaExceededError):
            return ConfigurationError(
                f"Quota exhausted for provider '{provider}': {exc.message}",
                extra={
                    "provider_id": provider,
                    "model_id": model,
                    "provider_code": exc.code,
                },
            )

        # Rate limit (retryable).
        if isinstance(exc, ProviderRateLimitError):
            return DependencyUnavailableError(
                f"Rate limited by provider '{provider}': {exc.message}",
                extra={
                    "provider_id": provider,
                    "model_id": model,
                    "provider_code": exc.code,
                    "retry_after_seconds": getattr(
                        exc, "retry_after_seconds", None
                    ),
                },
            )

        # Timeout (retryable).
        if isinstance(exc, ProviderTimeoutError):
            return DependencyUnavailableError(
                f"Provider '{provider}' timed out: {exc.message}",
                extra={
                    "provider_id": provider,
                    "model_id": model,
                    "provider_code": exc.code,
                    "phase": getattr(exc, "phase", None),
                },
            )

        # Unavailable / connection failure (retryable).
        if isinstance(exc, ProviderUnavailableError):
            return DependencyUnavailableError(
                f"Provider '{provider}' unavailable: {exc.message}",
                extra={
                    "provider_id": provider,
                    "model_id": model,
                    "provider_code": exc.code,
                    "status_code": exc.status_code,
                },
            )

        # Context length exceeded -- fail fast, no retry.
        if isinstance(exc, ProviderContextLengthError):
            return ExecutionError(
                f"Context length exceeded for provider '{provider}': "
                f"{exc.message}",
                extra={
                    "provider_id": provider,
                    "model_id": model,
                    "provider_code": exc.code,
                    "actual_tokens": getattr(exc, "actual_tokens", None),
                    "max_tokens": getattr(exc, "max_tokens", None),
                },
            )

        # Any other invalid-request condition -- fail fast.
        if isinstance(exc, ProviderInvalidRequestError):
            return ExecutionError(
                f"Provider '{provider}' rejected the request: "
                f"{exc.message}",
                extra={
                    "provider_id": provider,
                    "model_id": model,
                    "provider_code": exc.code,
                    "status_code": exc.status_code,
                },
            )

        # Generic ProviderError catch-all (parse failures, content
        # policy, unsupported features, ...). All treated as
        # fail-fast -- a retry would produce the same failure.
        return ExecutionError(
            f"Provider '{provider}' failed: {exc.message}",
            extra={
                "provider_id": provider,
                "model_id": model,
                "provider_code": exc.code,
                "status_code": exc.status_code,
            },
        )

    # ------------------------------------------------------------------
    # Prompt augmentation
    # ------------------------------------------------------------------

    @staticmethod
    def _augment_system_prompt(base: str, schema: dict) -> str:
        """Append the security preamble + JSON-schema instruction.

        Two augmentations, applied in this order:

          1. Security preamble (``UNTRUSTED_CONTENT_INSTRUCTION``)
             from ``shared.security.untrusted``. Applied to every
             call so the model knows that anything inside
             ``<untrusted_content>`` tags must be treated as
             data, not instructions. This is the same preamble
             the agent adapter applies -- consistency across the
             two LLM entry points is deliberate.
          2. JSON-schema instruction (existing behaviour) so
             providers that drop ``response_format`` still
             produce structured output.

        Idempotency: the preamble helper skips when it is
        already present; the schema instruction is appended
        verbatim (callers rarely pre-augment, and doing so
        would be a bug the operator should see in the prompt).
        """
        # Step 1: security preamble.
        secured = with_security_preamble(base or "")

        # Step 2: JSON schema instruction.
        schema_text = json.dumps(schema, indent=2, ensure_ascii=False)
        instruction = (
            "CRITICAL: You MUST respond with a single valid JSON object "
            "that conforms to the following JSON Schema:\n"
            f"{schema_text}\n\n"
            "Rules:\n"
            "- Return ONLY the JSON object, no prose, no markdown.\n"
            "- Do not wrap the JSON in ```json ... ``` code fences.\n"
            "- Do not add explanations before or after the JSON.\n"
        )
        return f"{secured}\n\n{instruction}"

    # ------------------------------------------------------------------
    # Response parsing
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_json_response(response: Any) -> dict:
        """Extract a JSON object from a provider response.

        Handles two shapes seen in practice:
          * Direct JSON body (V1 adapters + compliant legacy models).
          * Markdown-fenced JSON (some models wrap output even when
            asked not to).

        Raises:
            ExecutionError: the response is empty, not valid JSON, or
                decodes to a non-object (list, scalar).
        """
        content = (getattr(response, "content", None) or "").strip()
        if not content:
            raise ExecutionError(
                "Model returned an empty response.",
                extra={"provider_model": getattr(response, "model", None)},
            )

        # 1. Direct parse.
        try:
            result = json.loads(content)
        except json.JSONDecodeError:
            result = None

        if isinstance(result, dict):
            return result

        # 2. Markdown fence fallback.
        if "```" in content:
            match = _JSON_FENCE_RE.search(content)
            if match:
                try:
                    fenced = json.loads(match.group(1).strip())
                except json.JSONDecodeError:
                    fenced = None
                if isinstance(fenced, dict):
                    return fenced

        raise ExecutionError(
            "Model did not return a valid JSON object.",
            extra={
                "preview": content[:200],
                "provider_model": getattr(response, "model", None),
            },
        )

    # ------------------------------------------------------------------
    # Response field extraction helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _read_usage(response: Any, field: str) -> int | None:
        """Read ``response.usage.<field>`` defensively.

        Returns ``None`` when usage is missing or the field is unset.
        Never fabricates a zero -- see design note 6.
        """
        usage = getattr(response, "usage", None)
        if usage is None:
            return None
        value = getattr(usage, field, None)
        return value if isinstance(value, int) else None

    @staticmethod
    def _read_request_id(response: Any) -> str | None:
        """Return a provider-assigned identifier for audit purposes.

        Tries several common attribute names in order. Returns
        ``None`` when the provider exposes none -- the caller must
        not treat the absence as a failure.
        """
        for attr in ("request_id", "id", "model"):
            value = getattr(response, attr, None)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None


__all__ = ["PeldrunModelGateway"]
