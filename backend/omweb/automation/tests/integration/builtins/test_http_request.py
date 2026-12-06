# backend/omweb/automation/tests/integration/builtins/test_http_request.py

"""Integration tests for the http.request node executor.

Network calls are mocked via ``respx`` (recommended for httpx) or
``httpx.MockTransport``. This suite uses the latter to avoid an
extra dependency.

Coverage:
  * Happy path (2xx → success)
  * 4xx / 5xx routing (→ error, with diagnostics)
  * Template substitution (URL, headers, body)
  * SSRF blocks (localhost, private IP, metadata endpoint, bad scheme)
  * Network errors → error branch
  * Timeout → error branch
  * Definition integrity
"""

from __future__ import annotations

import json
import socket

import httpx
import pytest

from omweb.automation.builtins.integrations.http.definition import (
    HTTP_REQUEST_DEFINITION,
)
from omweb.automation.builtins.integrations.http.executor import (
    HttpRequestExecutor,
    SSRFError,
)
from omweb.automation.domain.workflow.graph_node import (
    GraphNode,
    NodePosition,
)
from omweb.automation.ports.node_executor import ExecutionContext


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _node(params: dict) -> GraphNode:
    return GraphNode(
        id="http_1",
        type_id="http.request",
        version=1,
        position=NodePosition(x=0.0, y=0.0),
        parameters=params,
    )


def _ctx(data: dict | None = None) -> ExecutionContext:
    return ExecutionContext(
        run_id="run_x",
        node_id="http_1",
        attempt=1,
        data_context=data or {},
        credentials={},
        now_iso="2026-12-06T10:00:00Z",
    )


