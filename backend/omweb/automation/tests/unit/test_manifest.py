# backend/omweb/automation/tests/unit/test_manifest.py

"""Unit tests for connector manifest validation."""

from __future__ import annotations

import copy

import pytest

from omweb.automation.connectors.manifest import (
    ManifestValidationError,
    manifest_from_json,
    manifest_to_json,
    parse_manifest,
)


_VALID: dict = {
    "id": "telegram",
    "name": "Telegram Bot",
    "version": "1.0.0",
    "api_contract": "peldrun.connector.v1",
    "runtime": {
        "type": "python",
        "entry_point": "pkg.mod:Cls",
    },
    "auth": {"type": "bot_token"},
    "capabilities": {
        "inbound_events": ["message.received"],
        "outbound_actions": ["message.send"],
        "modes": ["polling"],
    },
    "permissions": {
        "network": True,
        "filesystem": False,
    },
}


def _copy() -> dict:
    return copy.deepcopy(_VALID)


class TestParseManifest:
    def test_valid_manifest_parses(self) -> None:
        m = parse_manifest(_copy())
        assert m.package_key == "telegram"
        assert m.version == "1.0.0"
        assert m.api_contract == "peldrun.connector.v1"
        assert m.runtime_type == "python"
        assert m.inbound_events == ("message.received",)
        assert m.outbound_actions == ("message.send",)
        assert m.modes == ("polling",)
        assert m.network_permission is True
        assert m.filesystem_permission is False

    def test_unknown_top_level_key_rejected(self) -> None:
        raw = _copy()
        raw["surprise"] = True
        with pytest.raises(ManifestValidationError) as exc:
            parse_manifest(raw)
        assert "unknown" in exc.value.reason

    def test_bad_package_key_pattern(self) -> None:
        raw = _copy()
        raw["id"] = "BadKey!"
        with pytest.raises(ManifestValidationError):
            parse_manifest(raw)

    def test_missing_required_field(self) -> None:
        raw = _copy()
        del raw["name"]
        with pytest.raises(ManifestValidationError):
            parse_manifest(raw)

    def test_unsupported_api_contract(self) -> None:
        raw = _copy()
        raw["api_contract"] = "peldrun.connector.v99"
        with pytest.raises(ManifestValidationError) as exc:
            parse_manifest(raw)
        assert "unsupported" in exc.value.reason

    def test_unsupported_runtime_type(self) -> None:
        raw = _copy()
        raw["runtime"]["type"] = "ruby"
        with pytest.raises(ManifestValidationError):
            parse_manifest(raw)

    def test_bad_entry_point_format(self) -> None:
        raw = _copy()
        raw["runtime"]["entry_point"] = "no-colon-here"
        with pytest.raises(ManifestValidationError):
            parse_manifest(raw)

    def test_empty_modes_rejected(self) -> None:
        raw = _copy()
        raw["capabilities"]["modes"] = []
        with pytest.raises(ManifestValidationError):
            parse_manifest(raw)

    def test_unsupported_mode_rejected(self) -> None:
        raw = _copy()
        raw["capabilities"]["modes"] = ["carrier-pigeon"]
        with pytest.raises(ManifestValidationError):
            parse_manifest(raw)

    def test_non_bool_permission_rejected(self) -> None:
        raw = _copy()
        raw["permissions"]["network"] = "true"
        with pytest.raises(ManifestValidationError):
            parse_manifest(raw)

    def test_empty_inbound_events_allowed(self) -> None:
        raw = _copy()
        raw["capabilities"]["inbound_events"] = []
        m = parse_manifest(raw)
        assert m.inbound_events == ()


class TestRoundTrip:
    def test_json_roundtrip_preserves_fields(self) -> None:
        original = parse_manifest(_copy())
        encoded = manifest_to_json(original)
        reparsed = manifest_from_json(encoded)
        assert reparsed.package_key == original.package_key
        assert reparsed.version == original.version
        assert (
            reparsed.outbound_actions
            == original.outbound_actions
        )

    def test_canonical_json_is_deterministic(self) -> None:
        raw = _copy()
        m1 = parse_manifest(raw)
        m2 = parse_manifest(raw)
        assert manifest_to_json(m1) == manifest_to_json(m2)

    def test_invalid_json_string_raises(self) -> None:
        with pytest.raises(ManifestValidationError):
            manifest_from_json("{not valid json")
