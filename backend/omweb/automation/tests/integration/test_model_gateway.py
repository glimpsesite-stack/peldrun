# backend/omweb/automation/tests/integration/test_model_gateway.py

"""Integration tests for ``PeldrunModelGateway``.

Uses fake provider adapters plus a stubbed vault to exercise the
full gateway path: resolve -> build request -> invoke -> parse ->
return, along with every error translation branch.

Coverage
--------
  * Success: parsed JSON, usage extraction, close called.
  * Prompt augmentation: schema embedded in system prompt.
  * Response format: ``json_schema`` set on the ``LLMRequest``.
  * Parse fallbacks: direct JSON, markdown fence, empty body,
    non-JSON text, non-dict JSON (array).
  * Error translation: every ``ProviderError`` subclass maps to the
    correct automation error, and the adapter is always closed.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from omweb.automation.adapters.models.peldrun_model_gateway import (
    PeldrunModelGateway,
)
from omweb.automation.adapters.models.vault_resolver import VaultResolver
from omweb.automation.domain.automation.entity import ModelSelection
from omweb.automation.ports.model_gateway import (
    StructuredGenerationRequest,
)
from omweb.automation.shared.errors import (
    ConfigurationError,
    DependencyUnavailableError,
    ExecutionError,
)
from peldrun.llm.errors import (
    ProviderAuthError,
    ProviderContextLengthError,
    ProviderDisabledError,
    ProviderInvalidRequestError,
    ProviderNotRegisteredError,
    ProviderPermissionError,
    ProviderQuotaExceededError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from peldrun.llm.request import LLMRequest


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


_FAKE_VAULT: dict = {
    "cloud_vault": [
        {
            "id": "test-provider",
            "apiKey": "sk-test-key",
            "baseUrl": "https://api.test.example/v1",
        },
    ],
    "custom_endpoints": [],
    "provider_connections": [],
    "lmstudio_vault": {
        "baseUrl": "http://127.0.0.1:1234",
        "apiKey": "",
    },
    "ollama_vault": {
        "baseUrl": "http://127.0.0.1:11434",
        "apiKey": "",
    },
}


@pytest.fixture
def patched_vault(monkeypatch: pytest.MonkeyPatch) -> dict:
    """Make ``VaultResolver`` see ``_FAKE_VAULT`` via ``config_rtr``.

    The resolver imports its vault accessors lazily from
    ``omweb.routers.config_rtr``, so patching them at that module
    level is the correct seam.
    """

    def _load() -> dict:
        # Defensive copy -- resolver mutates nothing but the fixture
        # should be immune to accidental writes in one test bleeding
        # into the next.
        return {
            key: (
                [dict(item) for item in value]
                if isinstance(value, list)
                else dict(value) if isinstance(value, dict) else value
            )
            for key, value in _FAKE_VAULT.items()
        }

    monkeypatch.setattr(
        "omweb.routers.config_rtr.load_vault_from_disk", _load
    )
    monkeypatch.setattr(
        "omweb.routers.config_rtr.get_provider_connection",
        lambda _cid: None,
    )
    monkeypatch.setattr(
        "omweb.routers.config_rtr.get_active_connection_for_package",
        lambda _pid: None,
    )
    return _FAKE_VAULT


class _FakeUsage:
    """Minimal stand-in for ``TokenUsage``."""

    def __init__(
        self,
        input_tokens: int | None,
        output_tokens: int | None,
    ) -> None:
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens


class _FakeResponse:
    """Minimal stand-in for ``LLMResponse``."""

    def __init__(
        self,
        content: str,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        request_id: str | None = None,
    ) -> None:
        self.content = content
        self.usage = (
            _FakeUsage(input_tokens, output_tokens)
            if (input_tokens is not None or output_tokens is not None)
            else None
        )
        self.request_id = request_id
        self.model = "fake-model"


class _FakeAdapter:
    """Adapter that returns a fixed response or raises a fixed error."""

    def __init__(self, response_or_exc: Any) -> None:
        self._response_or_exc = response_or_exc
        self.called_with: LLMRequest | None = None
        self.closed = False

    async def generate(self, request: LLMRequest) -> Any:
        self.called_with = request
        if isinstance(self._response_or_exc, BaseException):
            raise self._response_or_exc
        return self._response_or_exc

    async def close(self) -> None:
        self.closed = True


def _gateway() -> PeldrunModelGateway:
    return PeldrunModelGateway(VaultResolver())


def _request(
    schema: dict | None = None,
    system_prompt: str = "You are a helpful assistant.",
    user_prompt: str = "What is 2+2?",
) -> StructuredGenerationRequest:
    return StructuredGenerationRequest(
        model=ModelSelection(
            provider_id="test-provider",
            model_id="test-model",
        ),
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        output_schema=schema or {"type": "object"},
    )


def _patch_factory(
    monkeypatch: pytest.MonkeyPatch,
    factory_behavior: Any,
) -> None:
    """Replace ``provider_factory`` with a mock that behaves as given.

    ``factory_behavior`` may be:
      * an adapter instance -> ``create`` returns it directly.
      * a callable -> ``create`` delegates to it (useful to raise).
    """
    if callable(factory_behavior) and not isinstance(
        factory_behavior, _FakeAdapter
    ):
        mock_create = MagicMock(side_effect=factory_behavior)
    else:
        mock_create = MagicMock(return_value=factory_behavior)
    monkeypatch.setattr(
        "omweb.automation.adapters.models.peldrun_model_gateway.provider_factory",
        MagicMock(create=mock_create),
    )


# ---------------------------------------------------------------------------
# Success paths
# ---------------------------------------------------------------------------


class TestSuccessPath:
    @pytest.mark.asyncio
    async def test_returns_parsed_json_and_usage(
        self, patched_vault: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_response = _FakeResponse(
            content='{"answer": 4}',
            input_tokens=100,
            output_tokens=20,
            request_id="req-abc",
        )
        fake_adapter = _FakeAdapter(fake_response)
        _patch_factory(monkeypatch, fake_adapter)

        result = await _gateway().generate_structured(_request())

        assert result.output == {"answer": 4}
        assert result.input_tokens == 100
        assert result.output_tokens == 20
        assert result.provider_request_id == "req-abc"
        assert fake_adapter.closed is True

    @pytest.mark.asyncio
    async def test_usage_none_when_provider_omits(
        self, patched_vault: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_adapter = _FakeAdapter(_FakeResponse(content='{"ok": true}'))
        _patch_factory(monkeypatch, fake_adapter)

        result = await _gateway().generate_structured(_request())

        assert result.input_tokens is None
        assert result.output_tokens is None

    @pytest.mark.asyncio
    async def test_markdown_fence_extracted(
        self, patched_vault: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_adapter = _FakeAdapter(
            _FakeResponse(content='```json\n{"answer": 4}\n```')
        )
        _patch_factory(monkeypatch, fake_adapter)

        result = await _gateway().generate_structured(_request())

        assert result.output == {"answer": 4}

    @pytest.mark.asyncio
    async def test_schema_embedded_in_system_prompt(
        self, patched_vault: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_adapter = _FakeAdapter(_FakeResponse(content='{"ok": true}'))
        _patch_factory(monkeypatch, fake_adapter)

        schema = {
            "type": "object",
            "properties": {"answer": {"type": "integer"}},
        }
        await _gateway().generate_structured(_request(schema=schema))

        assert fake_adapter.called_with is not None
        prompt = fake_adapter.called_with.system_prompt or ""
        assert "JSON Schema" in prompt
        assert "properties" in prompt
        assert "answer" in prompt

    @pytest.mark.asyncio
    async def test_response_format_set_on_request(
        self, patched_vault: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_adapter = _FakeAdapter(_FakeResponse(content='{"ok": true}'))
        _patch_factory(monkeypatch, fake_adapter)

        schema = {"type": "object"}
        await _gateway().generate_structured(_request(schema=schema))

        assert fake_adapter.called_with is not None
        fmt = fake_adapter.called_with.response_format
        assert fmt.kind == "json_schema"
        assert fmt.schema_ == schema
        assert fmt.name == "response"


# ---------------------------------------------------------------------------
# Error translation
# ---------------------------------------------------------------------------


class TestErrorTranslation:
    @pytest.mark.asyncio
    async def test_auth_error_maps_to_configuration(
        self, patched_vault: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_adapter = _FakeAdapter(
            ProviderAuthError("bad key", provider="test-provider")
        )
        _patch_factory(monkeypatch, fake_adapter)
        with pytest.raises(ConfigurationError, match="Authentication failed"):
            await _gateway().generate_structured(_request())
        assert fake_adapter.closed is True

    @pytest.mark.asyncio
    async def test_permission_error_maps_to_configuration(
        self, patched_vault: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_adapter = _FakeAdapter(ProviderPermissionError("no access"))
        _patch_factory(monkeypatch, fake_adapter)
        with pytest.raises(ConfigurationError, match="Authentication failed"):
            await _gateway().generate_structured(_request())

    @pytest.mark.asyncio
    async def test_quota_error_maps_to_configuration(
        self, patched_vault: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_adapter = _FakeAdapter(
            ProviderQuotaExceededError("out of credits")
        )
        _patch_factory(monkeypatch, fake_adapter)
        with pytest.raises(ConfigurationError, match="Quota exhausted"):
            await _gateway().generate_structured(_request())

    @pytest.mark.asyncio
    async def test_rate_limit_maps_to_dependency_unavailable(
        self, patched_vault: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_adapter = _FakeAdapter(
            ProviderRateLimitError("slow down", retry_after_seconds=5.0)
        )
        _patch_factory(monkeypatch, fake_adapter)
        with pytest.raises(
            DependencyUnavailableError, match="Rate limited"
        ):
            await _gateway().generate_structured(_request())

    @pytest.mark.asyncio
    async def test_timeout_maps_to_dependency_unavailable(
        self, patched_vault: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_adapter = _FakeAdapter(
            ProviderTimeoutError("timeout", phase="connect")
        )
        _patch_factory(monkeypatch, fake_adapter)
        with pytest.raises(DependencyUnavailableError, match="timed out"):
            await _gateway().generate_structured(_request())

    @pytest.mark.asyncio
    async def test_unavailable_maps_to_dependency_unavailable(
        self, patched_vault: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_adapter = _FakeAdapter(
            ProviderUnavailableError("server down")
        )
        _patch_factory(monkeypatch, fake_adapter)
        with pytest.raises(
            DependencyUnavailableError, match="unavailable"
        ):
            await _gateway().generate_structured(_request())

    @pytest.mark.asyncio
    async def test_context_length_maps_to_execution_error(
        self, patched_vault: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_adapter = _FakeAdapter(
            ProviderContextLengthError("too long")
        )
        _patch_factory(monkeypatch, fake_adapter)
        with pytest.raises(
            ExecutionError, match="Context length exceeded"
        ):
            await _gateway().generate_structured(_request())

    @pytest.mark.asyncio
    async def test_invalid_request_maps_to_execution_error(
        self, patched_vault: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_adapter = _FakeAdapter(
            ProviderInvalidRequestError("bad payload")
        )
        _patch_factory(monkeypatch, fake_adapter)
        with pytest.raises(
            ExecutionError, match="rejected the request"
        ):
            await _gateway().generate_structured(_request())

    @pytest.mark.asyncio
    async def test_not_registered_maps_to_configuration(
        self, patched_vault: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _raise(*_args: Any, **_kwargs: Any) -> None:
            raise ProviderNotRegisteredError("not found")

        _patch_factory(monkeypatch, _raise)
        with pytest.raises(ConfigurationError, match="not available"):
            await _gateway().generate_structured(_request())

    @pytest.mark.asyncio
    async def test_disabled_maps_to_configuration(
        self, patched_vault: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _raise(*_args: Any, **_kwargs: Any) -> None:
            raise ProviderDisabledError("disabled")

        _patch_factory(monkeypatch, _raise)
        with pytest.raises(ConfigurationError, match="not available"):
            await _gateway().generate_structured(_request())


# ---------------------------------------------------------------------------
# Parse failures
# ---------------------------------------------------------------------------


class TestParseFailures:
    @pytest.mark.asyncio
    async def test_empty_response_raises(
        self, patched_vault: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_adapter = _FakeAdapter(_FakeResponse(content=""))
        _patch_factory(monkeypatch, fake_adapter)
        with pytest.raises(ExecutionError, match="empty response"):
            await _gateway().generate_structured(_request())

    @pytest.mark.asyncio
    async def test_non_json_raises(
        self, patched_vault: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_adapter = _FakeAdapter(_FakeResponse(content="not json"))
        _patch_factory(monkeypatch, fake_adapter)
        with pytest.raises(ExecutionError, match="valid JSON"):
            await _gateway().generate_structured(_request())

    @pytest.mark.asyncio
    async def test_json_array_rejected(
        self, patched_vault: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A JSON array is not a JSON object -- must be rejected."""
        fake_adapter = _FakeAdapter(_FakeResponse(content="[1, 2, 3]"))
        _patch_factory(monkeypatch, fake_adapter)
        with pytest.raises(ExecutionError, match="valid JSON"):
            await _gateway().generate_structured(_request())
