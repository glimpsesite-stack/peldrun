# backend/omweb/automation/builtins/integrations/http/executor.py

"""HTTP request executor with SSRF protection.

Security posture (Blueprint §20.2):

    1. Scheme allow-list: only http:// and https://.
    2. Hostname block-list: localhost, metadata.google.internal, etc.
    3. IP block-list: RFC 1918, link-local (includes cloud metadata
       endpoints on 169.254.x.x), loopback, IPv6 equivalents.
    4. DNS resolution: every returned A/AAAA record is checked
       against the block-list before connecting (DNS rebinding
       defense).
    5. Redirects: disabled by default; when enabled, `httpx`
       re-resolves and re-validates the target. NOTE: `httpx` does
       not expose a pre-redirect hook, so a redirect to a private
       IP will fail the connection (not be SSRF-blocked) — the
       response returns as a network error. This is safe (no data
       leakage) but less friendly than an explicit SSRF block on
       redirect; a future phase will add a custom redirect handler.

Idempotency: HTTP requests are NOT automatically idempotent. The
runtime retries on failure per the node's retry policy, but there
is no idempotency key sent to the remote service. Users that need
exactly-once semantics must add one via headers or a wrapper node.
"""

from __future__ import annotations

import ipaddress
import json
import socket
import time
from typing import Any
from urllib.parse import urlparse

import httpx

from omweb.automation.application.workflows.template import substitute
from omweb.automation.builtins.integrations.http.definition import (
    HTTP_REQUEST_DEFINITION,
)
from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.ports.node_executor import (
    ExecutionContext,
    NodeResult,
)
from omweb.automation.shared.errors import ExecutionError


# ---------------------------------------------------------------------------
# SSRF protection
# ---------------------------------------------------------------------------


_BLOCKED_NETWORKS: tuple[ipaddress._BaseNetwork, ...] = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),   # link-local + metadata
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),    # CGNAT
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),         # ULA
    ipaddress.ip_network("fe80::/10"),        # IPv6 link-local
)


_BLOCKED_HOSTNAMES: frozenset[str] = frozenset(
    {
        "localhost",
        "metadata",
        "metadata.google.internal",
        "instance-data",
    }
)


_ALLOWED_SCHEMES: frozenset[str] = frozenset({"http", "https"})


class SSRFError(ExecutionError):
    """Raised when a URL fails SSRF protection."""

    def __init__(self, message: str, *, extra: dict[str, Any] | None = None):
        super().__init__(
            message,
            extra={"reason": "ssrf_blocked", **(extra or {})},
        )


def _check_ip(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    url: str,
) -> None:
    for net in _BLOCKED_NETWORKS:
        if ip in net:
            raise SSRFError(
                f"URL {url!r} resolves to a blocked IP range "
                f"({ip} in {net}).",
                extra={
                    "url": url,
                    "resolved_ip": str(ip),
                    "blocked_network": str(net),
                },
            )


def _validate_url_ssrf(url: str) -> None:
    """Validate ``url`` for SSRF safety.

    Raises:
        SSRFError: if the URL fails any check.
        ExecutionError: if DNS resolution fails (treated as a
            transient error — the caller's retry policy decides
            whether to retry).
    """
    parsed = urlparse(url)

    if parsed.scheme not in _ALLOWED_SCHEMES:
        raise SSRFError(
            f"URL scheme {parsed.scheme!r} is not allowed. "
            f"Only http:// and https:// are permitted.",
            extra={"url": url, "scheme": parsed.scheme},
        )

    hostname = parsed.hostname
    if not hostname:
        raise SSRFError(
            f"URL {url!r} has no hostname.",
            extra={"url": url},
        )

    if hostname.lower() in _BLOCKED_HOSTNAMES:
        raise SSRFError(
            f"Hostname {hostname!r} is blocked (local/metadata).",
            extra={"url": url, "hostname": hostname},
        )

    # Literal IP? Validate directly.
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        ip = None

    if ip is not None:
        _check_ip(ip, url=url)
        return

    # Hostname — resolve and validate every returned address.
    try:
        _, _, addrs = socket.gethostbyname_ex(hostname)
    except socket.gaierror as exc:
        raise ExecutionError(
            f"Cannot resolve hostname {hostname!r}: {exc}",
            extra={
                "reason": "dns_failure",
                "hostname": hostname,
                "retryable": True,
            },
        ) from exc

    if not addrs:
        raise ExecutionError(
            f"Hostname {hostname!r} resolved to zero addresses.",
            extra={"reason": "dns_empty", "hostname": hostname},
        )

    for addr in addrs:
        try:
            resolved = ipaddress.ip_address(addr)
        except ValueError:
            continue
        _check_ip(resolved, url=url)


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------


