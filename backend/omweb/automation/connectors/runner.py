# backend/omweb/automation/connectors/runner.py

"""SDK runner for connector child processes.

When the Automation service starts a connector, it spawns:

    python -m omweb.automation.connectors.runner

as a child process and communicates with it over STDIO using the
line-delimited JSON-RPC 2.0 codec from ``connectors/rpc.py``.

The runner is responsible for exactly three things:

1. **Loading the connector.** It reads ``PELDRUN_CONNECTOR_ENTRY``
   from the environment, imports the module:class it names, and
   instantiates the connector (no arguments). A missing or broken
   entry point is fatal -- the runner exits with a non-zero code
   so the host sees the failure immediately.

2. **Driving the RPC loop.** It reads one line at a time from
   stdin, dispatches to the connector, and writes one line at a
   time to stdout.

3. **Translating between wire and connector methods.** The wire
   method names are namespaced (``connector.send``); the
   connector methods are plain (``send``). The runner strips the
   ``connector.`` prefix and also handles the three lifecycle
   methods (``initialize``, ``health``, ``shutdown``) uniformly.

Design invariants:

1. **The runner has no knowledge of specific connectors.** It
   duck-types: any object with a ``send`` method is a valid
   connector, any object with ``initialize`` / ``health`` /
   ``shutdown`` optionally implements lifecycle hooks.

2. **Errors are always serialized back as JSON-RPC error
   objects.** An exception inside a connector method becomes a
   ``{code, message, data?}`` error response -- the host's
   ``ConnectorRpcError`` handles it uniformly. Protocol errors
   (unparseable lines) become JSON-RPC errors with a ``null``
   id, per the spec.

3. **Notifications get no response.** A request with no ``id``
   field is a notification. The runner dispatches it but does
   not write anything back.

4. **``initialize`` is idempotent.** A connector that ignores it
   is fine. A connector that implements it may set internal
   state once.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import os
import sys
from typing import Any

# ---------------------------------------------------------------------------
# Windows event loop policy
# ---------------------------------------------------------------------------
#
# Windows ships `ProactorEventLoop` as the default asyncio event loop
# since Python 3.8. Proactor does NOT support `loop.connect_read_pipe()`
# on STDIN/STDOUT — the call raises `NotImplementedError`. The runner
# drives its JSON-RPC loop by attaching asyncio StreamReader/Writer to
# the process's STDIO, so the child process crashes immediately on
# Windows without this override.
#
# `WindowsSelectorEventLoopPolicy` uses the older `SelectorEventLoop`,
# which DOES support `connect_read_pipe` on Windows (via the Winsock
# selector underneath). The trade-off — that Selector does not support
# subprocess pipes — is irrelevant here: the runner never spawns child
# processes of its own.
#
# This block MUST run before `asyncio.run()` is called (see
# `main()` below). It has no effect on POSIX platforms.
# No event loop policy override is needed. The runner uses
# `asyncio.to_thread` for stdin reads, which works on BOTH the
# default ProactorEventLoop and the older SelectorEventLoop on
# Windows. See `_run_loop` for the rationale.

from omweb.automation.connectors.rpc import (
    RpcInboundRequest,
    RpcProtocolError,
    decode_request,
    encode_error_response,
    encode_success_response,
)
from omweb.automation.ports.connector_runtime import ConnectorRpcError


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


class _ConnectorRunner:
    """Dispatches JSON-RPC methods to a connector instance.

    The runner is written as a class (not a set of functions) so
    that state (the connector object, an ``_initialized`` flag) is
    explicit. Only the process-level ``main()`` is a module-level
    function.
    """

    def __init__(self, connector: Any) -> None:
        self._connector = connector
        self._initialized = False

    async def dispatch(
        self, method: str, params: dict[str, Any]
    ) -> dict[str, Any]:
        """Dispatch one method call and return a result dict."""
        if method == "initialize":
            return await self._initialize(params)
        if method == "health":
            return await self._health()
        if method == "shutdown":
            return await self._shutdown()
        if method.startswith("connector."):
            return await self._dispatch_connector(
                method[len("connector.") :], params
            )
        raise ConnectorRpcError(
            code="unknown_method",
            message=f"unknown method: {method!r}",
        )

    async def _initialize(
        self, params: dict[str, Any]
    ) -> dict[str, Any]:
        if self._initialized:
            return {"ok": True, "already_initialized": True}
        config = params.get("connection_config", {})
        if not isinstance(config, dict):
            raise ConnectorRpcError(
                code="invalid_params",
                message="connection_config must be an object",
            )
        hook = getattr(self._connector, "initialize", None)
        if hook is not None:
            await _maybe_await(hook(config))
        self._initialized = True
        return {"ok": True}

    async def _health(self) -> dict[str, Any]:
        hook = getattr(self._connector, "health", None)
        if hook is None:
            return {"ok": True}
        result = await _maybe_await(hook())
        if not isinstance(result, dict):
            return {"ok": True}
        return result

    async def _shutdown(self) -> dict[str, Any]:
        hook = getattr(self._connector, "shutdown", None)
        if hook is not None:
            await _maybe_await(hook())
        return {"ok": True}

    async def _dispatch_connector(
        self, method: str, params: dict[str, Any]
    ) -> dict[str, Any]:
        hook = getattr(self._connector, method, None)
        if hook is None or not callable(hook):
            raise ConnectorRpcError(
                code="unsupported_operation",
                message=(
                    f"connector does not implement "
                    f"{method!r}"
                ),
            )
        result = await _maybe_await(hook(params))
        if result is None:
            return {}
        if not isinstance(result, dict):
            raise ConnectorRpcError(
                code="invalid_result",
                message=(
                    f"connector.{method} returned "
                    f"{type(result).__name__}, expected dict"
                ),
            )
        return result


async def _maybe_await(value: Any) -> Any:
    """Await ``value`` if it is a coroutine, else return it as-is.

    Connector methods may be ``def`` or ``async def`` -- both are
    valid. The runner enforces nothing about that; a synchronous
    method simply runs in the event loop, which is fine for short
    operations (the runner has no other work to do).
    """
    if inspect.isawaitable(value):
        return await value
    return value


# ---------------------------------------------------------------------------
# Process entry point
# ---------------------------------------------------------------------------


async def _run_loop(
    runner: _ConnectorRunner,
) -> int:
    """Read JSON-RPC from stdin, dispatch, write JSON-RPC to stdout.

    Cross-platform stdin reading strategy
    -------------------------------------
    The naive ``loop.connect_read_pipe()`` approach fails on Windows:

      * ProactorEventLoop (the default since Python 3.8) does NOT
        support ``connect_read_pipe`` on STDIN; it raises
        ``NotImplementedError``.

      * SelectorEventLoop (the older alternative) implements
        ``connect_read_pipe`` via ``add_reader``, which on Windows
        is backed by ``select.select()`` -- and Windows' ``select``
        only accepts sockets, not pipe handles. STDIN is a file
        handle, so ``add_reader`` raises ``ValueError``.

    Both Windows event loops are unusable for pipe-based asyncio
    I/O. The pragmatic fix: use a blocking ``readline`` inside
    ``asyncio.to_thread``. This works on every platform:

      * ``stdin.buffer.readline()`` is a plain blocking call --
        safe to run in a worker thread.

      * ``to_thread`` bridges it back into the event loop.

      * The loop itself is free to process async connector
        methods while the read is in flight.

    The runner handles one request at a time, so there is no
    concurrency risk on the thread pool.
    """
    writer = sys.stdout.buffer
    stdin = sys.stdin.buffer

    while True:
        try:
            raw_line = await asyncio.to_thread(stdin.readline)
        except asyncio.CancelledError:
            return 0
        except Exception as exc:
            print(
                f"runner: stdin read failed: {exc}",
                file=sys.stderr,
                flush=True,
            )
            return 1

        if not raw_line:
            # EOF -- host closed stdin (or service is shutting down).
            return 0

        request: RpcInboundRequest | None = None
        try:
            request = decode_request(raw_line=raw_line)
        except RpcProtocolError as exc:
            _write_line(
                writer,
                encode_error_response(
                    request_id=None,
                    code="protocol_error",
                    message=exc.reason,
                ),
            )
            continue

        try:
            result = await runner.dispatch(
                request.method, request.params
            )
        except ConnectorRpcError as exc:
            if not request.is_notification:
                _write_line(
                    writer,
                    encode_error_response(
                        request_id=request.request_id,
                        code=exc.code,
                        message=exc.message,
                        data=exc.data,
                    ),
                )
            continue
        except Exception as exc:
            if not request.is_notification:
                _write_line(
                    writer,
                    encode_error_response(
                        request_id=request.request_id,
                        code="internal_error",
                        message=str(exc),
                    ),
                )
            continue

        if not request.is_notification:
            _write_line(
                writer,
                encode_success_response(
                    request_id=request.request_id,
                    result=result,
                ),
            )


def _write_line(writer: Any, line: bytes) -> None:
    """Write one JSON-RPC line and flush immediately.

    Flushing is mandatory -- without it the host's ``readline()``
    blocks forever because the pipe buffer is not pushed.
    """
    try:
        writer.write(line)
        writer.flush()
    except (BrokenPipeError, OSError):
        # Host closed the pipe -- there is nothing useful we can
        # do besides exit; the loop will see EOF on the next
        # iteration.
        pass


def main() -> int:
    """Load ``PELDRUN_CONNECTOR_ENTRY``, then run the JSON-RPC loop."""
    entry = os.environ.get("PELDRUN_CONNECTOR_ENTRY", "").strip()
    if not entry or ":" not in entry:
        print(
            "PELDRUN_CONNECTOR_ENTRY must be 'module:Class', "
            f"got {entry!r}",
            file=sys.stderr,
            flush=True,
        )
        return 1

    module_name, _, class_name = entry.partition(":")
    try:
        module = importlib.import_module(module_name)
    except Exception as exc:
        print(
            f"runner: cannot import {module_name!r}: {exc}",
            file=sys.stderr,
            flush=True,
        )
        return 1

    try:
        connector_cls = getattr(module, class_name)
    except AttributeError:
        print(
            f"runner: {module_name!r} has no attribute "
            f"{class_name!r}",
            file=sys.stderr,
            flush=True,
        )
        return 1

    try:
        connector = connector_cls()
    except Exception as exc:
        print(
            f"runner: cannot instantiate {entry!r}: {exc}",
            file=sys.stderr,
            flush=True,
        )
        return 1

    runner = _ConnectorRunner(connector)
    try:
        return asyncio.run(_run_loop(runner))
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        print(
            f"runner: fatal: {exc}",
            file=sys.stderr,
            flush=True,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())


__all__ = ["main"]
