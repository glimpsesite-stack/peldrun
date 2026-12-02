# backend/omweb/automation/connectors/rpc.py

"""JSON-RPC 2.0 wire codec for the connector runtime.

The connector runtime speaks JSON-RPC 2.0 over STDIO with **line-
delimited framing**: each message is a single JSON object on its
own line (UTF-8), and ``\\n`` is the sole separator. This makes
reading on the host side trivial -- ``asyncio.StreamReader.
readline()`` does exactly the right thing -- and is the framing
choice used by several language-standard tool protocols.

Why not LSP-style ``Content-Length`` headers?

1. ``Content-Length`` exists to handle payloads that may contain
   literal newlines (LSP needs this because it carries text
   documents). JSON-RPC payloads never contain raw newlines
   inside strings when serialized by ``json.dumps`` with default
   separators -- JSON escapes them as ``\\n``. Line framing is
   therefore lossless for our use case.

2. ``asyncio``'s ``StreamReader`` already provides
   ``readline()``, which cannot be extended to parse arbitrary
   header blocks without duplicating its buffer-management
   machinery. Line framing gives us a working parser for free.

3. The connector SDK (``peldrun_connector_sdk.runner``) is our
   own code. We do not need to interoperate with pre-existing
   JSON-RPC clients that expect Content-Length framing.

If a future requirement demands LSP framing (for example,
embedding a real LSP server as a connector), it can be added as
a second codec in this module and selected per-manifest via
``runtime.framing``.

Design invariants:

1. **Only the client side is implemented here.** The connector
   side lives in the SDK; this module knows only how to write a
   request and read a response.

2. **Malformed input raises ``RpcProtocolError``**, distinct from
   ``ConnectorRpcError`` (which is a valid JSON-RPC error
   response from the connector). A protocol error means the wire
   itself is broken; a ``ConnectorRpcError`` means the connector
   answered correctly but the answer was an error.

3. **Request ids are caller-supplied.** The codec does not
   generate ids; the runtime owns id generation so it can
   correlate responses with the calls that produced them.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from omweb.automation.ports.connector_runtime import (
    ConnectorRpcError,
    RpcResponse,
)


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class RpcProtocolError(Exception):
    """Raised when a wire message cannot be parsed.

    Distinct from ``ConnectorRpcError`` -- a protocol error means
    the framing itself is corrupt (missing newline, invalid
    UTF-8, malformed JSON). The connection is considered unusable
    after a protocol error; the caller should restart the process
    rather than continue.
    """

    def __init__(self, *, reason: str) -> None:
        super().__init__(f"JSON-RPC protocol error: {reason}")
        self.reason = reason


# ---------------------------------------------------------------------------
# Client-side codec
# ---------------------------------------------------------------------------


def encode_request(
    *,
    request_id: str,
    method: str,
    params: dict[str, Any],
) -> bytes:
    """Serialize a JSON-RPC 2.0 request as a single UTF-8 line.

    The returned bytes include the trailing ``\\n`` -- callers
    write the result directly to the child process's stdin
    without appending anything.
    """
    if not request_id:
        raise ValueError("request_id must be non-empty.")
    if not method or not method.strip():
        raise ValueError("method must be non-empty.")
    payload = {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": method,
        "params": params,
    }
    return (
        json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
        + "\n"
    ).encode("utf-8")


def encode_notification(
    *,
    method: str,
    params: dict[str, Any],
) -> bytes:
    """Serialize a JSON-RPC 2.0 *notification* (no id, no response expected).

    Used for fire-and-forget signals like ``cancel``. The
    connector MUST NOT respond to a notification.
    """
    if not method or not method.strip():
        raise ValueError("method must be non-empty.")
    payload = {
        "jsonrpc": "2.0",
        "method": method,
        "params": params,
    }
    return (
        json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
        + "\n"
    ).encode("utf-8")


def decode_response(
    *,
    raw_line: bytes,
    expected_request_id: str,
) -> RpcResponse:
    """Parse a response line into an ``RpcResponse`` or raise.

    Raises:
        RpcProtocolError: the wire is malformed (empty, invalid
            UTF-8, not JSON, not a dict, missing ``jsonrpc``,
            wrong ``id``).
        ConnectorRpcError: the response is a valid JSON-RPC
            *error* object. The code/message/data are preserved.
    """
    if not raw_line:
        raise RpcProtocolError(
            reason="empty response line (process likely exited)"
        )

    try:
        text = raw_line.rstrip(b"\r\n").decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RpcProtocolError(
            reason=f"response is not valid UTF-8: {exc}"
        ) from exc

    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RpcProtocolError(
            reason=f"response is not valid JSON: {exc}"
        ) from exc

    if not isinstance(payload, dict):
        raise RpcProtocolError(
            reason=(
                f"response must be a JSON object, got "
                f"{type(payload).__name__}"
            ),
        )
    if payload.get("jsonrpc") != "2.0":
        raise RpcProtocolError(
            reason=(
                f"missing or invalid 'jsonrpc' field: "
                f"{payload.get('jsonrpc')!r}"
            ),
        )

    response_id = payload.get("id")
    if response_id != expected_request_id:
        raise RpcProtocolError(
            reason=(
                f"response id mismatch: expected "
                f"{expected_request_id!r}, got {response_id!r}. "
                f"The connector is out of sync; restarting is "
                f"the only safe recovery."
            ),
        )

    has_result = "result" in payload
    has_error = "error" in payload
    if has_result == has_error:
        raise RpcProtocolError(
            reason=(
                "response must carry exactly one of 'result' / "
                "'error'"
            ),
        )

    if has_error:
        err = payload["error"]
        if not isinstance(err, dict):
            raise RpcProtocolError(
                reason=(
                    f"'error' must be a JSON object, got "
                    f"{type(err).__name__}"
                ),
            )
        raw_code = err.get("code", "unknown")
        code = str(raw_code) if raw_code is not None else "unknown"
        message = err.get("message", "")
        if not isinstance(message, str):
            message = str(message)
        raise ConnectorRpcError(
            code=code,
            message=message,
            data=err.get("data"),
        )

    result = payload["result"]
    if not isinstance(result, dict):
        raise RpcProtocolError(
            reason=(
                f"'result' must be a JSON object, got "
                f"{type(result).__name__}"
            ),
        )

    return RpcResponse(
        request_id=expected_request_id,
        result=result,
    )


# ---------------------------------------------------------------------------
# Server-side codec (for the connector SDK runner -- batch 4)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RpcInboundRequest:
    """A parsed inbound request received by the connector process."""

    request_id: str | None  # None for notifications
    method: str
    params: dict[str, Any]

    @property
    def is_notification(self) -> bool:
        return self.request_id is None


def decode_request(*, raw_line: bytes) -> RpcInboundRequest:
    """Parse an inbound request line (used by the connector SDK).

    Raises ``RpcProtocolError`` on malformed input. The caller
    (the SDK runner) is responsible for responding or ignoring
    based on ``is_notification``.
    """
    if not raw_line:
        raise RpcProtocolError(
            reason="empty request line"
        )
    try:
        text = raw_line.rstrip(b"\r\n").decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RpcProtocolError(
            reason=f"request is not valid UTF-8: {exc}"
        ) from exc
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RpcProtocolError(
            reason=f"request is not valid JSON: {exc}"
        ) from exc
    if not isinstance(payload, dict):
        raise RpcProtocolError(
            reason="request must be a JSON object"
        )
    if payload.get("jsonrpc") != "2.0":
        raise RpcProtocolError(
            reason="missing or invalid 'jsonrpc' field"
        )
    method = payload.get("method")
    if not isinstance(method, str) or not method.strip():
        raise RpcProtocolError(
            reason="'method' must be a non-empty string"
        )
    params = payload.get("params", {})
    if not isinstance(params, dict):
        raise RpcProtocolError(
            reason="'params' must be a JSON object"
        )
    request_id = payload.get("id")
    if request_id is not None and not isinstance(
        request_id, str
    ):
        raise RpcProtocolError(
            reason="'id' must be a string or null"
        )
    return RpcInboundRequest(
        request_id=request_id,
        method=method,
        params=params,
    )


def encode_success_response(
    *, request_id: str, result: dict[str, Any]
) -> bytes:
    """Serialize a successful response (server side)."""
    payload = {
        "jsonrpc": "2.0",
        "id": request_id,
        "result": result,
    }
    return (
        json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
        + "\n"
    ).encode("utf-8")


def encode_error_response(
    *,
    request_id: str | None,
    code: str,
    message: str,
    data: Any = None,
) -> bytes:
    """Serialize an error response (server side).

    Per JSON-RPC 2.0, ``id`` is ``null`` when the request that
    triggered the error could not be parsed (protocol error).
    """
    error_obj: dict[str, Any] = {
        "code": code,
        "message": message,
    }
    if data is not None:
        error_obj["data"] = data
    payload = {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": error_obj,
    }
    return (
        json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
        + "\n"
    ).encode("utf-8")


__all__ = [
    "RpcInboundRequest",
    "RpcProtocolError",
    "decode_request",
    "decode_response",
    "encode_error_response",
    "encode_notification",
    "encode_request",
    "encode_success_response",
]