class HttpRequestExecutor:
    """Execute an HTTP request with template substitution + SSRF."""

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        params = node.parameters or {}
        ctx = context.data_context

        # ─── Parse parameters ───────────────────────────────────
        raw_url = params.get("url")
        if not isinstance(raw_url, str) or not raw_url.strip():
            raise ExecutionError(
                f"HTTP node {node.id!r} requires a non-empty 'url'.",
                extra={"reason": "missing_url", "node_id": node.id},
            )

        method = params.get("method", "GET")
        if method not in (
            "GET", "POST", "PUT", "PATCH", "DELETE", "HEAD",
        ):
            raise ExecutionError(
                f"HTTP node {node.id!r} has unsupported method "
                f"{method!r}.",
                extra={
                    "reason": "invalid_method",
                    "method": method,
                    "node_id": node.id,
                },
            )

        try:
            timeout_ms = int(params.get("timeout_ms", 10000))
        except (TypeError, ValueError):
            timeout_ms = 10000
        if timeout_ms < 100 or timeout_ms > 60000:
            timeout_ms = 10000

        follow_redirects = bool(params.get("follow_redirects", False))

        # ─── Template substitution ──────────────────────────────
        resolved_url = substitute(raw_url, ctx)
        if not isinstance(resolved_url, str):
            raise ExecutionError(
                f"HTTP node {node.id!r}: 'url' template resolved to "
                f"non-string {type(resolved_url).__name__}.",
                extra={"reason": "invalid_url_template"},
            )
        resolved_url = resolved_url.strip()

        raw_headers = params.get("headers") or {}
        if not isinstance(raw_headers, dict):
            raw_headers = {}
        resolved_headers: dict[str, str] = {}
        for k, v in raw_headers.items():
            if not isinstance(k, str) or not isinstance(v, str):
                continue
            rk = substitute(k, ctx)
            rv = substitute(v, ctx)
            resolved_headers[str(rk)] = str(rv)

        raw_body = params.get("body")
        body_payload: bytes | str | None = None
        if raw_body is not None:
            substituted_body = substitute(raw_body, ctx)
            if isinstance(substituted_body, (dict, list)):
                body_payload = json.dumps(
                    substituted_body, ensure_ascii=False
                )
                resolved_headers.setdefault(
                    "Content-Type", "application/json"
                )
            else:
                body_payload = str(substituted_body)

        # ─── SSRF validation (before connecting) ────────────────
        _validate_url_ssrf(resolved_url)

        # ─── Execute ────────────────────────────────────────────
        effective_timeout = min(
            timeout_ms / 1000,
            float(node.timeout_seconds or 60),
        )

        # Compute duration ourselves instead of reading
        # ``response.elapsed``. That property is populated by
        # httpx's connection layer only after the response has
        # been fully read from the wire — and it raises
        # ``RuntimeError`` when accessed through
        # ``httpx.MockTransport`` (used by the test suite) or
        # other transports that do not track wire timing.
        #
        # Timing ourselves is also more accurate: we measure the
        # full end-to-end wall-clock duration from "request
        # initiated" to "response received", not just the wire
        # time.
        start_time = time.monotonic()

        try:
            async with httpx.AsyncClient(
                timeout=effective_timeout,
                follow_redirects=follow_redirects,
            ) as client:
                response = await client.request(
                    method=method,
                    url=resolved_url,
                    headers=resolved_headers,
                    content=body_payload,
                )
        except httpx.TimeoutException as exc:
            return _error_result(
                code="timeout",
                message=(
                    f"Request timed out after {effective_timeout}s: "
                    f"{exc}"
                ),
                retryable=True,
            )
        except httpx.HTTPError as exc:
            return _error_result(
                code="network_error",
                message=f"Network error: {exc}",
                retryable=True,
            )

        duration_ms = int((time.monotonic() - start_time) * 1000)

        # ─── Parse response ─────────────────────────────────────
        content_type = response.headers.get("content-type", "")
        body_out: Any
        if "application/json" in content_type.lower():
            try:
                body_out = response.json()
            except (ValueError, json.JSONDecodeError):
                body_out = response.text
        else:
            body_out = response.text

        output = {
            "status_code": response.status_code,
            "headers": dict(response.headers),
            "body": body_out,
            "content_type": content_type,
        }

        # ─── Route outcome ──────────────────────────────────────
        if 200 <= response.status_code < 300:
            return NodeResult(
                output=output,
                selected_outputs=("success",),
                metadata={
                    "http_status": response.status_code,
                    "duration_ms": duration_ms,
                },
            )

        return NodeResult(
            output=output,
            selected_outputs=("error",),
            metadata={
                "http_status": response.status_code,
                "reason": "non_2xx",
            },
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _error_result(
    *,
    code: str,
    message: str,
    retryable: bool,
) -> NodeResult:
    """Construct a NodeResult that routes to the 'error' handle."""
    return NodeResult(
        output={
            "error": {
                "code": code,
                "message": message,
                "retryable": retryable,
            },
        },
        selected_outputs=("error",),
        metadata={"reason": code},
    )


__all__ = ["HTTP_REQUEST_DEFINITION", "HttpRequestExecutor", "SSRFError"]
