# backend/omweb/automation/tests/unit/test_vault_resolver.py

"""Unit tests for ``VaultResolver``.

Coverage
--------
  * Cloud provider (openai-style entry in ``cloud_vault``).
  * Custom endpoint entry in ``custom_endpoints``.
  * LM Studio singleton (two aliases: "lmstudio", "lmstudio_native").
  * Ollama singleton (two aliases: "ollama", "ollama_native").
  * Provider Package connection (explicit id and active fallback).
  * Error paths: unknown provider, missing API key, disabled
    connection, invalid default timeout.

All tests use a fake vault via ``monkeypatch`` -- no filesystem
access, no peldrun imports beyond ``ConnectionContext`` and
``ConfigurationError``.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from omweb.automation.adapters.models.vault_resolver import VaultResolver
from omweb.automation.domain.automation.entity import ModelSelection
from omweb.automation.shared.errors import ConfigurationError
from peldrun.llm.contracts import ConnectionContext


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


_NOW = "2025-01-01T10:00:00Z"


def _selection(
    provider_id: str,
    model_id: str = "m",
    connection_id: str | None = None,
) -> ModelSelection:
    return ModelSelection(
        provider_id=provider_id,
        model_id=model_id,
        connection_id=connection_id,
    )


@pytest.fixture
def fake_vault() -> dict:
    """Vault shape covering all five provider families."""
    return {
        "cloud_vault": [
            {
                "id": "openai",
                "apiKey": "sk-cloud-test",
                "baseUrl": "https://api.openai.com/v1",
            },
            {
                "id": "nokey",
                "apiKey": "",
                "baseUrl": "https://api.nokey.example.com",
            },
        ],
        "custom_endpoints": [
            {
                "providerId": "my-custom",
                "apiKey": "cust-key",
                "baseUrl": "https://custom.example.com/v1",
            },
        ],
        "provider_connections": [
            {
                "id": "conn_active",
                "provider_package_id": "gigachat",
                "enabled": True,
                "is_active": True,
                "fields": {
                    "api_key": "gc-key-active",
                    "base_url": "https://gigachat-active.example.com",
                },
            },
            {
                "id": "conn_inactive",
                "provider_package_id": "gigachat",
                "enabled": True,
                "is_active": False,
                "fields": {
                    "api_key": "gc-key-inactive",
                    "base_url": "https://gigachat-inactive.example.com",
                },
            },
            {
                "id": "conn_disabled",
                "provider_package_id": "disabled-pkg",
                "enabled": False,
                "is_active": True,
                "fields": {
                    "api_key": "d-key",
                    "base_url": "https://disabled.example.com",
                },
            },
        ],
        "lmstudio_vault": {
            "baseUrl": "http://127.0.0.1:1234",
            "apiKey": "",
        },
        "ollama_vault": {
            "baseUrl": "http://127.0.0.1:11434",
            "apiKey": "",
        },
    }


def _fake_load_vault(vault: dict):
    def _loader() -> dict:
        # Deep-ish copy so mutations in the resolver don't leak.
        return {
            k: (
                [dict(item) for item in v]
                if isinstance(v, list)
                else dict(v) if isinstance(v, dict) else v
            )
            for k, v in vault.items()
        }

    return _loader


@pytest.fixture
def patched_vault(fake_vault: dict, monkeypatch: pytest.MonkeyPatch):
    """Patch ``config_rtr``'s vault accessors for the duration of a test."""
    monkeypatch.setattr(
        "omweb.routers.config_rtr.load_vault_from_disk",
        _fake_load_vault(fake_vault),
    )

    def _fake_get_connection(conn_id: str) -> dict | None:
        if not conn_id:
            return None
        for c in fake_vault["provider_connections"]:
            if c["id"] == conn_id:
                return dict(c)
        return None

    def _fake_get_active(package_id: str) -> dict | None:
        for c in fake_vault["provider_connections"]:
            if (
                c["provider_package_id"] == package_id
                and c.get("is_active")
            ):
                return dict(c)
        return None

    monkeypatch.setattr(
        "omweb.routers.config_rtr.get_provider_connection",
        _fake_get_connection,
    )
    monkeypatch.setattr(
        "omweb.routers.config_rtr.get_active_connection_for_package",
        _fake_get_active,
    )
    return fake_vault


# ---------------------------------------------------------------------------
# Constructor validation
# ---------------------------------------------------------------------------


