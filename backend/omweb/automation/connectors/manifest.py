# backend/omweb/automation/connectors/manifest.py

"""Connector manifest schema, parser, and validator.

A ``Manifest`` is the contract between a connector package and
the Automation host. It declares what the package can do
(capabilities), what it needs from the host (permissions), and
how the host should load it (runtime). The host validates every
manifest on install and refuses anything that does not match
``SUPPORTED_API_CONTRACT``.

Design rules
------------

1. **Parsing is strict.** Unknown top-level keys are rejected.
   This forces the manifest format to evolve through a versioned
   ``api_contract`` bump, not by silently accumulating fields.

2. **Capabilities are declared, not implied.** A connector that
   does not list ``message.send`` in ``outbound_actions`` cannot
   be dispatched to ``send`` -- the host checks the manifest,
   not the connector's Python code.

3. **Permissions are declared per-resource.** v1 supports
   ``network`` (outbound network access) and ``filesystem``
   (read/write outside the package dir). A connector that needs
   neither cannot be granted access by a bug in the host -- the
   host denies by default and only enables what the manifest
   requests *and* the operator approved (see ADR-024 for the
   approval flow, Phase 10 batch 3).

4. **Parsing produces a frozen DTO.** The raw manifest dict is
   preserved (``Manifest.raw``) so that re-serialization is
   lossless; a future schema addition is a new field on the DTO,
   not a mutation of the raw dict.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any


# ---------------------------------------------------------------------------
# Supported contract versions and runtime kinds
# ---------------------------------------------------------------------------


SUPPORTED_API_CONTRACTS: frozenset[str] = frozenset(
    {"peldrun.connector.v1"}
)

SUPPORTED_RUNTIME_TYPES: frozenset[str] = frozenset({"python"})

SUPPORTED_AUTH_TYPES: frozenset[str] = frozenset(
    {
        "none",
        "bot_token",
        "oauth2",
        "api_key",
        "username_password",
        "custom",
    }
)

SUPPORTED_MODES: frozenset[str] = frozenset(
    {"polling", "webhook", "manual", "none"}
)


_PACKAGE_KEY_RE = re.compile(r"^[a-z][a-z0-9_-]{0,59}$")
_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z\.\-_]{0,39}$")
_ENTRY_POINT_RE = re.compile(
    r"^[a-zA-Z_][\w\.]*:[a-zA-Z_][\w\.]*$"
)


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class ManifestValidationError(Exception):
    """Raised when a manifest fails any validation rule.

    ``field`` names the top-level or nested key that failed, so
    the operator can fix the manifest without reading a stack
    trace. ``reason`` is a one-sentence human message.
    """

    def __init__(self, *, field: str, reason: str) -> None:
        super().__init__(f"manifest.{field}: {reason}")
        self.field = field
        self.reason = reason


# ---------------------------------------------------------------------------
# DTO
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Manifest:
    """Frozen, validated view of a raw manifest dict."""

    package_key: str
    version: str
    name: str
    api_contract: str
    runtime_type: str
    runtime_entry_point: str
    auth_type: str
    inbound_events: tuple[str, ...]
    outbound_actions: tuple[str, ...]
    modes: tuple[str, ...]
    network_permission: bool
    filesystem_permission: bool
    raw: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def parse_manifest(raw: Any) -> Manifest:
    """Validate ``raw`` and return a typed ``Manifest``.

    Raises ``ManifestValidationError`` on any rule violation.
    """
    if not isinstance(raw, dict):
        raise ManifestValidationError(
            field="<root>",
            reason=(
                f"must be a JSON object, got "
                f"{type(raw).__name__}"
            ),
        )

    _reject_unknown_top_level_keys(raw)

    package_key = _require_str(
        raw, "id", field="id", pattern=_PACKAGE_KEY_RE
    )
    version = _require_str(
        raw, "version", field="version", pattern=_VERSION_RE
    )
    name = _require_str(raw, "name", field="name")

    api_contract = _require_str(
        raw, "api_contract", field="api_contract"
    )
    if api_contract not in SUPPORTED_API_CONTRACTS:
        raise ManifestValidationError(
            field="api_contract",
            reason=(
                f"unsupported contract {api_contract!r}; "
                f"supported: "
                f"{sorted(SUPPORTED_API_CONTRACTS)}"
            ),
        )

    runtime = _require_dict(raw, "runtime", field="runtime")
    runtime_type = _require_str(
        runtime, "type", field="runtime.type"
    )
    if runtime_type not in SUPPORTED_RUNTIME_TYPES:
        raise ManifestValidationError(
            field="runtime.type",
            reason=(
                f"unsupported runtime type {runtime_type!r}; "
                f"supported: "
                f"{sorted(SUPPORTED_RUNTIME_TYPES)}"
            ),
        )
    entry_point = _require_str(
        runtime,
        "entry_point",
        field="runtime.entry_point",
        pattern=_ENTRY_POINT_RE,
    )

    auth = _require_dict(raw, "auth", field="auth")
    auth_type = _require_str(auth, "type", field="auth.type")
    if auth_type not in SUPPORTED_AUTH_TYPES:
        raise ManifestValidationError(
            field="auth.type",
            reason=(
                f"unsupported auth type {auth_type!r}; "
                f"supported: {sorted(SUPPORTED_AUTH_TYPES)}"
            ),
        )

    capabilities = _require_dict(
        raw, "capabilities", field="capabilities"
    )
    inbound_events = _require_str_list(
        capabilities,
        "inbound_events",
        field="capabilities.inbound_events",
        allow_empty=True,
    )
    outbound_actions = _require_str_list(
        capabilities,
        "outbound_actions",
        field="capabilities.outbound_actions",
        allow_empty=True,
    )
    modes = _require_str_list(
        capabilities,
        "modes",
        field="capabilities.modes",
        allow_empty=False,
    )
    for mode in modes:
        if mode not in SUPPORTED_MODES:
            raise ManifestValidationError(
                field="capabilities.modes",
                reason=(
                    f"unsupported mode {mode!r}; supported: "
                    f"{sorted(SUPPORTED_MODES)}"
                ),
            )

    permissions = _require_dict(
        raw, "permissions", field="permissions"
    )
    network = _require_bool(
        permissions, "network", field="permissions.network"
    )
    filesystem = _require_bool(
        permissions,
        "filesystem",
        field="permissions.filesystem",
    )

    return Manifest(
        package_key=package_key,
        version=version,
        name=name,
        api_contract=api_contract,
        runtime_type=runtime_type,
        runtime_entry_point=entry_point,
        auth_type=auth_type,
        inbound_events=tuple(inbound_events),
        outbound_actions=tuple(outbound_actions),
        modes=tuple(modes),
        network_permission=network,
        filesystem_permission=filesystem,
        raw=dict(raw),
    )


def manifest_from_json(payload: str) -> Manifest:
    """Parse a JSON string into a ``Manifest``."""
    try:
        raw = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise ManifestValidationError(
            field="<root>",
            reason=f"invalid JSON: {exc}",
        ) from exc
    return parse_manifest(raw)


def manifest_to_json(manifest: Manifest) -> str:
    """Serialize a ``Manifest`` back to canonical JSON.

    Uses ``sort_keys=True`` and compact separators so that two
    semantically-equal manifests produce byte-identical output --
    important for the ``connector_packages.source_hash`` contract.
    """
    return json.dumps(
        manifest.raw,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


_KNOWN_TOP_LEVEL = frozenset(
    {
        "id",
        "name",
        "version",
        "api_contract",
        "runtime",
        "auth",
        "capabilities",
        "permissions",
    }
)


def _reject_unknown_top_level_keys(raw: dict[str, Any]) -> None:
    unknown = set(raw.keys()) - _KNOWN_TOP_LEVEL
    if unknown:
        raise ManifestValidationError(
            field="<root>",
            reason=(
                f"unknown top-level keys: {sorted(unknown)}; "
                f"allowed: {sorted(_KNOWN_TOP_LEVEL)}"
            ),
        )


def _require_str(
    container: dict[str, Any],
    key: str,
    *,
    field: str,
    pattern: re.Pattern[str] | None = None,
) -> str:
    value = container.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ManifestValidationError(
            field=field,
            reason="must be a non-empty string",
        )
    value = value.strip()
    if pattern is not None and not pattern.match(value):
        raise ManifestValidationError(
            field=field,
            reason=(
                f"does not match pattern "
                f"{pattern.pattern!r}"
            ),
        )
    return value


def _require_dict(
    container: dict[str, Any], key: str, *, field: str
) -> dict[str, Any]:
    value = container.get(key)
    if not isinstance(value, dict):
        raise ManifestValidationError(
            field=field,
            reason=(
                f"must be a JSON object, got "
                f"{type(value).__name__}"
            ),
        )
    return value


def _require_bool(
    container: dict[str, Any], key: str, *, field: str
) -> bool:
    value = container.get(key)
    if not isinstance(value, bool):
        raise ManifestValidationError(
            field=field,
            reason=(
                f"must be a boolean, got "
                f"{type(value).__name__}"
            ),
        )
    return value


def _require_str_list(
    container: dict[str, Any],
    key: str,
    *,
    field: str,
    allow_empty: bool,
) -> list[str]:
    value = container.get(key)
    if not isinstance(value, list):
        raise ManifestValidationError(
            field=field,
            reason=(
                f"must be a JSON array, got "
                f"{type(value).__name__}"
            ),
        )
    if not allow_empty and not value:
        raise ManifestValidationError(
            field=field,
            reason="must not be empty",
        )
    result: list[str] = []
    for i, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise ManifestValidationError(
                field=f"{field}[{i}]",
                reason="must be a non-empty string",
            )
        result.append(item.strip())
    return result


__all__ = [
    "Manifest",
    "ManifestValidationError",
    "SUPPORTED_API_CONTRACTS",
    "SUPPORTED_AUTH_TYPES",
    "SUPPORTED_MODES",
    "SUPPORTED_RUNTIME_TYPES",
    "manifest_from_json",
    "manifest_to_json",
    "parse_manifest",
]
