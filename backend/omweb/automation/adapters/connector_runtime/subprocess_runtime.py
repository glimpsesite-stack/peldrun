# backend/omweb/automation/adapters/connector_runtime/subprocess_runtime.py

"""``ConnectorRuntimePort`` backed by ``asyncio.subprocess``.

Spawns each connector as a separate Python process, communicates
with it over STDIO using the line-delimited JSON-RPC 2.0 codec
from ``connectors/rpc.py``, and manages the process lifecycle
(start, stop, health, liveness).

Design invariants:

1. **One in-flight call per process.** Each spawned process gets
   its own ``asyncio.Lock`` guarding stdin writes and stdout
   reads. Concurrent callers serialize on this lock. This is the
   simplest correct design -- parallel calls would require
   multiplexing request ids, which is not worth the complexity
   when connectors handle one inbound message at a time anyway.

2. **Stdout read is line-buffered via ``StreamReader``.**
   ``readline()`` returns the first ``\\n`` or EOF. No custom
   buffering is needed.

3. **A timeout kills the process.** If a ``call`` exceeds its
   timeout, we cannot safely continue -- the child may have sent
   a response *after* the timeout, which would then corrupt the
   next read. The runtime terminates the process and raises
   ``ConnectorRpcTimeoutError``. The next ``start`` respawns.

4. **Stderr is drained continuously.** Every process gets a
   background task that reads its stderr line by line and logs
   each line at DEBUG. Without this, a chatty child fills its
   stderr pipe buffer (~64 KB on Windows) and blocks forever.

5. **Zombie prevention.** ``stop`` always reaps the process
   (``wait()``). ``stop_all`` is called on service shutdown so
   no orphaned children remain after the host exits.

6. **``connection_config`` is opaque.** The runtime forwards it
   verbatim to the connector's ``initialize`` RPC. The shape is
   connector-specific -- see the port's docstring.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from omweb.automation.connectors.rpc import (
    RpcProtocolError,
    decode_response,
    encode_request,
)
from omweb.automation.ports.connector_runtime import (
    ConnectorNotRunningError,
    ConnectorRpcTimeoutError,
    ConnectorStartupError,
    ProcessInfo,
    RpcResponse,
)


logger = logging.getLogger(
    "omweb.automation.adapters.connector_runtime.subprocess"
)


# ---------------------------------------------------------------------------
# Internal handle
# ---------------------------------------------------------------------------


@dataclass
class _ProcessHandle:
    """Runtime state for one spawned connector process."""

    process: asyncio.subprocess.Process
    info: ProcessInfo
    lock: asyncio.Lock
    stderr_task: asyncio.Task[None]


# ---------------------------------------------------------------------------
# Runner module path
# ---------------------------------------------------------------------------


# The runner module is shipped as part of the connector SDK
# (``peldrun_connector_sdk``). It reads ``PELDRUN_CONNECTOR_ENTRY``
# from the environment, imports the module:class it names, and
# drives the JSON-RPC loop on stdin/stdout. The runner lives in a
# separate package so that installed third-party connectors do
# not need to depend on ``omweb``.
# The runner module is shipped as part of the automation package
# itself. It is invoked as ``python -m <module>`` so the child
# process inherits a full importable path to ``omweb`` from the
# parent's ``sys.path``.
#
# A future iteration will extract this into a standalone
# ``peldrun-connector-sdk`` PyPI package so third-party connectors
# do not need to depend on ``omweb``. For Phase 10 MVP, keeping it
# inside the automation tree avoids a circular dependency between
# the SDK and the runtime that would slow down the child process
# startup (it would need to import every automation module that
# happens to be at the top of the import chain).
_RUNNER_MODULE = "omweb.automation.connectors.runner"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _utcnow_iso() -> str:
    return (
        datetime.now(tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _log_stderr_line(
    package_key: str, version: str, line: bytes
) -> None:
    """Log a single stderr line from the child process."""
    try:
        text = line.decode("utf-8", errors="replace").rstrip()
    except Exception:
        text = repr(line)
    if not text:
        return
    logger.debug(
        "connector.stderr",
        extra={
            "package_key": package_key,
            "version": version,
            "line": text,
        },
    )


# ---------------------------------------------------------------------------
# Runtime
# ---------------------------------------------------------------------------


class SubprocessRuntime:
    """``ConnectorRuntimePort`` implementation using subprocesses."""

    _INITIALIZE_TIMEOUT_SECONDS = 30
    _SHUTDOWN_TIMEOUT_SECONDS = 5
    _TERMINATE_TIMEOUT_SECONDS = 5
    _KILL_TIMEOUT_SECONDS = 3

    def __init__(self) -> None:
        self._processes: dict[tuple[str, str], _ProcessHandle] = {}
        self._registry_lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(
        self,
        *,
        package_key: str,
        version: str,
        entry_point: str,
        connection_config: dict[str, Any],
    ) -> ProcessInfo:
        async with self._registry_lock:
            existing = self._processes.get((package_key, version))
            if existing is not None:
                if existing.process.returncode is None:
                    return existing.info
                # Process died; drop the stale handle and respawn.
                await self._cleanup_handle(existing)
                self._processes.pop(
                    (package_key, version), None
                )

            handle = await self._spawn(
                package_key=package_key,
                version=version,
                entry_point=entry_point,
                connection_config=connection_config,
            )
            self._processes[(package_key, version)] = handle
            return handle.info

    async def stop(
        self, *, package_key: str, version: str
    ) -> None:
        async with self._registry_lock:
            handle = self._processes.pop(
                (package_key, version), None
            )
        if handle is None:
            return
        await self._shutdown_handle(handle)

    async def stop_all(self) -> None:
        async with self._registry_lock:
            handles = list(self._processes.values())
            self._processes.clear()
        for handle in handles:
            await self._shutdown_handle(handle)

    # ------------------------------------------------------------------
    # Observation
    # ------------------------------------------------------------------

    async def is_running(
        self, *, package_key: str, version: str
    ) -> bool:
        handle = self._processes.get((package_key, version))
        if handle is None:
            return False
        return handle.process.returncode is None

    async def health(
        self, *, package_key: str, version: str
    ) -> bool:
        if not await self.is_running(
            package_key=package_key, version=version
        ):
            return False
        try:
            response = await self.call(
                package_key=package_key,
                version=version,
                method="health",
                params={},
                timeout_seconds=10,
            )
        except Exception:
            return False
        ok = response.result.get("ok", False)
        return bool(ok)

    # ------------------------------------------------------------------
    # RPC
    # ------------------------------------------------------------------

    async def call(
        self,
        *,
        package_key: str,
        version: str,
        method: str,
        params: dict[str, Any],
        timeout_seconds: int = 30,
    ) -> RpcResponse:
        if timeout_seconds <= 0:
            raise ValueError(
                "timeout_seconds must be positive."
            )
        handle = self._processes.get((package_key, version))
        if handle is None or handle.process.returncode is not None:
            raise ConnectorNotRunningError(
                f"connector {package_key}@{version} is not running."
            )

        request_id = uuid.uuid4().hex
        line = encode_request(
            request_id=request_id,
            method=method,
            params=params,
        )

        async with handle.lock:
            # Re-check after acquiring the lock: another caller
            # may have killed the process between our check and
            # our turn.
            if handle.process.returncode is not None:
                raise ConnectorNotRunningError(
                    f"connector {package_key}@{version} died "
                    f"while awaiting its turn."
                )
            stdin = handle.process.stdin
            stdout = handle.process.stdout
            if stdin is None or stdout is None:
                raise ConnectorNotRunningError(
                    f"connector {package_key}@{version} has no "
                    f"open stdin/stdout."
                )

            try:
                stdin.write(line)
                await stdin.drain()
            except (BrokenPipeError, ConnectionResetError) as exc:
                # Child died before we could write.
                raise ConnectorNotRunningError(
                    f"connector {package_key}@{version} closed "
                    f"stdin (process exited): {exc}"
                ) from exc

            try:
                raw = await asyncio.wait_for(
                    stdout.readline(),
                    timeout=timeout_seconds,
                )
            except asyncio.TimeoutError as exc:
                # Timeout: kill the process to avoid desync on the
                # next call. The next start() will respawn.
                await self._terminate(handle)
                raise ConnectorRpcTimeoutError(
                    f"connector {package_key}@{version} did not "
                    f"respond to {method!r} within "
                    f"{timeout_seconds}s; process terminated."
                ) from exc

            if not raw:
                # EOF -- child died without sending a response.
                raise ConnectorNotRunningError(
                    f"connector {package_key}@{version} closed "
                    f"stdout before responding to {method!r}."
                )

            try:
                return decode_response(
                    raw_line=raw,
                    expected_request_id=request_id,
                )
            except RpcProtocolError as exc:
                # Wire is corrupt; kill the process, do not
                # attempt to continue.
                await self._terminate(handle)
                raise ConnectorRpcTimeoutError(
                    f"connector {package_key}@{version} sent a "
                    f"protocol-invalid response; process "
                    f"terminated. Reason: {exc.reason}"
                ) from exc

    # ------------------------------------------------------------------
    # Internal spawn / shutdown
    # ------------------------------------------------------------------

    async def _spawn(
        self,
        *,
        package_key: str,
        version: str,
        entry_point: str,
        connection_config: dict[str, Any],
    ) -> _ProcessHandle:
        # Validate the entry_point before spawning -- a caller bug
        # would otherwise produce a child process that exits with
        # code 1 and a stderr line ("PELDRUN_CONNECTOR_ENTRY must
        # be 'module:Class'"), which is noisy and slow to debug.
        # Raising here keeps the failure fast and structured.
        if not entry_point or ":" not in entry_point:
            raise ConnectorStartupError(
                package_key=package_key,
                version=version,
                reason=(
                    f"entry_point must be 'module:Class', got "
                    f"{entry_point!r}"
                ),
            )
        env = {
            "PELDRUN_CONNECTOR_PACKAGE_KEY": package_key,
            "PELDRUN_CONNECTOR_VERSION": version,
            "PELDRUN_CONNECTOR_ENTRY": entry_point,
        }
        try:
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                _RUNNER_MODULE,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env={
                    **__import__("os").environ,
                    **env,
                },
            )
        except (OSError, FileNotFoundError) as exc:
            raise ConnectorStartupError(
                package_key=package_key,
                version=version,
                reason=f"spawn failed: {exc}",
            ) from exc

        if process.pid is None:
            raise ConnectorStartupError(
                package_key=package_key,
                version=version,
                reason="spawn returned no pid (internal error)",
            )

        stderr_task = asyncio.create_task(
            self._drain_stderr(
                process=process,
                package_key=package_key,
                version=version,
            )
        )
        info = ProcessInfo(
            package_key=package_key,
            version=version,
            pid=process.pid,
            started_at=_utcnow_iso(),
        )
        handle = _ProcessHandle(
            process=process,
            info=info,
            lock=asyncio.Lock(),
            stderr_task=stderr_task,
        )

        # Initial handshake: initialize RPC. If it fails, kill the
        # process and raise ConnectorStartupError.
        try:
            await self._initialize(
                handle=handle,
                package_key=package_key,
                version=version,
                connection_config=connection_config,
            )
        except Exception:
            await self._shutdown_handle(handle)
            raise

        return handle

    async def _initialize(
        self,
        *,
        handle: _ProcessHandle,
        package_key: str,
        version: str,
        connection_config: dict[str, Any],
    ) -> None:
        request_id = uuid.uuid4().hex
        line = encode_request(
            request_id=request_id,
            method="initialize",
            params={
                "package_key": package_key,
                "version": version,
                "connection_config": connection_config,
            },
        )
        stdin = handle.process.stdin
        stdout = handle.process.stdout
        if stdin is None or stdout is None:
            raise ConnectorStartupError(
                package_key=package_key,
                version=version,
                reason="no stdin/stdout pipes",
            )
        try:
            stdin.write(line)
            await stdin.drain()
            raw = await asyncio.wait_for(
                stdout.readline(),
                timeout=self._INITIALIZE_TIMEOUT_SECONDS,
            )
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise ConnectorStartupError(
                package_key=package_key,
                version=version,
                reason=f"initialize write failed: {exc}",
            ) from exc
        except asyncio.TimeoutError as exc:
            raise ConnectorStartupError(
                package_key=package_key,
                version=version,
                reason=(
                    f"initialize did not respond within "
                    f"{self._INITIALIZE_TIMEOUT_SECONDS}s"
                ),
            ) from exc

        if not raw:
            raise ConnectorStartupError(
                package_key=package_key,
                version=version,
                reason="process exited during initialize",
            )
        try:
            decode_response(
                raw_line=raw,
                expected_request_id=request_id,
            )
        except RpcProtocolError as exc:
            raise ConnectorStartupError(
                package_key=package_key,
                version=version,
                reason=f"initialize: {exc.reason}",
            ) from exc
        except Exception as exc:
            # ConnectorRpcError (initialize returned an error object)
            raise ConnectorStartupError(
                package_key=package_key,
                version=version,
                reason=f"initialize rejected: {exc}",
            ) from exc

    async def _shutdown_handle(
        self, handle: _ProcessHandle
    ) -> None:
        process = handle.process
        if process.returncode is not None:
            # Already exited; just cancel the stderr task.
            if not handle.stderr_task.done():
                handle.stderr_task.cancel()
            await self._await_task(handle.stderr_task)
            return

        # Attempt graceful shutdown via RPC.
        try:
            await self._send_shutdown_rpc(handle)
        except Exception as exc:
            logger.debug(
                "connector.shutdown.rpc_failed",
                extra={
                    "package_key": handle.info.package_key,
                    "version": handle.info.version,
                    "error": str(exc),
                },
            )

        # Wait for exit, escalating through terminate/kill.
        try:
            await asyncio.wait_for(
                process.wait(),
                timeout=self._SHUTDOWN_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            await self._terminate(handle)
        finally:
            if not handle.stderr_task.done():
                handle.stderr_task.cancel()
            await self._await_task(handle.stderr_task)

    async def _send_shutdown_rpc(
        self, handle: _ProcessHandle
    ) -> None:
        stdin = handle.process.stdin
        stdout = handle.process.stdout
        if stdin is None or stdout is None:
            return
        request_id = uuid.uuid4().hex
        line = encode_request(
            request_id=request_id,
            method="shutdown",
            params={},
        )
        async with handle.lock:
            try:
                stdin.write(line)
                await stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                return
            try:
                await asyncio.wait_for(
                    stdout.readline(),
                    timeout=self._SHUTDOWN_TIMEOUT_SECONDS,
                )
            except asyncio.TimeoutError:
                return

    async def _terminate(
        self, handle: _ProcessHandle
    ) -> None:
        process = handle.process
        if process.returncode is not None:
            return
        try:
            process.terminate()
        except ProcessLookupError:
            return
        try:
            await asyncio.wait_for(
                process.wait(),
                timeout=self._TERMINATE_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            try:
                process.kill()
            except ProcessLookupError:
                return
            try:
                await asyncio.wait_for(
                    process.wait(),
                    timeout=self._KILL_TIMEOUT_SECONDS,
                )
            except asyncio.TimeoutError:
                logger.error(
                    "connector.kill.failed",
                    extra={
                        "package_key": handle.info.package_key,
                        "version": handle.info.version,
                        "pid": handle.info.pid,
                    },
                )

    async def _cleanup_handle(
        self, handle: _ProcessHandle
    ) -> None:
        if handle.process.returncode is None:
            await self._terminate(handle)
        if not handle.stderr_task.done():
            handle.stderr_task.cancel()
        await self._await_task(handle.stderr_task)

    @staticmethod
    async def _await_task(
        task: asyncio.Task[None],
    ) -> None:
        if task.done():
            try:
                task.result()
            except (asyncio.CancelledError, Exception):
                pass
            return
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass

    @staticmethod
    async def _drain_stderr(
        *,
        process: asyncio.subprocess.Process,
        package_key: str,
        version: str,
    ) -> None:
        stderr = process.stderr
        if stderr is None:
            return
        try:
            while True:
                line = await stderr.readline()
                if not line:
                    return
                _log_stderr_line(package_key, version, line)
        except (asyncio.CancelledError, Exception):
            return


__all__ = ["SubprocessRuntime"]
