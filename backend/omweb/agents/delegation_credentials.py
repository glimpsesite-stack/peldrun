# backend/omweb/agents/delegation_credentials.py
"""
Resolve provider credentials for delegation child models.

Reads the shared models vault (models_vault.json) that every deployment
already populates. The client only sends provider_id + model_id; the
server fills in base_url, api_key, and (for Provider Packages) the
_peldrun_plugin descriptor. This guarantees that a compromised client
cannot route a child through an arbitrary endpoint or swap in a stolen
key — the child can only use a provider the operator has already
configured on this machine.

Resolution order (first match wins) matches
``config_rtr._resolve_provider_for_model`` so that a ``provider_id``
means the same thing in both places:

    1. Provider Packages      provider_connections + provider_package_models
    2. Cloud providers        cloud_vault
    3. Custom endpoints       custom_endpoints
    4. LM Studio              lmstudio_vault
    5. Ollama                 ollama_vault

Raises ``CredentialsNotFound`` when the provider has no stored entry;
callers MUST treat that as "child unavailable" — falling back silently
to the parent's credentials would be a cross-provider key leak.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger("omweb.agents.delegation_credentials")


class CredentialsNotFound(LookupError):
    """Raised when a provider_id cannot be resolved to stored credentials."""


def _read_vault() -> Dict[str, Any]:
    """Read models_vault.json via config_rtr's canonical loader.

    Lazy import keeps this module importable during early startup when
    config_rtr may not yet be fully initialized (it pulls in httpx and
    toml, which are heavy).
    """
    from omweb.routers.config_rtr import load_vault_from_disk

    return load_vault_from_disk()


def _build_plugin_descriptor(provider_id: str) -> Optional[Dict[str, Any]]:
    """Return the adapter descriptor for a Provider Package, or None.

    Mirrors the descriptor construction in
    ``config_rtr._discover_via_external_package`` so the runtime loads
    the same adapter class, venv python, and feature flags.
    """
    try:
        from omweb.provider_packages.package_manager import (
            provider_package_manager as _ppm,
        )
    except Exception:
        return None

    try:
        entry = _ppm.get_package(provider_id)
        if entry is None or not entry.enabled:
            return None
        descriptor = _ppm.get_active_adapter_descriptor(provider_id)
        if descriptor is None:
            return None
    except Exception as exc:  # noqa: BLE001
        logger.debug(
            "Could not read package descriptor for %r: %s", provider_id, exc
        )
        return None

    return {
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


def _from_provider_package(
    provider_id: str, vault: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """Resolve credentials for an installed Provider Package.

    Mirrors ``dispatcher.py`` exactly so that a delegated child sees the
    same ``ConnectionContext`` the parent would have seen:

      * Every connection field (``credentials``, ``scope``,
        ``verify_ssl``, ``ca_bundle_path``, package-specific keys) is
        forwarded under ``_peldrun_extra_fields``.
      * ``_inject_installed_certificates`` fills an empty
        ``ca_bundle_path`` from the certificates directory when the
        package ships an installed root CA — same auto-injection the
        parent path performs (see dispatcher.py: "[BRIDGE] Injected
        ca_bundle_path for plugin '...'").

    Without this, package children fall back to the plugin's default
    trust store (``"verification ON via system trust store"``) and fail
    with ``CERTIFICATE_VERIFY_FAILED`` — observed for GigaChat in
    production, where the parent succeeded (full fields) and the child
    failed (descriptor only).
    """
    connections = vault.get("provider_connections") or []
    if not isinstance(connections, list):
        return None

    active: Optional[Dict[str, Any]] = None
    for c in connections:
        if not isinstance(c, dict):
            continue
        if c.get("provider_package_id") != provider_id:
            continue
        if not (c.get("enabled") and c.get("is_active")):
            continue
        active = c
        break
    if active is None:
        return None

    fields = active.get("fields") or {}
    if not isinstance(fields, dict):
        fields = {}
    else:
        fields = dict(fields)

    # Auto-fill an empty ``ca_bundle_path`` from the certificates
    # directory — the same step the parent's dispatcher performs.
    # Failure here is non-fatal: the raw fields are still forwarded,
    # and ``verify_ssl: false`` (when set) is enough on its own.
    try:
        from omweb.provider_packages.package_manager import (
            provider_package_manager as _ppm,
        )
        from omweb.routers.store.providers import (
            _inject_installed_certificates,
            _try_read_manifest,
        )

        entry = _ppm.get_package(provider_id)
        if entry is not None:
            manifest = _try_read_manifest(provider_id, entry.active_version)
            fields = _inject_installed_certificates(
                provider_id, fields, manifest
            )
    except Exception as exc:  # noqa: BLE001 — logged, non-fatal
        logger.debug(
            "Certificate auto-injection failed for package %r: %s",
            provider_id,
            exc,
        )

    base_url = str(fields.get("base_url") or "").strip() or None
    api_key = str(fields.get("api_key") or "").strip() or "EMPTY"

    plugin_descriptor = _build_plugin_descriptor(provider_id)
    if plugin_descriptor is None:
        return None

    # Everything except base_url/api_key travels to the plugin's
    # ConnectionContext.extra_params. Empty strings are kept only for
    # ``ca_bundle_path`` (the adapter treats "" as "not configured",
    # matching how the parent behaves).
    extra_fields: Dict[str, Any] = {}
    for k, v in fields.items():
        if k in ("base_url", "api_key"):
            continue
        if v is None:
            continue
        if v == "" and k != "ca_bundle_path":
            continue
        extra_fields[k] = v

    return {
        "provider": provider_id,
        "provider_name": active.get("name") or provider_id,
        "base_url": base_url,
        "api_key": api_key,
        "_peldrun_plugin": plugin_descriptor,
        "_peldrun_extra_fields": extra_fields,
    }


def _from_cloud_vault(
    provider_id: str, vault: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    clouds = vault.get("cloud_vault") or []
    if not isinstance(clouds, list):
        return None
    for cp in clouds:
        if not isinstance(cp, dict):
            continue
        cp_id = cp.get("id") or cp.get("providerId")
        if cp_id != provider_id:
            continue
        return {
            "provider": str(cp_id),
            "provider_name": cp.get("name") or str(cp_id),
            "base_url": (
                str(cp.get("baseUrl") or cp.get("base_url") or "").strip()
                or None
            ),
            "api_key": (
                str(cp.get("apiKey") or cp.get("api_key") or "").strip()
                or "EMPTY"
            ),
        }
    return None


def _from_custom_endpoints(
    provider_id: str, vault: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    customs = vault.get("custom_endpoints") or []
    if not isinstance(customs, list):
        return None
    for ce in customs:
        if not isinstance(ce, dict):
            continue
        ce_id = ce.get("providerId") or ce.get("id")
        if ce_id != provider_id:
            continue
        return {
            "provider": str(ce_id),
            "provider_name": ce.get("name") or str(ce_id),
            "base_url": (
                str(ce.get("baseUrl") or ce.get("base_url") or "").strip()
                or None
            ),
            "api_key": (
                str(ce.get("apiKey") or ce.get("api_key") or "").strip()
                or "EMPTY"
            ),
        }
    return None


def _from_local_engine(
    provider_id: str, vault: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """Resolve LM Studio / Ollama local-engine credentials.

    An "EMPTY" api_key is the OpenAI SDK idiom for "no auth required".
    LM Studio and Ollama accept any bearer value; the SDK rejects a
    truly empty Authorization header.
    """
    if provider_id in ("lmstudio", "lm_studio", "lm-studio"):
        lm = vault.get("lmstudio_vault")
        if isinstance(lm, dict):
            return {
                "provider": "lmstudio",
                "provider_name": "LM Studio",
                "base_url": (
                    str(lm.get("baseUrl") or "").strip()
                    or "http://127.0.0.1:1234/v1"
                ),
                "api_key": str(lm.get("apiKey") or "").strip() or "EMPTY",
            }
    if provider_id == "ollama":
        ol = vault.get("ollama_vault")
        if isinstance(ol, dict):
            return {
                "provider": "ollama",
                "provider_name": "Ollama",
                "base_url": (
                    str(ol.get("baseUrl") or "").strip()
                    or "http://127.0.0.1:11434/v1"
                ),
                "api_key": str(ol.get("apiKey") or "").strip() or "EMPTY",
            }
    return None


# Resolver chain — order matches config_rtr._resolve_provider_for_model.
_RESOLVERS: tuple[
    Callable[[str, Dict[str, Any]], Optional[Dict[str, Any]]], ...
] = (
    _from_provider_package,
    _from_cloud_vault,
    _from_custom_endpoints,
    _from_local_engine,
)


def resolve_provider_credentials(provider_id: str) -> Dict[str, Any]:
    """Return the ``llm_config``-shaped dict for ``provider_id``.

    The returned dict always carries ``provider``, ``provider_name``,
    ``base_url``, and ``api_key``. Provider Packages additionally carry
    ``_peldrun_plugin`` so the runtime loads the correct adapter.

    Raises ``CredentialsNotFound`` when no stored entry matches.
    """
    pid = str(provider_id or "").strip()
    if not pid:
        raise CredentialsNotFound("provider_id is empty")

    vault = _read_vault()

    for resolver in _RESOLVERS:
        resolved = resolver(pid, vault)
        if resolved is not None:
            return resolved

    raise CredentialsNotFound(
        f"No stored credentials for provider {pid!r}. Configure the "
        "provider in Settings > Models before using it for delegation."
    )