class TestVaultResolverConstruction:
    def test_default_timeout_applied(self) -> None:
        resolver = VaultResolver()
        assert resolver._default_timeout == 120.0  # noqa: SLF001

    def test_custom_timeout_applied(self) -> None:
        resolver = VaultResolver(default_timeout=30.0)
        assert resolver._default_timeout == 30.0  # noqa: SLF001

    def test_zero_timeout_rejected(self) -> None:
        with pytest.raises(ValueError, match="must be positive"):
            VaultResolver(default_timeout=0)

    def test_negative_timeout_rejected(self) -> None:
        with pytest.raises(ValueError, match="must be positive"):
            VaultResolver(default_timeout=-1.0)


# ---------------------------------------------------------------------------
# Cloud providers
# ---------------------------------------------------------------------------


class TestVaultResolverCloud:
    @pytest.mark.asyncio
    async def test_cloud_entry_resolves(
        self, patched_vault: dict
    ) -> None:
        resolver = VaultResolver()
        ctx = await resolver.resolve(_selection("openai"))

        assert isinstance(ctx, ConnectionContext)
        assert ctx.provider_id == "openai"
        assert ctx.api_key == "sk-cloud-test"
        assert ctx.base_url == "https://api.openai.com/v1"
        assert ctx.connection_id == "openai"  # falls back to provider_id
        assert ctx.timeout == 120.0

    @pytest.mark.asyncio
    async def test_cloud_lookup_is_case_insensitive(
        self, patched_vault: dict
    ) -> None:
        resolver = VaultResolver()
        ctx = await resolver.resolve(_selection("OpenAI"))
        assert ctx.provider_id == "openai"

    @pytest.mark.asyncio
    async def test_cloud_missing_api_key_raises(
        self, patched_vault: dict
    ) -> None:
        resolver = VaultResolver()
        with pytest.raises(
            ConfigurationError, match="no API key configured"
        ):
            await resolver.resolve(_selection("nokey"))


# ---------------------------------------------------------------------------
# Custom endpoints
# ---------------------------------------------------------------------------


class TestVaultResolverCustom:
    @pytest.mark.asyncio
    async def test_custom_entry_resolves(
        self, patched_vault: dict
    ) -> None:
        resolver = VaultResolver()
        ctx = await resolver.resolve(_selection("my-custom"))

        assert ctx.provider_id == "my-custom"
        assert ctx.api_key == "cust-key"
        assert ctx.base_url == "https://custom.example.com/v1"


# ---------------------------------------------------------------------------
# Local engines
# ---------------------------------------------------------------------------


class TestVaultResolverLocalEngines:
    @pytest.mark.asyncio
    async def test_lmstudio_resolves(
        self, patched_vault: dict
    ) -> None:
        resolver = VaultResolver()
        ctx = await resolver.resolve(_selection("lmstudio"))

        assert ctx.provider_id == "lmstudio"
        assert ctx.base_url == "http://127.0.0.1:1234"
        assert ctx.api_key is None  # empty -> None

    @pytest.mark.asyncio
    async def test_lmstudio_native_alias_resolves(
        self, patched_vault: dict
    ) -> None:
        resolver = VaultResolver()
        ctx = await resolver.resolve(_selection("lmstudio_native"))
        assert ctx.provider_id == "lmstudio_native"
        assert ctx.base_url == "http://127.0.0.1:1234"

    @pytest.mark.asyncio
    async def test_ollama_resolves(self, patched_vault: dict) -> None:
        resolver = VaultResolver()
        ctx = await resolver.resolve(_selection("ollama"))
        assert ctx.base_url == "http://127.0.0.1:11434"

    @pytest.mark.asyncio
    async def test_ollama_native_alias_resolves(
        self, patched_vault: dict
    ) -> None:
        resolver = VaultResolver()
        ctx = await resolver.resolve(_selection("ollama_native"))
        assert ctx.provider_id == "ollama_native"


# ---------------------------------------------------------------------------
# Provider packages
# ---------------------------------------------------------------------------


class _FakePackageEntry:
    def __init__(self, enabled: bool = True, active_version: str = "1.0.0"):
        self.enabled = enabled
        self.active_version = active_version


class _FakeDescriptor:
    provider_id = "gigachat"
    version = "1.0.0"
    hash = "abc123"
    transport = "stdio"
    api_contract = "peldrun.connector.v1"
    entry_point = "gigachat_adapter:Adapter"
    class_name = "GigaChatAdapter"
    base_adapter = None
    package_dir = "/tmp/gigachat"
    venv_python = "/tmp/gigachat/.venv/bin/python"
    features = {"streaming": True}
    permissions = {"network": True}
    enabled = True


