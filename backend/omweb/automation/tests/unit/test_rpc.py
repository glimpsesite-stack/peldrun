# backend/omweb/automation/tests/unit/test_rpc.py

"""Unit tests for the JSON-RPC codec (``connectors/rpc.py``)."""

from __future__ import annotations

import json

import pytest

from omweb.automation.connectors.rpc import (
    RpcProtocolError,
    decode_request,
    decode_response,
    encode_error_response,
    encode_request,
    encode_success_response,
)
from omweb.automation.ports.connector_runtime import ConnectorRpcError


# NOTE: no ``pytestmark = pytest.mark.asyncio`` here -- every
# test in this module is synchronous (the JSON-RPC codec has no
# I/O and no coroutines). Applying the asyncio mark to a sync
# test triggers a PytestWarning that this module specifically
# avoids by design.


class TestEncodeRequest:
    def test_produces_valid_json_line(self) -> None:
        raw = encode_request(
            request_id="req-1",
            method="connector.send",
            params={"chat_id": "123", "text": "hi"},
        )
        assert raw.endswith(b"\n")
        payload = json.loads(raw.decode("utf-8"))
        assert payload["jsonrpc"] == "2.0"
        assert payload["id"] == "req-1"
        assert payload["method"] == "connector.send"
        assert payload["params"] == {"chat_id": "123", "text": "hi"}

    def test_rejects_empty_request_id(self) -> None:
        with pytest.raises(ValueError):
            encode_request(
                request_id="", method="x", params={}
            )

    def test_rejects_empty_method(self) -> None:
        with pytest.raises(ValueError):
            encode_request(
                request_id="r", method="  ", params={}
            )


class TestDecodeResponse:
    def test_parses_success(self) -> None:
        raw = (
            b'{"jsonrpc":"2.0","id":"req-1",'
            b'"result":{"ok":true}}\n'
        )
        response = decode_response(
            raw_line=raw, expected_request_id="req-1"
        )
        assert response.request_id == "req-1"
        assert response.result == {"ok": True}

    def test_error_response_raises_connector_rpc_error(
        self,
    ) -> None:
        raw = (
            b'{"jsonrpc":"2.0","id":"req-1",'
            b'"error":{"code":"auth_failed",'
            b'"message":"bad token","data":{"retry":false}}}\n'
        )
        with pytest.raises(ConnectorRpcError) as exc_info:
            decode_response(
                raw_line=raw, expected_request_id="req-1"
            )
        assert exc_info.value.code == "auth_failed"
        assert exc_info.value.message == "bad token"
        assert exc_info.value.data == {"retry": False}

    def test_rejects_empty_line(self) -> None:
        with pytest.raises(RpcProtocolError):
            decode_response(
                raw_line=b"", expected_request_id="req-1"
            )

    def test_rejects_invalid_json(self) -> None:
        with pytest.raises(RpcProtocolError):
            decode_response(
                raw_line=b"not json\n",
                expected_request_id="req-1",
            )

    def test_rejects_wrong_id(self) -> None:
        raw = (
            b'{"jsonrpc":"2.0","id":"OTHER",'
            b'"result":{}}\n'
        )
        with pytest.raises(RpcProtocolError):
            decode_response(
                raw_line=raw, expected_request_id="req-1"
            )

    def test_rejects_missing_result_and_error(self) -> None:
        raw = b'{"jsonrpc":"2.0","id":"req-1"}\n'
        with pytest.raises(RpcProtocolError):
            decode_response(
                raw_line=raw, expected_request_id="req-1"
            )

    def test_rejects_both_result_and_error(self) -> None:
        raw = (
            b'{"jsonrpc":"2.0","id":"req-1",'
            b'"result":{},'
            b'"error":{"code":"x","message":"y"}}\n'
        )
        with pytest.raises(RpcProtocolError):
            decode_response(
                raw_line=raw, expected_request_id="req-1"
            )


class TestDecodeRequest:
    def test_parses_request(self) -> None:
        raw = (
            b'{"jsonrpc":"2.0","id":"req-1",'
            b'"method":"connector.send","params":{}}\n'
        )
        req = decode_request(raw_line=raw)
        assert req.request_id == "req-1"
        assert req.method == "connector.send"
        assert req.is_notification is False

    def test_parses_notification(self) -> None:
        raw = b'{"jsonrpc":"2.0","method":"cancel","params":{}}\n'
        req = decode_request(raw_line=raw)
        assert req.request_id is None
        assert req.is_notification is True


class TestServerSideEncoders:
    def test_encode_success_response(self) -> None:
        raw = encode_success_response(
            request_id="req-1", result={"ok": True}
        )
        payload = json.loads(raw.decode("utf-8"))
        assert payload["jsonrpc"] == "2.0"
        assert payload["id"] == "req-1"
        assert payload["result"] == {"ok": True}

    def test_encode_error_response_with_null_id(self) -> None:
        raw = encode_error_response(
            request_id=None,
            code="protocol_error",
            message="bad frame",
        )
        payload = json.loads(raw.decode("utf-8"))
        assert payload["id"] is None
        assert payload["error"]["code"] == "protocol_error"

    def test_encode_error_response_with_data(self) -> None:
        raw = encode_error_response(
            request_id="req-1",
            code="x",
            message="y",
            data={"detail": 42},
        )
        payload = json.loads(raw.decode("utf-8"))
        assert payload["error"]["data"] == {"detail": 42}