def _install_mock_transport(
    monkeypatch,
    handler,
) -> None:
    """Install a custom httpx transport that calls ``handler``.

    ``handler`` receives ``httpx.Request`` and returns
    ``httpx.Response``.
    """
    original_client_init = httpx.AsyncClient.__init__

    def patched_init(self, *args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        original_client_init(self, *args, **kwargs)

    monkeypatch.setattr(
        httpx.AsyncClient, "__init__", patched_init
    )


#: A well-known public IPv4 address (example.com's documented IP).
#: Used by the DNS fixture below as a stand-in for "any real public
#: address".
_PUBLIC_TEST_IP = "93.184.216.34"


@pytest.fixture(autouse=True)
def _fake_dns_for_tests(monkeypatch):
    """Fake DNS resolution for every test in this module.

    Why this is needed
    ------------------
    The HTTP executor validates URLs for SSRF safety *before*
    creating the httpx client. Part of that validation is a real
    ``socket.gethostbyname_ex()`` call — the defense against DNS
    rebinding attacks (Blueprint §20.2). The test suite mocks the
    httpx transport, but that mock only intercepts the HTTP layer;
    DNS resolution still hits the real network.

    On a CI runner (or an offline dev machine) ``api.example.com``
    will fail to resolve, and every test that reaches the SSRF
    validator fails with ``ExecutionError: Cannot resolve hostname``.

    This fixture patches ``socket.gethostbyname_ex`` so any hostname
    resolves to a known public IP. Tests that need to simulate a
    private-IP resolution (e.g. the DNS-rebinding defense test)
    override this by patching again inside the test body.
    """

    def _fake_resolver(hostname: str):
        return (hostname, [], [_PUBLIC_TEST_IP])

    monkeypatch.setattr(
        socket, "gethostbyname_ex", _fake_resolver
    )


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_success_200_returns_parsed_json(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.example.com/users/42"
        assert request.method == "GET"
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={"id": 42, "name": "Alice"},
        )

    _install_mock_transport(monkeypatch, handler)

    result = await HttpRequestExecutor().execute(
        node=_node(
            {"url": "https://api.example.com/users/42", "method": "GET"}
        ),
        definition=HTTP_REQUEST_DEFINITION,
        context=_ctx(),
    )

    assert result.selected_outputs == ("success",)
    assert result.output["status_code"] == 200
    assert result.output["body"] == {"id": 42, "name": "Alice"}
    assert "application/json" in result.output["content_type"]


@pytest.mark.asyncio
async def test_success_200_returns_text_for_non_json(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/plain"},
            text="hello world",
        )

    _install_mock_transport(monkeypatch, handler)

    result = await HttpRequestExecutor().execute(
        node=_node({"url": "https://api.example.com/", "method": "GET"}),
        definition=HTTP_REQUEST_DEFINITION,
        context=_ctx(),
    )

    assert result.selected_outputs == ("success",)
    assert result.output["body"] == "hello world"


# ---------------------------------------------------------------------------
# Error routing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_404_routes_to_error(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="not found")

    _install_mock_transport(monkeypatch, handler)

    result = await HttpRequestExecutor().execute(
        node=_node(
            {"url": "https://api.example.com/missing", "method": "GET"}
        ),
        definition=HTTP_REQUEST_DEFINITION,
        context=_ctx(),
    )

    assert result.selected_outputs == ("error",)
    assert result.output["status_code"] == 404
    assert result.metadata["reason"] == "non_2xx"


@pytest.mark.asyncio
async def test_500_routes_to_error(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="server error")

    _install_mock_transport(monkeypatch, handler)

    result = await HttpRequestExecutor().execute(
        node=_node(
            {"url": "https://api.example.com/x", "method": "GET"}
        ),
        definition=HTTP_REQUEST_DEFINITION,
        context=_ctx(),
    )

    assert result.selected_outputs == ("error",)
    assert result.output["status_code"] == 500


@pytest.mark.asyncio
async def test_network_error_routes_to_error(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    _install_mock_transport(monkeypatch, handler)

    result = await HttpRequestExecutor().execute(
        node=_node(
            {"url": "https://api.example.com/x", "method": "GET"}
        ),
        definition=HTTP_REQUEST_DEFINITION,
        context=_ctx(),
    )

    assert result.selected_outputs == ("error",)
    assert result.output["error"]["code"] == "network_error"
    assert result.output["error"]["retryable"] is True


@pytest.mark.asyncio
async def test_timeout_routes_to_error(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("read timeout")

    _install_mock_transport(monkeypatch, handler)

    result = await HttpRequestExecutor().execute(
        node=_node(
            {"url": "https://api.example.com/x", "method": "GET"}
        ),
        definition=HTTP_REQUEST_DEFINITION,
        context=_ctx(),
    )

    assert result.selected_outputs == ("error",)
    assert result.output["error"]["code"] == "timeout"


# ---------------------------------------------------------------------------
# Template substitution
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_url_template_substitution(monkeypatch):
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(200, json={"ok": True})

    _install_mock_transport(monkeypatch, handler)

    result = await HttpRequestExecutor().execute(
        node=_node(
            {
                "url": "https://api.example.com/users/{{trigger.user_id}}",
                "method": "GET",
            }
        ),
        definition=HTTP_REQUEST_DEFINITION,
        context=_ctx({"trigger": {"user_id": 42}}),
    )

    assert result.selected_outputs == ("success",)
    assert seen_urls == ["https://api.example.com/users/42"]


@pytest.mark.asyncio
async def test_body_object_is_json_encoded(monkeypatch):
    captured_body: list[bytes] = []
    captured_headers: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_body.append(request.read())
        captured_headers.append(dict(request.headers))
        return httpx.Response(200, json={"ok": True})

    _install_mock_transport(monkeypatch, handler)

    result = await HttpRequestExecutor().execute(
        node=_node(
            {
                "url": "https://api.example.com/echo",
                "method": "POST",
                "body": {
                    "name": "{{trigger.user}}",
                    "count": 3,
                },
            }
        ),
        definition=HTTP_REQUEST_DEFINITION,
        context=_ctx({"trigger": {"user": "Alice"}}),
    )

    assert result.selected_outputs == ("success",)
    parsed = json.loads(captured_body[0].decode("utf-8"))
    assert parsed == {"name": "Alice", "count": 3}
    assert captured_headers[0]["content-type"] == "application/json"


@pytest.mark.asyncio
async def test_header_template_substitution(monkeypatch):
    captured_headers: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_headers.append(dict(request.headers))
        return httpx.Response(200, json={"ok": True})

    _install_mock_transport(monkeypatch, handler)

    await HttpRequestExecutor().execute(
        node=_node(
            {
                "url": "https://api.example.com/",
                "method": "GET",
                "headers": {
                    "X-Request-Id": "{{trigger.req_id}}",
                },
            }
        ),
        definition=HTTP_REQUEST_DEFINITION,
        context=_ctx({"trigger": {"req_id": "abc-123"}}),
    )

    assert captured_headers[0]["x-request-id"] == "abc-123"


# ---------------------------------------------------------------------------
# SSRF protection
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ssrf_blocks_localhost():
    with pytest.raises(SSRFError) as exc_info:
        await HttpRequestExecutor().execute(
            node=_node(
                {"url": "http://localhost:8080/admin", "method": "GET"}
            ),
            definition=HTTP_REQUEST_DEFINITION,
            context=_ctx(),
        )
    assert "localhost" in str(exc_info.value).lower()


@pytest.mark.asyncio
async def test_ssrf_blocks_private_ip():
    with pytest.raises(SSRFError) as exc_info:
        await HttpRequestExecutor().execute(
            node=_node(
                {"url": "http://192.168.1.1/internal", "method": "GET"}
            ),
            definition=HTTP_REQUEST_DEFINITION,
            context=_ctx(),
        )
    assert "blocked" in str(exc_info.value).lower()


@pytest.mark.asyncio
async def test_ssrf_blocks_metadata_endpoint():
    with pytest.raises(SSRFError):
        await HttpRequestExecutor().execute(
            node=_node(
                {
                    "url": "http://169.254.169.254/latest/meta-data/",
                    "method": "GET",
                }
            ),
            definition=HTTP_REQUEST_DEFINITION,
            context=_ctx(),
        )


@pytest.mark.asyncio
async def test_ssrf_blocks_non_http_schemes():
    for scheme in ("file://", "ftp://", "gopher://"):
        with pytest.raises(SSRFError):
            await HttpRequestExecutor().execute(
                node=_node(
                    {"url": f"{scheme}etc/passwd", "method": "GET"}
                ),
                definition=HTTP_REQUEST_DEFINITION,
                context=_ctx(),
            )


@pytest.mark.asyncio
async def test_ssrf_blocks_loopback_ipv4():
    with pytest.raises(SSRFError):
        await HttpRequestExecutor().execute(
            node=_node(
                {"url": "http://127.0.0.1/admin", "method": "GET"}
            ),
            definition=HTTP_REQUEST_DEFINITION,
            context=_ctx(),
        )


# ---------------------------------------------------------------------------
# Parameter validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_missing_url_raises():
    from omweb.automation.shared.errors import ExecutionError

    with pytest.raises(ExecutionError) as exc_info:
        await HttpRequestExecutor().execute(
            node=_node({"method": "GET"}),
            definition=HTTP_REQUEST_DEFINITION,
            context=_ctx(),
        )
    assert "url" in str(exc_info.value).lower()


@pytest.mark.asyncio
async def test_invalid_method_raises():
    from omweb.automation.shared.errors import ExecutionError

    with pytest.raises(ExecutionError):
        await HttpRequestExecutor().execute(
            node=_node(
                {"url": "https://api.example.com/", "method": "FROBNICATE"}
            ),
            definition=HTTP_REQUEST_DEFINITION,
            context=_ctx(),
        )


# ---------------------------------------------------------------------------
# Definition integrity
# ---------------------------------------------------------------------------


def test_definition_shape():
    d = HTTP_REQUEST_DEFINITION
    assert d.type_id == "http.request"
    assert d.category == "integration"
    assert any(p.id == "success" for p in d.output_ports)
    assert any(p.id == "error" for p in d.output_ports)
    assert any(p.is_input for p in d.input_ports)
    assert "network" in d.capabilities
    assert "side_effect" in d.capabilities


# ---------------------------------------------------------------------------
# DNS rebinding defense
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ssrf_blocks_dns_resolution_to_private_ip(monkeypatch):
    """A public hostname that resolves to a private IP must be blocked.

    This is the DNS-rebinding defense in action: the attacker
    registers ``evil.example.com`` that resolves to ``127.0.0.1``
    at request time. The SSRF validator resolves every A/AAAA
    record and blocks any that fall into private ranges.
    """

    def _rebinding_resolver(hostname: str):
        return (hostname, [], ["127.0.0.1"])

    # This monkeypatch runs after the autouse fixture, so it takes
    # precedence. Teardown reverses them in reverse order, so the
    # autouse fixture's patch is restored first, then this one's.
    monkeypatch.setattr(
        socket, "gethostbyname_ex", _rebinding_resolver
    )

    with pytest.raises(SSRFError) as exc_info:
        await HttpRequestExecutor().execute(
            node=_node(
                {
                    "url": "http://evil.example.com/data",
                    "method": "GET",
                }
            ),
            definition=HTTP_REQUEST_DEFINITION,
            context=_ctx(),
        )

    assert "blocked" in str(exc_info.value).lower()
    assert "127.0.0.1" in str(exc_info.value)


@pytest.mark.asyncio
async def test_ssrf_blocks_mixed_dns_resolution(monkeypatch):
    """If ANY resolved address is private, block the request.

    A DNS response with multiple A records (some public, some
    private) must be rejected — an attacker could control which
    address the client picks.
    """

    def _mixed_resolver(hostname: str):
        return (
            hostname,
            [],
            ["93.184.216.34", "10.0.0.5"],  # public + private
        )

    monkeypatch.setattr(
        socket, "gethostbyname_ex", _mixed_resolver
    )

    with pytest.raises(SSRFError):
        await HttpRequestExecutor().execute(
            node=_node(
                {"url": "http://evil.example.com/x", "method": "GET"}
            ),
            definition=HTTP_REQUEST_DEFINITION,
            context=_ctx(),
        )


@pytest.mark.asyncio
async def test_dns_failure_produces_retryable_error(monkeypatch):
    """DNS resolution failure is a transient error (retryable)."""

    def _failing_resolver(hostname: str):
        raise socket.gaierror(11001, "getaddrinfo failed")

    monkeypatch.setattr(
        socket, "gethostbyname_ex", _failing_resolver
    )

    from omweb.automation.shared.errors import ExecutionError

    with pytest.raises(ExecutionError) as exc_info:
        await HttpRequestExecutor().execute(
            node=_node(
                {
                    "url": "http://unresolvable.example.com/",
                    "method": "GET",
                }
            ),
            definition=HTTP_REQUEST_DEFINITION,
            context=_ctx(),
        )

    assert exc_info.value.extra.get("reason") == "dns_failure"
    assert exc_info.value.extra.get("retryable") is True
