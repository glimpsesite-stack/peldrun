# backend/omweb/automation/connectors/supervisor.py

"""High-level connector lifecycle supervisor.

Wraps ``ConnectorRuntimePort`` with the validation and policy
concerns the raw runtime does not know about:

1. **Contract validation.** Before spawning, verify that the
   manifest's ``api_contract`` is still in
   ``SUPPORTED_API_CONTRACTS``. A package that was valid when it
   was installed may become unsupported after an Automation
   upgrade -- this check catches that drift before the process
   starts, giving the operator a clean error instead of a
   mysterious runtime failure.

2. **Source hash verification.** Compare the manifest's current
   on-disk ``source_hash`` (from ``ConnectorRegistry``) with the
   hash that was persisted at install time. A mismatch means the
   manifest was edited after installation -- refuse to launch.

3. **Permission gate.** A connector declares
   ``network_permission`` / ``filesystem_permission`` in its
   manifest. The supervisor accepts an ``approved_permissions``
   dict describing what the operator has actually authorized and
   refuses to launch if the manifest requires more than that. This
   is the plan §24 rule: "لا نعتبر وجود Permission في Manifest
   دليلاً على أن الحزمة آمنة."

4. **Restart bookkeeping.** The supervisor tracks a per-package
   restart counter with exponential backoff. A connector that
   crashes on every start is not retried forever.

The actual process spawning lives in ``ConnectorRuntimePort``
(``adapters/connector_runtime/subprocess_runtime.py``). The
supervisor never touches ``asyncio.subprocess`` directly.

Design invariants:

* **One process per (package_key, version).** Phase 10 MVP does
  not support running multiple connections on the same package
  version. Multi-connection support requires the connector to
  expose an ``add_connection`` RPC, which the bundled packages
  do not yet implement. This is documented in the port and
  repeated here so the assumption is not lost between files.

* **Backoff state is in-memory only.** A restart counter
  survives across ``ensure_running`` calls within a single
  process lifetime. It does NOT survive a service restart. That
  is deliberate -- a service restart is assumed to be an
  operator action (or a crash recovery), and the counters
  should reset.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from omweb.automation.connectors.manifest import (
    SUPPORTED_API_CONTRACTS,
    Manifest,
)
from omweb.automation.ports.connector_runtime import (
    ConnectorRuntimePort,
    ProcessInfo,
)


logger = logging.getLogger(
    "omweb.automation.connectors.supervisor"
)


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class SupervisorError(Exception):
    """Base class for supervisor-level errors."""


class ContractMismatchError(SupervisorError):
    """Raised when the manifest's api_contract is no longer supported."""

    def __init__(
        self, *, package_key: str, version: str, api_contract: str
    ) -> None:
        super().__init__(
            f"connector {package_key}@{version} declares "
            f"unsupported api_contract {api_contract!r}; "
            f"supported: {sorted(SUPPORTED_API_CONTRACTS)}"
        )
        self.package_key = package_key
        self.version = version
        self.api_contract = api_contract


class SourceHashMismatchError(SupervisorError):
    """Raised when the on-disk manifest hash does not match the installed hash."""

    def __init__(
        self,
        *,
        package_key: str,
        version: str,
        expected: str,
        actual: str,
    ) -> None:
        super().__init__(
            f"connector {package_key}@{version} manifest was "
            f"modified after installation "
            f"(installed hash={expected!r}, on-disk hash={actual!r})"
        )
        self.package_key = package_key
        self.version = version
        self.expected = expected
        self.actual = actual


class PermissionDeniedError(SupervisorError):
    """Raised when a connector requires permissions the operator has not granted."""

    def __init__(
        self,
        *,
        package_key: str,
        version: str,
        denied: tuple[str, ...],
    ) -> None:
        super().__init__(
            f"connector {package_key}@{version} requires "
            f"permissions the operator has not granted: "
            f"{list(denied)}"
        )
        self.package_key = package_key
        self.version = version
        self.denied = denied


