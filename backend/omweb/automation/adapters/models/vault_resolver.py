# backend/omweb/automation/adapters/models/vault_resolver.py

"""Resolves a ModelSelection into a live ConnectionContext.

This module is the bridge between the domain value object
``ModelSelection`` and the concrete provider infrastructure in
``peldrun.llm``. It reads ``models_vault.json`` (the authoritative
file managed by ``omweb.routers.config_rtr``) and produces a
``ConnectionContext`` ready to be passed to
``provider_factory.create()``.

Design notes
------------

1. **Reads the vault through ``config_rtr``, never directly.**

   ``config_rtr.load_vault_from_disk`` is the ONLY correct read
   path: it deep-copies ``DEFAULT_VAULT``, applies the schema
   upgrades, and reads from ``BACKEND_DIR/data/models_vault.json``.
   Reading the file manually here would silently diverge from the
   write path used by the settings UI (``/api/config/vault``) and
   would miss keys added by future schema migrations.

   Because ``config_rtr`` imports ``peldrun.llm.*`` lazily and
   imports ``omweb.routers.store.providers`` lazily, we import its
   helpers INSIDE the methods below. Importing ``config_rtr`` at
   module load time would trigger the same lazy-import dance at a
   point where ``peldrun`` may not be importable yet (the
   ``[FIX-LAZY-PELDRUN-IMPORTS]`` constraint).

2. **Five provider families, checked in priority order.**

   The vault stores provider credentials in five distinct shapes::

       provider_connections[]  -> {id: "conn_xxx", provider_package_id, fields: {...}}
       cloud_vault[]           -> {id, apiKey, baseUrl, ...}
       custom_endpoints[]      -> {providerId, apiKey, baseUrl, ...}
       lmstudio_vault          -> {baseUrl, apiKey, ...}   (singleton)
       ollama_vault            -> {baseUrl, apiKey, ...}   (singleton)

   Only ``provider_connections`` carries more than one connection
   per provider -- which is why ``ModelSelection.connection_id``
   is meaningful for packages and optional everywhere else.
   ``resolve()`` tries each family in the order above; the first
   match wins. This order matches the precedence used by the
   discovery path in ``config_rtr._fetch_available_models_impl``,
   so a model discovered through a given provider is always
   resolvable through the same connection.

3. **Package connections get the ``_peldrun_plugin`` descriptor.**

   Provider Packages (GigaChat, future plugins) run inside an
   isolated venv managed by ``provider_package_manager``. The
   factory host needs the full adapter descriptor (entry point,
   venv python path, permissions, features) embedded in
   ``ConnectionContext.extra_params["_peldrun_plugin"]`` to know
   which process to launch. This resolver duplicates the exact
   descriptor shape used by ``config_rtr._discover_via_external_package``
   so that discovery and generation see byte-identical contexts.

4. **Never swallows a missing credential.**

   When a provider entry exists but has no API key (or no base
   URL for a local engine), the resolver raises
   ``ConfigurationError`` immediately. A run that proceeds with
   empty credentials would fail later with a confusing provider
   error; failing here produces a clear, actionable message in the
   StepRun's ``error_detail``.

5. **Preserves the user's ``provider_id`` verbatim.**

   ``ConnectionContext.provider_id`` is the identifier that
   ``provider_factory.create()`` will look up in
   ``provider_registry``. If the user configured
   ``provider_id="lmstudio_native"``, the factory must create the
   native adapter; if ``"lmstudio"``, the legacy adapter. The
   resolver never normalises aliases because the choice between
   legacy and native is meaningful (only V1 adapters honour
   ``response_format`` natively). The one exception is Provider
   Packages: their canonical ``provider_package_id`` is the only
   valid registry key, so it is used directly.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Optional

from omweb.automation.domain.automation.entity import ModelSelection
from omweb.automation.shared.errors import ConfigurationError
from peldrun.llm.contracts import ConnectionContext

logger = logging.getLogger("omweb.automation.vault_resolver")


# ---------------------------------------------------------------------------
# Alias sets used by the local-engine resolvers.
#
# Mirrors ``config_rtr._NATIVE_PROVIDER_MAP`` so that a ModelSelection
# carrying either the legacy alias ("lmstudio", "ollama") or the
# native id ("lmstudio_native", "ollama_native") resolves to the same
# vault entry. The resolver preserves whichever id the caller used in
# the resulting ConnectionContext -- see design note 5.
# ---------------------------------------------------------------------------

_LMSTUDIO_ALIASES = frozenset(
    {"lmstudio", "lm_studio", "lm-studio", "lmstudio_native"}
)
_OLLAMA_ALIASES = frozenset({"ollama", "ollama_native"})


@dataclass(frozen=True)
class _ResolvedEntry:
    """Internal representation of a resolved vault entry.

    This is a plain data carrier between the per-family resolvers and
    ``resolve()``. It is NOT the domain-level value object; the
    domain never sees it. ``ConnectionContext`` (from ``peldrun.llm``)
    is constructed from it at the very end, after the vault read
    completes.

    ``extra_params`` is coerced to ``{}`` in ``__post_init__``.
    Rationale: ``ConnectionContext.extra_params`` is typed as
    ``dict`` and Pydantic rejects ``None``. Passing ``None`` from
    the non-package resolvers would raise a ``ValidationError``
    before the caller ever sees a ``ConnectionContext`` -- which
    the Phase 4 test suite surfaced with 26 failures. Coercing once
    here keeps every resolver branch schema-valid without
    duplicating the ``or {}`` fixup at each call site.
    """

    provider_id: str
    connection_id: Optional[str]
    base_url: Optional[str]
    api_key: Optional[str]
    extra_params: Optional[dict] = None

    def __post_init__(self) -> None:
        if self.extra_params is None:
            object.__setattr__(self, "extra_params", {})


class VaultResolver:
    """Resolves ``ModelSelection`` -> ``ConnectionContext`` via the vault.

    Stateless. Safe to reuse across concurrent runs. ``default_timeout``
    is applied to every produced ``ConnectionContext``; callers can
    override per-step by wrapping the resolver or by raising from the
    gateway level.
    """

    def __init__(self, default_timeout: float = 120.0) -> None:
        if default_timeout <= 0:
            raise ValueError(
                "default_timeout must be positive, got "
                f"{default_timeout!r}"
            )
        self._default_timeout = float(default_timeout)

    async def resolve(self, model: ModelSelection) -> ConnectionContext:
        """Resolve ``model`` to a live ``ConnectionContext``.

        Raises:
            ConfigurationError: the provider is unknown, the
                connection is missing or disabled, or the vault
                entry has no credentials.
        """
        # Lazy import: see design note 1.
        from omweb.routers.config_rtr import load_vault_from_disk

        provider_id = (model.provider_id or "").strip()
        if not provider_id:
            raise ConfigurationError(
                "ModelSelection.provider_id is empty.",
                extra={"model_id": model.model_id},
            )

        lookup_key = provider_id.lower()
        vault = load_vault_from_disk()

        entry = (
            self._from_package(vault, lookup_key, model.connection_id)
            or self._from_cloud(vault, lookup_key)
            or self._from_custom(vault, lookup_key)
            or self._from_lmstudio(vault, lookup_key)
            or self._from_ollama(vault, lookup_key)
        )

        if entry is None:
            raise ConfigurationError(
                f"No provider connection found for '{provider_id}'.",
                extra={
                    "provider_id": provider_id,
                    "connection_id": model.connection_id,
                    "model_id": model.model_id,
                },
            )

        return ConnectionContext(
            connection_id=entry.connection_id or entry.provider_id,
            provider_id=entry.provider_id,
            base_url=entry.base_url,
            api_key=entry.api_key,
            timeout=self._default_timeout,
            extra_params=entry.extra_params,
        )

    # ------------------------------------------------------------------
    # Per-family resolvers
    # ------------------------------------------------------------------

    def _from_package(
        self,
        vault: dict,
        lookup_key: str,
        connection_id: Optional[str],
    ) -> Optional[_ResolvedEntry]:
        """Resolve a Provider Package connection.

        Precedence: explicit ``connection_id`` > active connection
        for ``lookup_key`` > no match.
        """
        # Lazy imports: see design note 1.
        from omweb.routers.config_rtr import (
            get_active_connection_for_package,
            get_provider_connection,
        )

        connection: Optional[dict] = None
        if connection_id:
            candidate = get_provider_connection(connection_id)
            if isinstance(candidate, dict) and candidate.get(
                "provider_package_id"
            ):
                connection = candidate
        if connection is None:
            active = get_active_connection_for_package(lookup_key)
            if isinstance(active, dict):
                connection = active

        if connection is None:
            return None

        # Disabled connections are never usable, regardless of
        # whether the caller named them explicitly.
        if connection.get("enabled") is False:
            logger.debug(
                "Package connection %r for provider %r is disabled.",
                connection.get("id"),
                lookup_key,
            )
            return None

        package_id = connection.get("provider_package_id")
        if not isinstance(package_id, str) or not package_id.strip():
            return None

        return self._build_package_entry(package_id.strip(), connection)

    def _build_package_entry(
        self,
        package_id: str,
        connection: dict,
    ) -> _ResolvedEntry:
        """Construct a ``_ResolvedEntry`` for a Provider Package.

        Mirrors ``config_rtr._discover_via_external_package``
        verbatim so that discovery and generation see identical
        ``_peldrun_plugin`` descriptors.
        """
        from omweb.provider_packages.package_manager import (
            provider_package_manager as _ppm,
        )
        from omweb.routers.store.providers import (
            _inject_installed_certificates,
            _try_read_manifest,
        )

        package_entry = _ppm.get_package(package_id)
        if package_entry is None or not getattr(
            package_entry, "enabled", False
        ):
            raise ConfigurationError(
                f"Provider package '{package_id}' is not installed or "
                "disabled.",
                extra={"package_id": package_id},
            )

        descriptor = _ppm.get_active_adapter_descriptor(package_id)
        if descriptor is None:
            raise ConfigurationError(
                f"Provider package '{package_id}' has no active adapter "
                "descriptor.",
                extra={"package_id": package_id},
            )

        manifest = _try_read_manifest(package_id, package_entry.active_version)
        fields = dict(connection.get("fields") or {})
        fields = _inject_installed_certificates(package_id, fields, manifest)

        base_url = fields.pop("base_url", None)
        api_key = fields.pop("api_key", None)

        fields["_peldrun_plugin"] = {
            "provider_id": descriptor.provider_id,
            "version": descriptor.version,
            "hash": descriptor.hash,
            "transport": descriptor.transport,
            "api_contract": descriptor.api_contract,
            "entry_point": descriptor.entry_point,
            "class_name": descriptor.class_name,
            "base_adapter": descriptor.base_adapter,
            "package_dir": str(descriptor.package_dir),
            "venv_python": (
                str(descriptor.venv_python)
                if descriptor.venv_python is not None
                else None
            ),
            "features": dict(descriptor.features or {}),
            "permissions": dict(descriptor.permissions or {}),
            "enabled": descriptor.enabled,
        }

        return _ResolvedEntry(
            provider_id=package_id,
            connection_id=connection.get("id"),
            base_url=(
                base_url.strip()
                if isinstance(base_url, str) and base_url.strip()
                else None
            ),
            api_key=(
                api_key.strip()
                if isinstance(api_key, str) and api_key.strip()
                else None
            ),
            extra_params=fields,
        )

    def _from_cloud(
        self, vault: dict, lookup_key: str
    ) -> Optional[_ResolvedEntry]:
        """Resolve a cloud provider entry from ``cloud_vault[]``."""
        clouds = vault.get("cloud_vault")
        if not isinstance(clouds, list):
            return None

        for entry in clouds:
            if not isinstance(entry, dict):
                continue
            entry_id = entry.get("id")
            if not isinstance(entry_id, str):
                continue
            if entry_id.strip().lower() != lookup_key:
                continue

            api_key = entry.get("apiKey") or entry.get("api_key")
            base_url = entry.get("baseUrl") or entry.get("base_url")

            if not isinstance(api_key, str) or not api_key.strip():
                raise ConfigurationError(
                    f"Cloud provider '{entry_id}' has no API key configured.",
                    extra={"provider_id": entry_id},
                )

            return _ResolvedEntry(
                provider_id=entry_id.strip(),
                connection_id=None,
                base_url=(
                    base_url.strip()
                    if isinstance(base_url, str) and base_url.strip()
                    else None
                ),
                api_key=api_key.strip(),
                extra_params=None,
            )

        return None

    def _from_custom(
        self, vault: dict, lookup_key: str
    ) -> Optional[_ResolvedEntry]:
        """Resolve a user-defined endpoint from ``custom_endpoints[]``."""
        customs = vault.get("custom_endpoints")
        if not isinstance(customs, list):
            return None

        for entry in customs:
            if not isinstance(entry, dict):
                continue
            entry_id = entry.get("providerId") or entry.get("id")
            if not isinstance(entry_id, str):
                continue
            if entry_id.strip().lower() != lookup_key:
                continue

            api_key = entry.get("apiKey") or entry.get("api_key") or ""
            base_url = entry.get("baseUrl") or entry.get("base_url")

            return _ResolvedEntry(
                provider_id=entry_id.strip(),
                connection_id=None,
                base_url=(
                    base_url.strip()
                    if isinstance(base_url, str) and base_url.strip()
                    else None
                ),
                api_key=(
                    api_key.strip()
                    if isinstance(api_key, str) and api_key.strip()
                    else None
                ),
                extra_params=None,
            )

        return None

    def _from_lmstudio(
        self, vault: dict, lookup_key: str
    ) -> Optional[_ResolvedEntry]:
        """Resolve LM Studio from the ``lmstudio_vault`` singleton."""
        if lookup_key not in _LMSTUDIO_ALIASES:
            return None

        entry = vault.get("lmstudio_vault")
        if not isinstance(entry, dict):
            return None

        base_url = entry.get("baseUrl") or entry.get("base_url")
        if not isinstance(base_url, str) or not base_url.strip():
            raise ConfigurationError(
                "LM Studio vault has no base URL configured.",
                extra={"provider_id": lookup_key},
            )

        api_key = entry.get("apiKey") or entry.get("api_key") or ""

        return _ResolvedEntry(
            provider_id=lookup_key,
            connection_id=None,
            base_url=base_url.strip(),
            api_key=(
                api_key.strip()
                if isinstance(api_key, str) and api_key.strip()
                else None
            ),
            extra_params=None,
        )

    def _from_ollama(
        self, vault: dict, lookup_key: str
    ) -> Optional[_ResolvedEntry]:
        """Resolve Ollama from the ``ollama_vault`` singleton."""
        if lookup_key not in _OLLAMA_ALIASES:
            return None

        entry = vault.get("ollama_vault")
        if not isinstance(entry, dict):
            return None

        base_url = entry.get("baseUrl") or entry.get("base_url")
        if not isinstance(base_url, str) or not base_url.strip():
            raise ConfigurationError(
                "Ollama vault has no base URL configured.",
                extra={"provider_id": lookup_key},
            )

        api_key = entry.get("apiKey") or entry.get("api_key") or ""

        return _ResolvedEntry(
            provider_id=lookup_key,
            connection_id=None,
            base_url=base_url.strip(),
            api_key=(
                api_key.strip()
                if isinstance(api_key, str) and api_key.strip()
                else None
            ),
            extra_params=None,
        )


__all__ = ["VaultResolver"]
