"""
Unit tests for the Extension Catalog subsystem (Phase 1).

Covers schema normalization, installability gating, source merge
priority, remote fetch caching (positive + negative TTL), download
security invariants, and install orchestration against fakes.

Run from the backend directory:
    pytest tests/test_extension_catalog.py -v

No pytest-asyncio dependency: async entry points are driven through
asyncio.run() inside synchronous tests. Network traffic is served by a
local ThreadingHTTPServer bound to 127.0.0.1 -- no external hosts.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from pydantic import ValidationError

from omweb.extensions.catalog import catalog as cat_mod
from omweb.extensions.catalog.catalog import ExtensionCatalog
from omweb.extensions.catalog.errors import (
    BUILTIN_CONFLICT,
    CHECKSUM_MISMATCH,
    DOWNLOAD_EMPTY_BODY,
    DOWNLOAD_TOO_LARGE,
    INSTALL_IN_PROGRESS,
    ITEM_NOT_FOUND,
    NOT_INSTALLABLE,
    UNSAFE_URL,
    ExtensionCatalogError,
    http_status_for,
)
from omweb.extensions.catalog.schema import (
    ExtensionCatalogItem,
    installability_reason,
    is_installable,
    normalize_extension_id,
)


# -- Fakes -------------------------------------------------------------

class FakeBundleManager:
    """Records install_bundle calls; optionally blocks to simulate pip."""

    def __init__(self) -> None:
        self.calls = []
        self.started = threading.Event()
        self.block_on = None  # optional threading.Event

    def install_bundle(self, archive_bytes, source_filename="bundle.zip"):
        self.calls.append(
            {"bytes": archive_bytes, "source_filename": source_filename}
        )
        self.started.set()
        if self.block_on is not None:
            self.block_on.wait(5)
        return {
            "id": "demo_server",
            "name": "Demo Server",
            "server": {"id": "demo_server", "status": "ready"},
        }


class FakeRegistry:
    """Minimal ExtensionRegistry stand-in (builtin_dir + get_extension)."""

    def __init__(self, builtin_dir, existing=None):
        self.builtin_dir = builtin_dir
        self._existing = dict(existing or {})

    def get_extension(self, ext_id):
        return self._existing.get(ext_id)


class FakeSessionPool:
    def __init__(self) -> None:
        self.closed = []

    async def close_server_sessions(self, server_id):
        self.closed.append(server_id)


# -- Local HTTP server ---------------------------------------------------

class _RouteHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        server = self.server
        server.hits[self.path] = server.hits.get(self.path, 0) + 1
        route = server.routes.get(self.path)
        if route is None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        status, body = route
        self.send_response(status)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def log_message(self, format, *args):  # silence request logging
        pass


@pytest.fixture()
def http_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _RouteHandler)
    server.routes = {}
    server.hits = {}
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _url(server, path):
    return f"http://127.0.0.1:{server.server_address[1]}{path}"


# -- Helpers -------------------------------------------------------------

@pytest.fixture(autouse=True)
def _offline_env(monkeypatch):
    """Default every test to offline mode; opt in to network explicitly."""
    monkeypatch.setenv(cat_mod.REMOTE_CATALOG_ENV_VAR, "")
    monkeypatch.delenv(cat_mod.CUSTOM_CATALOG_ENV_VAR, raising=False)
    monkeypatch.delenv(cat_mod.ENABLED_ENV_VAR, raising=False)


def _make_catalog(tmp_path, **kwargs):
    manager = kwargs.pop("manager", None) or FakeBundleManager()
    builtin_dir = tmp_path / "builtins"
    builtin_dir.mkdir(parents=True, exist_ok=True)
    registry = kwargs.pop("registry", None) or FakeRegistry(builtin_dir)
    pool = kwargs.pop("session_pool", None) or FakeSessionPool()
    catalog = ExtensionCatalog(
        manager=manager,
        registry=registry,
        session_pool=pool,
        cache_dir=tmp_path / "cache",
        **kwargs,
    )
    return catalog, manager, registry, pool


def _zip_bytes(manifest_id="demo_server"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "manifest.json",
            json.dumps(
                {"id": manifest_id, "name": "Demo Server", "version": "1.0.0"}
            ),
        )
    return buf.getvalue()


def _write_catalog_file(path, items):
    path.write_text(
        json.dumps({"schema_version": 1, "items": items}), encoding="utf-8"
    )
    return path


def _installable_item(url, checksum, item_id="demo_server", version="1.0.0"):
    return {
        "id": item_id,
        "name": "Demo Server",
        "version": version,
        "download_url": url,
        "checksum_sha256": checksum,
    }


def _serve_installable(tmp_path, http_server, item_id="demo_server"):
    """Serve a real ZIP + a catalog file pointing at it. Returns checksum."""
    zip_bytes = _zip_bytes(item_id)
    checksum = hashlib.sha256(zip_bytes).hexdigest()
    http_server.routes["/demo.zip"] = (200, zip_bytes)
    extra = _write_catalog_file(
        tmp_path / "extra.json",
        [_installable_item(_url(http_server, "/demo.zip"), checksum, item_id)],
    )
    return zip_bytes, checksum, extra


# -- Schema tests ----------------------------------------------------------

def test_normalize_extension_id():
    cases = {
        "DeepWiki MCP": "deepwiki_mcp",
        "brave-search": "brave-search",
        "  PDF__Toolkit!  ": "pdf_toolkit",
        "A  B!": "a_b",
        "_x_": "x",
        "9lives": "9lives",
    }
    for raw, expected in cases.items():
        got = normalize_extension_id(raw)
        assert got == expected
        assert normalize_extension_id(got) == got  # idempotent


def test_item_id_normalized_on_validate():
    item = ExtensionCatalogItem.model_validate(
        {"id": "Brave Search", "name": "Brave", "version": "1.0.0"}
    )
    assert item.id == "brave_search"


def test_invalid_version_rejected():
    with pytest.raises(ValidationError):
        ExtensionCatalogItem.model_validate(
            {"id": "demo", "name": "Demo", "version": "latest"}
        )


def test_alias_normalization():
    item = ExtensionCatalogItem.model_validate(
        {
            "id": "demo",
            "name": "Demo",
            "version": "1.0.0",
            "transport": "streamable_http",
            "runtime": "nodejs",
            "auth_strategy": None,
        }
    )
    assert item.transport == "streamable-http"
    assert item.runtime == "node"
    assert item.auth_strategy == "none"


def test_is_installable_matrix():
    base = {"id": "demo", "name": "Demo", "version": "1.0.0"}
    good_sha = "a" * 64

    no_url = ExtensionCatalogItem.model_validate(base)
    assert not is_installable(no_url)
    assert "no download URL" in installability_reason(no_url)

    no_sha = ExtensionCatalogItem.model_validate(
        {**base, "download_url": "https://example.com/x.zip"}
    )
    assert not is_installable(no_sha)
    assert "no checksum" in installability_reason(no_sha)

    bad_sha = ExtensionCatalogItem.model_validate(
        {**base, "download_url": "https://example.com/x.zip",
         "checksum_sha256": "xyz"}
    )
    assert not is_installable(bad_sha)
    assert "not a valid" in installability_reason(bad_sha)

    ok = ExtensionCatalogItem.model_validate(
        {**base, "download_url": "https://example.com/x.zip",
         "checksum_sha256": good_sha}
    )
    assert is_installable(ok)
    assert "Installable" in installability_reason(ok)


# -- Loading & merge tests ---------------------------------------------------

def test_builtin_catalog_loads(tmp_path):
    catalog, *_ = _make_catalog(tmp_path)
    items = catalog.list_items()
    assert len(items) >= 5
    ids = {i.id for i in items}
    assert "deepwiki" in ids
    # Builtin seeds are preview-only until ZIPs are published.
    assert all(not i.installable for i in items)


def test_merge_priority_custom_over_builtin_extra_over_custom(
    tmp_path, monkeypatch
):
    custom = _write_catalog_file(
        tmp_path / "custom.json",
        [{"id": "deepwiki", "name": "DeepWiki", "version": "9.9.9",
          "description": "custom"}],
    )
    extra = _write_catalog_file(
        tmp_path / "extra.json",
        [{"id": "deepwiki", "name": "DeepWiki", "version": "9.9.9",
          "description": "extra"}],
    )
    monkeypatch.setenv(cat_mod.CUSTOM_CATALOG_ENV_VAR, str(custom))
    catalog, *_ = _make_catalog(tmp_path, extra_paths=[extra])
    assert catalog.get_item("deepwiki").description == "extra"

    # Without extra, custom wins over builtin.
    catalog2, *_ = _make_catalog(tmp_path / "second")
    assert catalog2.get_item("deepwiki").description == "custom"


def test_malformed_items_skipped(tmp_path):
    extra = _write_catalog_file(
        tmp_path / "extra.json",
        [
            {"id": "broken", "name": "Broken"},  # missing version
            {"id": "good_one", "name": "Good", "version": "1.0.0"},
            "not-an-object",
        ],
    )
    catalog, *_ = _make_catalog(tmp_path, extra_paths=[extra])
    assert catalog.get_item("broken") is None
    assert catalog.get_item("good_one") is not None


# -- Remote fetch & cache tests -------------------------------------------------

def _remote_payload():
    return json.dumps(
        {"schema_version": 1,
         "items": [{"id": "remote_demo", "name": "Remote Demo",
                    "version": "1.0.0"}]}
    ).encode("utf-8")


def test_remote_fetch_positive_ttl_and_cache(tmp_path, http_server, monkeypatch):
    http_server.routes["/catalog.json"] = (200, _remote_payload())
    monkeypatch.setenv(
        cat_mod.REMOTE_CATALOG_ENV_VAR, _url(http_server, "/catalog.json")
    )
    catalog, *_ = _make_catalog(tmp_path)
    assert asyncio.run(catalog.ensure_fresh()) is True
    assert catalog.get_item("remote_demo") is not None
    assert http_server.hits["/catalog.json"] == 1
    assert (tmp_path / "cache" / cat_mod.REMOTE_CATALOG_CACHE_FILENAME).is_file()

    # Positive TTL: a second call must not hit the network.
    assert asyncio.run(catalog.ensure_fresh()) is True
    assert http_server.hits["/catalog.json"] == 1

    # A brand-new instance loads the disk cache without network.
    catalog2, *_ = _make_catalog(tmp_path)
    assert catalog2.get_item("remote_demo") is not None
    assert http_server.hits["/catalog.json"] == 1


def test_cache_ignored_when_url_changes(tmp_path, http_server, monkeypatch):
    http_server.routes["/catalog.json"] = (200, _remote_payload())
    monkeypatch.setenv(
        cat_mod.REMOTE_CATALOG_ENV_VAR, _url(http_server, "/catalog.json")
    )
    catalog, *_ = _make_catalog(tmp_path)
    assert asyncio.run(catalog.ensure_fresh()) is True

    monkeypatch.setenv(
        cat_mod.REMOTE_CATALOG_ENV_VAR, _url(http_server, "/other.json")
    )
    catalog2, *_ = _make_catalog(tmp_path)
    assert catalog2.get_item("remote_demo") is None


def test_negative_ttl_and_force_refresh(tmp_path, http_server, monkeypatch):
    monkeypatch.setenv(
        cat_mod.REMOTE_CATALOG_ENV_VAR, _url(http_server, "/missing.json")
    )
    catalog, *_ = _make_catalog(tmp_path)
    assert asyncio.run(catalog.ensure_fresh()) is False
    assert http_server.hits["/missing.json"] == 1
    # Negative TTL: no retry within the window.
    assert asyncio.run(catalog.ensure_fresh()) is False
    assert http_server.hits["/missing.json"] == 1
    # force=True bypasses the negative TTL.
    assert asyncio.run(catalog.refresh()) is False
    assert http_server.hits["/missing.json"] == 2
    assert catalog.get_status()["remote_last_error"]


def test_force_bypasses_positive_ttl(tmp_path, http_server, monkeypatch):
    http_server.routes["/catalog.json"] = (200, _remote_payload())
    monkeypatch.setenv(
        cat_mod.REMOTE_CATALOG_ENV_VAR, _url(http_server, "/catalog.json")
    )
    catalog, *_ = _make_catalog(tmp_path)
    assert asyncio.run(catalog.ensure_fresh()) is True
    assert asyncio.run(catalog.refresh()) is True
    assert http_server.hits["/catalog.json"] == 2


def test_kill_switch(tmp_path, http_server, monkeypatch):
    http_server.routes["/catalog.json"] = (200, _remote_payload())
    monkeypatch.setenv(
        cat_mod.REMOTE_CATALOG_ENV_VAR, _url(http_server, "/catalog.json")
    )
    monkeypatch.setenv(cat_mod.ENABLED_ENV_VAR, "false")
    catalog, *_ = _make_catalog(tmp_path)
    assert asyncio.run(catalog.ensure_fresh()) is False
    assert http_server.hits == {}


def test_offline_mode(tmp_path):
    catalog, *_ = _make_catalog(tmp_path)
    assert asyncio.run(catalog.ensure_fresh()) is True
    assert catalog.get_status()["remote_url_source"] == "disabled"
    assert all(i.id != "remote_demo" for i in catalog.list_items())


def test_catalog_size_cap(tmp_path, http_server, monkeypatch):
    http_server.routes["/catalog.json"] = (200, _remote_payload())
    monkeypatch.setenv(
        cat_mod.REMOTE_CATALOG_ENV_VAR, _url(http_server, "/catalog.json")
    )
    monkeypatch.setattr(cat_mod, "REMOTE_CATALOG_MAX_BYTES", 32)
    catalog, *_ = _make_catalog(tmp_path)
    assert asyncio.run(catalog.ensure_fresh()) is False
    assert "bytes" in (catalog.get_status()["remote_last_error"] or "")


# -- Install tests ---------------------------------------------------------------

def test_install_delegates_to_manager(tmp_path, http_server):
    zip_bytes, checksum, extra = _serve_installable(tmp_path, http_server)
    catalog, manager, registry, pool = _make_catalog(
        tmp_path, extra_paths=[extra]
    )
    logs = []
    result = asyncio.run(
        catalog.install_from_catalog("demo_server", progress_callback=logs.append)
    )
    assert manager.calls[0]["bytes"] == zip_bytes
    assert manager.calls[0]["source_filename"] == "demo_server-1.0.0.zip"
    assert result["source"] == "catalog"
    assert result["catalog_item_id"] == "demo_server"
    assert result["checksum_sha256"] == checksum
    assert pool.closed == []  # no prior installation -> no teardown
    assert any("SHA-256 verified" in line for line in logs)


def test_install_closes_existing_sessions(tmp_path, http_server):
    _, _, extra = _serve_installable(tmp_path, http_server)
    (tmp_path / "builtins").mkdir(exist_ok=True)
    registry = FakeRegistry(
        tmp_path / "builtins",
        existing={"demo_server": {"id": "demo_server", "is_bundle": True}},
    )
    catalog, manager, registry, pool = _make_catalog(
        tmp_path, extra_paths=[extra], registry=registry
    )
    asyncio.run(catalog.install_from_catalog("demo_server"))
    assert pool.closed == ["demo_server"]


def test_install_builtin_conflict(tmp_path, http_server):
    _, _, extra = _serve_installable(tmp_path, http_server)
    catalog, manager, registry, pool = _make_catalog(
        tmp_path, extra_paths=[extra]
    )
    (registry.builtin_dir / "demo_server.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ExtensionCatalogError) as ei:
        asyncio.run(catalog.install_from_catalog("demo_server"))
    assert ei.value.code == BUILTIN_CONFLICT
    assert manager.calls == []


def test_install_not_installable(tmp_path):
    extra = _write_catalog_file(
        tmp_path / "extra.json",
        [{"id": "preview_only", "name": "Preview", "version": "1.0.0"}],
    )
    catalog, manager, *_ = _make_catalog(tmp_path, extra_paths=[extra])
    with pytest.raises(ExtensionCatalogError) as ei:
        asyncio.run(catalog.install_from_catalog("preview_only"))
    assert ei.value.code == NOT_INSTALLABLE
    assert manager.calls == []


def test_install_item_not_found(tmp_path):
    catalog, *_ = _make_catalog(tmp_path)
    with pytest.raises(ExtensionCatalogError) as ei:
        asyncio.run(catalog.install_from_catalog("does_not_exist"))
    assert ei.value.code == ITEM_NOT_FOUND


def test_install_checksum_mismatch(tmp_path, http_server):
    _, _, extra = _serve_installable(tmp_path, http_server)
    bad = _write_catalog_file(
        tmp_path / "bad.json",
        [_installable_item(_url(http_server, "/demo.zip"), "0" * 64)],
    )
    catalog, manager, *_ = _make_catalog(tmp_path, extra_paths=[bad])
    with pytest.raises(ExtensionCatalogError) as ei:
        asyncio.run(catalog.install_from_catalog("demo_server"))
    assert ei.value.code == CHECKSUM_MISMATCH
    assert ei.value.details["expected"] == "0" * 64
    assert manager.calls == []


def test_install_unsafe_scheme(tmp_path):
    extra = _write_catalog_file(
        tmp_path / "extra.json",
        [_installable_item("file:///etc/passwd", "a" * 64)],
    )
    catalog, manager, *_ = _make_catalog(tmp_path, extra_paths=[extra])
    with pytest.raises(ExtensionCatalogError) as ei:
        asyncio.run(catalog.install_from_catalog("demo_server"))
    assert ei.value.code == UNSAFE_URL
    assert manager.calls == []


def test_install_size_cap(tmp_path, http_server, monkeypatch):
    _, _, extra = _serve_installable(tmp_path, http_server)
    monkeypatch.setattr(cat_mod, "MAX_EXTENSION_ZIP_BYTES", 8)
    catalog, manager, *_ = _make_catalog(tmp_path, extra_paths=[extra])
    with pytest.raises(ExtensionCatalogError) as ei:
        asyncio.run(catalog.install_from_catalog("demo_server"))
    assert ei.value.code == DOWNLOAD_TOO_LARGE
    assert manager.calls == []


def test_install_empty_body(tmp_path, http_server):
    http_server.routes["/demo.zip"] = (200, b"")
    extra = _write_catalog_file(
        tmp_path / "extra.json",
        [_installable_item(
            _url(http_server, "/demo.zip"), hashlib.sha256(b"").hexdigest()
        )],
    )
    catalog, manager, *_ = _make_catalog(tmp_path, extra_paths=[extra])
    with pytest.raises(ExtensionCatalogError) as ei:
        asyncio.run(catalog.install_from_catalog("demo_server"))
    assert ei.value.code == DOWNLOAD_EMPTY_BODY
    assert manager.calls == []


def test_concurrent_install_rejected(tmp_path, http_server):
    _, _, extra = _serve_installable(tmp_path, http_server)
    manager = FakeBundleManager()
    release = threading.Event()
    manager.block_on = release
    catalog, manager, *_ = _make_catalog(
        tmp_path, extra_paths=[extra], manager=manager
    )

    async def scenario():
        task1 = asyncio.create_task(catalog.install_from_catalog("demo_server"))
        # Wait until the manager thread is actually running (lock held).
        await asyncio.to_thread(manager.started.wait, 5)
        with pytest.raises(ExtensionCatalogError) as ei:
            await catalog.install_from_catalog("demo_server")
        assert ei.value.code == INSTALL_IN_PROGRESS
        release.set()
        result = await task1
        assert result["source"] == "catalog"

    asyncio.run(scenario())
    assert len(manager.calls) == 1


# -- Status & error contract tests -------------------------------------------------

def test_get_status_url_source(tmp_path, monkeypatch):
    catalog, *_ = _make_catalog(tmp_path)
    assert catalog.get_status()["remote_url_source"] == "disabled"
    monkeypatch.setenv(cat_mod.REMOTE_CATALOG_ENV_VAR, "https://example.com/c.json")
    assert catalog.get_status()["remote_url_source"] == "env_override"
    monkeypatch.delenv(cat_mod.REMOTE_CATALOG_ENV_VAR)
    assert catalog.get_status()["remote_url_source"] == "default"


def test_error_contract_and_http_mapping():
    exc = ExtensionCatalogError(
        "boom", code=ITEM_NOT_FOUND, details={"item_id": "x"}
    )
    payload = exc.to_dict()
    assert payload == {
        "error": "boom",
        "code": ITEM_NOT_FOUND,
        "details": {"item_id": "x"},
    }
    assert http_status_for(exc) == 404
    assert http_status_for(
        ExtensionCatalogError("c", code=BUILTIN_CONFLICT)
    ) == 409