def _fake_ppm(
    enabled: bool = True,
) -> MagicMock:
    mock = MagicMock()
    mock.get_package.return_value = _FakePackageEntry(enabled=enabled)
    mock.get_active_adapter_descriptor.return_value = _FakeDescriptor()
    return mock


class TestVaultResolverPackages:
    @pytest.mark.asyncio
    async def test_active_package_resolves(
        self, patched_vault: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mock_ppm = _fake_ppm(enabled=True)
        monkeypatch.setattr(
            "omweb.provider_packages.package_manager.provider_package_manager",
            mock_ppm,
        )
        monkeypatch.setattr(
            "omweb.routers.store.providers._try_read_manifest",
            lambda pkg, ver: None,
        )
        monkeypatch.setattr(
            "omweb.routers.store.providers._inject_installed_certificates",
            lambda pkg, fields, manifest: dict(fields),
        )

        resolver = VaultResolver()
        ctx = await resolver.resolve(_selection("gigachat"))

        assert ctx.provider_id == "gigachat"
        assert ctx.connection_id == "conn_active"
        assert ctx.api_key == "gc-key-active"
        assert ctx.base_url == "https://gigachat-active.example.com"

        # The plugin descriptor must be embedded in extra_params.
        assert ctx.extra_params is not None
        plugin = ctx.extra_params["_peldrun_plugin"]
        assert plugin["provider_id"] == "gigachat"
        assert plugin["version"] == "1.0.0"
        assert plugin["entry_point"] == "gigachat_adapter:Adapter"
        assert plugin["class_name"] == "GigaChatAdapter"
        assert plugin["venv_python"] == "/tmp/gigachat/.venv/bin/python"

    @pytest.mark.asyncio
    async def test_explicit_connection_id_wins(
        self, patched_vault: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mock_ppm = _fake_ppm(enabled=True)
        monkeypatch.setattr(
            "omweb.provider_packages.package_manager.provider_package_manager",
            mock_ppm,
        )
        monkeypatch.setattr(
            "omweb.routers.store.providers._try_read_manifest",
            lambda pkg, ver: None,
        )
        monkeypatch.setattr(
            "omweb.routers.store.providers._inject_installed_certificates",
            lambda pkg, fields, manifest: dict(fields),
        )

        resolver = VaultResolver()
        ctx = await resolver.resolve(
            _selection("gigachat", connection_id="conn_inactive")
        )

        # The inactive connection was requested explicitly.
        assert ctx.connection_id == "conn_inactive"
        assert ctx.api_key == "gc-key-inactive"

    @pytest.mark.asyncio
    async def test_disabled_package_connection_skipped(
        self, patched_vault: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A disabled connection falls through and no provider matches."""
        resolver = VaultResolver()
        # "disabled-pkg" has one connection, marked enabled=False.
        with pytest.raises(
            ConfigurationError, match="No provider connection found"
        ):
            await resolver.resolve(_selection("disabled-pkg"))


# ---------------------------------------------------------------------------
# Error paths
# ---------------------------------------------------------------------------


class TestVaultResolverErrors:
    @pytest.mark.asyncio
    async def test_unknown_provider_raises(
        self, patched_vault: dict
    ) -> None:
        resolver = VaultResolver()
        with pytest.raises(
            ConfigurationError, match="No provider connection found"
        ):
            await resolver.resolve(_selection("nonexistent-provider"))

    # ``test_empty_provider_id_raises`` was removed:
    # ``ModelSelection.__post_init__`` rejects an empty ``provider_id``
    # at construction time, so the resolver's defensive check for an
    # empty provider_id is unreachable through the public API. The
    # check stays in ``VaultResolver.resolve`` as belt-and-braces; no
    # test exercises it.

    @pytest.mark.asyncio
    async def test_error_extra_contains_provider_and_model(
        self, patched_vault: dict
    ) -> None:
        resolver = VaultResolver()
        with pytest.raises(ConfigurationError) as exc_info:
            await resolver.resolve(
                _selection("nonexistent", model_id="m-xyz")
            )
        extra = exc_info.value.extra
        assert extra["provider_id"] == "nonexistent"
        assert extra["model_id"] == "m-xyz"
