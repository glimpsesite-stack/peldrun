# backend/omweb/automation/ports/connector_runtime.py

"""Port: Connector process supervisor and RPC channel.

The Connector Runtime owns the lifecycle of every external
connector process (bundled and installed) and exposes the
low-level JSON-RPC call surface used by Channel adapters and by
the outbox / inbox workers.

Design invariants this port enforces:

1. **At most one running process per ``(package_key, version)``.**
   Connectors may hold exclusive resources -- a Telegram long-
   polling offset, an IMAP folder lock, a WhatsApp session token.
   Duplicated processes would corrupt that state. ``start`` is
   idempotent: a second call for the same key+version returns
   the existing ``ProcessInfo`` instead of spawning another
   process.

2. **Processes run in a separate OS process.** The connector
   code is untrusted (plan §24) and MUST NOT share a process
   with the automation service. This port abstracts that
   boundary -- callers never see a PID they can signal; they
   only see ``ProcessInfo`` snapshots.

3. **RPC is JSON-RPC 2.0 over STDIO or a local IPC channel.**
   Method names are namespaced (``connector.send``,
   ``connector.fetch_inbound``, ``connector.test``). Params
   and results are plain dicts -- serializable across the
   process boundary.

4. **Timeouts are mandatory.** Every ``call`` has a bounded
   timeout. A hung connector must not stall the outbox worker
   indefinitely; the caller decides how to interpret
   ``ConnectorRpcTimeoutError`` (retry vs. mark uncertain).

Failures are expressed as exceptions, not result flags. A
non-zero JSON-RPC error code from the connector is translated
to ``ConnectorRpcError`` with ``code`` and ``message``
preserved for the caller's audit trail.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class ProcessInfo:
    """Snapshot of a running connector process.

    ``started_at`` is an ISO-8601 UTC string (project convention,
    see ``shared.clock.to_iso``). It is informational -- it does
    not participate in any lease or timeout logic.
    """

    package_key: str
    version: str
    pid: int
    started_at: str


@dataclass(frozen=True)
class RpcResponse:
    """Successful RPC result envelope.

    Errors are raised as exceptions; an ``RpcResponse`` is only
    constructed when the connector returned a ``result`` field
    per JSON-RPC 2.0. ``request_id`` mirrors the client-supplied
    id and is used for correlation in structured logs.
    """

    request_id: str
    result: dict[str, Any]


class ConnectorStartupError(Exception):
    """Raised when a connector process cannot be started.

    Typical causes: entry point import failure, missing
    dependency, manifest hash mismatch, port/host permission
    denial. The ``package_key`` and ``version`` are carried so
    the caller can decide whether to disable the connection or
    surface the error to the operator.
    """

    def __init__(
        self,
        *,
        package_key: str,
        version: str,
        reason: str,
    ) -> None:
        super().__init__(
            f"cannot start {package_key}@{version}: {reason}"
        )
        self.package_key = package_key
        self.version = version
        self.reason = reason


class ConnectorNotRunningError(Exception):
    """Raised when ``call`` is issued against a stopped connector."""


class ConnectorRpcError(Exception):
    """Raised when the connector returns a JSON-RPC error object.

    ``code`` is the connector-defined error code (stable string,
    e.g. ``"auth_failed"``, ``"rate_limited"``). ``message`` is
    human-readable. ``data`` carries any structured detail the
    connector chose to attach.
    """

    def __init__(
        self,
        code: str,
        message: str,
        data: Any = None,
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.data = data


class ConnectorRpcTimeoutError(Exception):
    """Raised when ``call`` exceeds its ``timeout_seconds``.

    Distinct from ``ConnectorNotRunningError`` -- a timeout means
    the process accepted the request but did not answer in time.
    The caller MUST treat this as an *uncertain* outcome for any
    side-effectful RPC (a send that timed out might still have
    delivered).
    """


class ConnectorRuntimePort(Protocol):
    """Lifecycle + RPC interface for external connector processes."""

    async def start(
        self,
        *,
        package_key: str,
        version: str,
        entry_point: str,
        connection_config: dict[str, Any],
    ) -> ProcessInfo:
        """Start a connector process for the given package version.

        ``entry_point`` is the ``module:Class`` string the child
        process imports to obtain its connector instance. It comes
        from ``manifest.runtime_entry_point`` -- the caller (the
        supervisor) is responsible for having validated the
        manifest before calling this method. The runtime does NOT
        re-validate the format; it only forwards it into the
        child's ``PELDRUN_CONNECTOR_ENTRY`` environment variable,
        which the SDK runner (``omweb.automation.connectors.
        runner``) reads at startup.

        Idempotent per ``(package_key, version)``: if a process is
        already running, its ``ProcessInfo`` is returned unchanged
        and both ``entry_point`` and ``connection_config`` are
        ignored. Callers that need to apply a config change must
        ``stop`` first.

        Raises ``ConnectorStartupError`` on failure -- including
        when ``entry_point`` is empty or does not contain a
        ``:`` separator. That is a caller bug, but it surfaces
        here as a startup error rather than a mysterious child-
        process exit, so the supervisor's backoff and logging
        paths treat it uniformly.
        """
        ...

    async def stop(
        self, *, package_key: str, version: str
    ) -> None:
        """Gracefully stop a running connector process.

        No-op when the process is not running. Sends SIGTERM and
        waits for the bounded shutdown window before escalating
        to SIGKILL (implementation detail of the adapter).
        """
        ...

    async def is_running(
        self, *, package_key: str, version: str
    ) -> bool:
        """Return ``True`` iff the process for ``(key, version)``
        is alive.

        A process that crashed between calls is NOT considered
        running -- the adapter validates liveness, it does not
        trust the in-memory registry alone.
        """
        ...

    async def health(
        self, *, package_key: str, version: str
    ) -> bool:
        """Ask the connector for its health.

        Returns ``False`` when the process is not running OR when
        the health RPC itself fails. The distinction between
        "process dead" and "process alive but unhealthy" is left
        to the caller (typically the supervisor's health loop),
        which can inspect ``is_running`` separately.
        """
        ...

    async def call(
        self,
        *,
        package_key: str,
        version: str,
        method: str,
        params: dict[str, Any],
        timeout_seconds: int = 30,
    ) -> RpcResponse:
        """Issue a JSON-RPC call to the running connector.

        Raises:

        * ``ConnectorNotRunningError`` -- no live process.
        * ``ConnectorRpcTimeoutError``  -- exceeded timeout.
        * ``ConnectorRpcError``         -- connector returned an
          error object.
        """
        ...

    async def stop_all(self) -> None:
        """Stop every running connector process.

        Called on service shutdown. Idempotent. Must not raise
        if a process is already gone.
        """
        ...