class RestartBackoffError(SupervisorError):
    """Raised when a connector has crashed too many times in a short window."""

    def __init__(
        self,
        *,
        package_key: str,
        version: str,
        restart_count: int,
        backoff_seconds: float,
    ) -> None:
        super().__init__(
            f"connector {package_key}@{version} exceeded restart "
            f"budget ({restart_count} restarts within backoff "
            f"window); refusing to start for another "
            f"{backoff_seconds:.1f}s"
        )
        self.package_key = package_key
        self.version = version
        self.restart_count = restart_count
        self.backoff_seconds = backoff_seconds


# ---------------------------------------------------------------------------
# DTO
# ---------------------------------------------------------------------------


@dataclass
class _BackoffState:
    """Per-package restart tracking (mutable, hence not frozen)."""

    restart_count: int = 0
    next_allowed_start_monotonic: float = 0.0
    last_error: str | None = None
    errors: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Supervisor
# ---------------------------------------------------------------------------


class ConnectorSupervisor:
    """Validates, gates, and supervises connector processes."""

    _BASE_BACKOFF_SECONDS = 2.0
    _MAX_BACKOFF_SECONDS = 300.0
    _MAX_RESTARTS_IN_WINDOW = 5

    def __init__(
        self,
        *,
        runtime: ConnectorRuntimePort,
        approved_permissions: dict[str, dict[str, bool]] | None = None,
    ) -> None:
        """Construct a supervisor around the given runtime.

        Args:
            runtime: The concrete ``ConnectorRuntimePort``
                implementation (typically ``SubprocessRuntime``).
            approved_permissions: Optional per-package permission
                grants. Shape:
                ``{package_key: {"network": bool, "filesystem": bool}}``.
                When a package is missing from the dict, its
                permission requirements are DENIED by default --
                the operator must grant them explicitly. This is
                the fail-closed default the plan §24 mandates.
        """
        self._runtime = runtime
        self._approved: dict[str, dict[str, bool]] = dict(
            approved_permissions or {}
        )
        self._backoff: dict[tuple[str, str], _BackoffState] = {}

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def ensure_running(
        self,
        *,
        manifest: Manifest,
        source_hash: str,
        installed_source_hash: str | None = None,
        connection_config: dict[str, Any],
    ) -> ProcessInfo:
        """Validate the manifest and start (or return) the process.

        Args:
            manifest: Parsed manifest from the registry.
            source_hash: The on-disk manifest hash (from registry).
            installed_source_hash: The hash recorded at install
                time, from ``connector_packages.source_hash``.
                When provided and mismatched, launch is refused.
                ``None`` skips the check -- used for bundled
                packages, which are installed by Automation itself
                and have no separate install-time record.
            connection_config: Opaque config dict forwarded to the
                connector's ``initialize`` RPC. Shape is
                connector-specific; the supervisor does not
                interpret it.

        Raises:
            ContractMismatchError, SourceHashMismatchError,
            PermissionDeniedError, RestartBackoffError, or any
            error raised by the underlying runtime.
        """
        self._validate_contract(manifest)
        if installed_source_hash is not None:
            self._validate_source_hash(
                manifest=manifest,
                expected=installed_source_hash,
                actual=source_hash,
            )
        self._check_permissions(manifest)
        self._check_backoff(manifest)

        key = (manifest.package_key, manifest.version)
        try:
            info = await self._runtime.start(
                package_key=manifest.package_key,
                version=manifest.version,
                entry_point=manifest.runtime_entry_point,
                connection_config=connection_config,
            )
        except Exception as exc:
            state = self._backoff.setdefault(
                key, _BackoffState()
            )
            state.restart_count += 1
            state.last_error = str(exc)
            state.errors.append(str(exc))
            backoff = min(
                self._BASE_BACKOFF_SECONDS
                * (2 ** (state.restart_count - 1)),
                self._MAX_BACKOFF_SECONDS,
            )
            state.next_allowed_start_monotonic = (
                time.monotonic() + backoff
            )
            logger.warning(
                "connector.start.failed",
                extra={
                    "package_key": manifest.package_key,
                    "version": manifest.version,
                    "restart_count": state.restart_count,
                    "backoff_seconds": backoff,
                    "error": str(exc),
                },
            )
            raise

        # Success resets the counter -- the process made it past
        # spawn and the initialize handshake.
        state = self._backoff.get(key)
        if state is not None:
            state.restart_count = 0
            state.next_allowed_start_monotonic = 0.0
        return info

    async def ensure_stopped(
        self, *, package_key: str, version: str
    ) -> None:
        """Stop the process for ``(package_key, version)`` if running."""
        await self._runtime.stop(
            package_key=package_key, version=version
        )

    async def restart(
        self,
        *,
        manifest: Manifest,
        source_hash: str,
        installed_source_hash: str | None = None,
        connection_config: dict[str, Any],
    ) -> ProcessInfo:
        """Stop then start, preserving all validation gates."""
        await self.ensure_stopped(
            package_key=manifest.package_key,
            version=manifest.version,
        )
        return await self.ensure_running(
            manifest=manifest,
            source_hash=source_hash,
            installed_source_hash=installed_source_hash,
            connection_config=connection_config,
        )

    async def health(
        self, *, package_key: str, version: str
    ) -> bool:
        """Delegate to the runtime's health probe."""
        return await self._runtime.health(
            package_key=package_key, version=version
        )

    async def is_running(
        self, *, package_key: str, version: str
    ) -> bool:
        return await self._runtime.is_running(
            package_key=package_key, version=version
        )

    async def stop_all(self) -> None:
        """Stop every running connector process (called on shutdown)."""
        await self._runtime.stop_all()

    def grant_permissions(
        self,
        *,
        package_key: str,
        network: bool,
        filesystem: bool,
    ) -> None:
        """Record an operator's permission decision for a package.

        Callers are expected to prompt the user before invoking
        this. The supervisor never grants permissions on its own.
        """
        self._approved[package_key] = {
            "network": bool(network),
            "filesystem": bool(filesystem),
        }

    def revoke_permissions(self, *, package_key: str) -> None:
        self._approved.pop(package_key, None)

    # ------------------------------------------------------------------
    # Validation steps
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_contract(manifest: Manifest) -> None:
        if manifest.api_contract not in SUPPORTED_API_CONTRACTS:
            raise ContractMismatchError(
                package_key=manifest.package_key,
                version=manifest.version,
                api_contract=manifest.api_contract,
            )

    @staticmethod
    def _validate_source_hash(
        *,
        manifest: Manifest,
        expected: str,
        actual: str,
    ) -> None:
        if expected != actual:
            raise SourceHashMismatchError(
                package_key=manifest.package_key,
                version=manifest.version,
                expected=expected,
                actual=actual,
            )

    def _check_permissions(self, manifest: Manifest) -> None:
        granted = self._approved.get(manifest.package_key, {})
        denied: list[str] = []
        if manifest.network_permission and not granted.get(
            "network", False
        ):
            denied.append("network")
        if manifest.filesystem_permission and not granted.get(
            "filesystem", False
        ):
            denied.append("filesystem")
        if denied:
            raise PermissionDeniedError(
                package_key=manifest.package_key,
                version=manifest.version,
                denied=tuple(denied),
            )

    def _check_backoff(self, manifest: Manifest) -> None:
        key = (manifest.package_key, manifest.version)
        state = self._backoff.get(key)
        if state is None:
            return
        if state.restart_count >= self._MAX_RESTARTS_IN_WINDOW:
            wait_until = state.next_allowed_start_monotonic
            now = time.monotonic()
            if now < wait_until:
                raise RestartBackoffError(
                    package_key=manifest.package_key,
                    version=manifest.version,
                    restart_count=state.restart_count,
                    backoff_seconds=wait_until - now,
                )
            # Backoff window elapsed -- reset so the next attempt
            # is allowed. The counter itself is NOT reset here --
            # only a successful start resets it.
            state.next_allowed_start_monotonic = 0.0


__all__ = [
    "ConnectorSupervisor",
    "ContractMismatchError",
    "PermissionDeniedError",
    "RestartBackoffError",
    "SourceHashMismatchError",
    "SupervisorError",
]
