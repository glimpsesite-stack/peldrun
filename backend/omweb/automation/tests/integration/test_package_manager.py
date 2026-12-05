# backend/omweb/automation/tests/integration/test_package_manager.py

"""Integration tests for connector package install / uninstall.

Covers:

  * Happy-path install: ZIP with a valid manifest -> row + dir.
  * Missing manifest -> ValidationError, no row, no dir.
  * Invalid manifest JSON -> ValidationError.
  * Manifest fails connector schema -> ValidationError.
  * Bundle collision -> ValidationError (cannot override bundled).
  * Concurrent install -> ConcurrencyError on second attempt.
  * Uninstall -> moves to trash, disables DB row.
  * Uninstall bundled -> ValidationError.
  * Uninstall nonexistent -> NotFoundError.
"""

from __future__ import annotations

import io
import json
import zipfile

import pytest
from sqlalchemy import text

from omweb.automation.connectors.package_manager import (
    install_package_from_zip,
    uninstall_package,
)
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import (
    ConcurrencyError,
    NotFoundError,
    ValidationError,
)


pytestmark = pytest.mark.asyncio


_NOW = "2025-06-15T12:00:00Z"


def _make_zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _valid_manifest(
    *,
    package_key: str = "test-pack",
    version: str = "1.0.0",
) -> bytes:
    return json.dumps(
        {
            "id": package_key,
            "name": "Test Pack",
            "version": version,
            "api_contract": "peldrun.connector.v1",
            "runtime": {
                "type": "python",
                "entry_point": "test_pack:Connector",
            },
            "auth": {"type": "username_password", "fields": []},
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
    ).encode("utf-8")


class TestInstall:
    async def test_happy_path(
        self,
        tmp_path,
        db_config: DatabaseConfig,
    ) -> None:
        packages_root = tmp_path / "packages"
        archive = _make_zip(
            {
                "manifest.json": _valid_manifest(),
                "connector.py": b"# placeholder",
                "manifest.json.meta": b"extra file",
            }
        )

        async with db_config.session_factory() as sess:
            result = await install_package_from_zip(
                session=sess,
                packages_root=packages_root,
                archive_bytes=archive,
                now_iso=_NOW,
            )
            await sess.commit()

        assert result.package_key == "test-pack"
        assert result.version == "1.0.0"
        assert result.source_hash
        assert result.installed_dir.is_dir()
        assert (
            result.installed_dir / "manifest.json"
        ).is_file()
        assert (result.installed_dir / "connector.py").is_file()

        # DB row exists.
        async with db_config.session_factory() as sess:
            row = (
                await sess.execute(
                    text(
                        "SELECT package_key, version, status, "
                        "source FROM connector_packages "
                        "WHERE package_key = :pk"
                    ),
                    {"pk": "test-pack"},
                )
            ).first()
        assert row is not None
        assert row.source == "installed"
        assert row.status == "active"

    async def test_missing_manifest(
        self,
        tmp_path,
        db_config: DatabaseConfig,
    ) -> None:
        packages_root = tmp_path / "packages"
        archive = _make_zip({"connector.py": b"# no manifest"})

        async with db_config.session_factory() as sess:
            with pytest.raises(ValidationError, match="manifest"):
                await install_package_from_zip(
                    session=sess,
                    packages_root=packages_root,
                    archive_bytes=archive,
                    now_iso=_NOW,
                )

        # No temp leftovers.
        assert not (packages_root / "installed" / ".tmp").exists() or (
            len(list((packages_root / "installed" / ".tmp").iterdir()))
            == 0
        )

    async def test_invalid_manifest_json(
        self,
        tmp_path,
        db_config: DatabaseConfig,
    ) -> None:
        packages_root = tmp_path / "packages"
        archive = _make_zip(
            {"manifest.json": b"not valid json {"}
        )
        async with db_config.session_factory() as sess:
            with pytest.raises(ValidationError, match="JSON"):
                await install_package_from_zip(
                    session=sess,
                    packages_root=packages_root,
                    archive_bytes=archive,
                    now_iso=_NOW,
                )

    async def test_invalid_manifest_schema(
        self,
        tmp_path,
        db_config: DatabaseConfig,
    ) -> None:
        packages_root = tmp_path / "packages"
        # Missing required fields (id, runtime, etc.)
        archive = _make_zip(
            {"manifest.json": b'{"name": "x"}'}
        )
        async with db_config.session_factory() as sess:
            with pytest.raises(ValidationError, match="Manifest"):
                await install_package_from_zip(
                    session=sess,
                    packages_root=packages_root,
                    archive_bytes=archive,
                    now_iso=_NOW,
                )

    async def test_cannot_override_bundled(
        self,
        tmp_path,
        db_config: DatabaseConfig,
    ) -> None:
        packages_root = tmp_path / "packages"
        bundled_dir = packages_root / "bundled" / "test-pack"
        bundled_dir.mkdir(parents=True)
        (bundled_dir / "manifest.json").write_bytes(
            _valid_manifest()
        )

        archive = _make_zip(
            {"manifest.json": _valid_manifest()}
        )
        async with db_config.session_factory() as sess:
            with pytest.raises(
                ValidationError, match="bundled"
            ):
                await install_package_from_zip(
                    session=sess,
                    packages_root=packages_root,
                    archive_bytes=archive,
                    now_iso=_NOW,
                )

    async def test_concurrent_install_rejected(
        self,
        tmp_path,
        db_config: DatabaseConfig,
    ) -> None:
        packages_root = tmp_path / "packages"
        archive = _make_zip(
            {"manifest.json": _valid_manifest()}
        )

        async with db_config.session_factory() as sess:
            await install_package_from_zip(
                session=sess,
                packages_root=packages_root,
                archive_bytes=archive,
                now_iso=_NOW,
            )
            await sess.commit()

        async with db_config.session_factory() as sess:
            with pytest.raises(ConcurrencyError):
                await install_package_from_zip(
                    session=sess,
                    packages_root=packages_root,
                    archive_bytes=archive,
                    now_iso=_NOW,
                )


class TestUninstall:
    async def test_happy_path(
        self,
        tmp_path,
        db_config: DatabaseConfig,
    ) -> None:
        packages_root = tmp_path / "packages"
        archive = _make_zip(
            {"manifest.json": _valid_manifest()}
        )
        async with db_config.session_factory() as sess:
            await install_package_from_zip(
                session=sess,
                packages_root=packages_root,
                archive_bytes=archive,
                now_iso=_NOW,
            )
            await sess.commit()

        async with db_config.session_factory() as sess:
            result = await uninstall_package(
                session=sess,
                packages_root=packages_root,
                package_key="test-pack",
                version="1.0.0",
                now_iso=_NOW,
            )
            await sess.commit()

        assert result.removed_dir is not None
        assert not result.removed_dir.exists()

        # DB row is disabled, not deleted (preserves FK).
        async with db_config.session_factory() as sess:
            row = (
                await sess.execute(
                    text(
                        "SELECT status FROM connector_packages "
                        "WHERE package_key = :pk"
                    ),
                    {"pk": "test-pack"},
                )
            ).first()
        assert row.status == "disabled"

    async def test_missing_package_404(
        self,
        tmp_path,
        db_config: DatabaseConfig,
    ) -> None:
        async with db_config.session_factory() as sess:
            with pytest.raises(NotFoundError):
                await uninstall_package(
                    session=sess,
                    packages_root=tmp_path / "packages",
                    package_key="not-installed",
                    version="1.0.0",
                    now_iso=_NOW,
                )

    async def test_cannot_uninstall_bundled(
        self,
        tmp_path,
        db_config: DatabaseConfig,
    ) -> None:
        packages_root = tmp_path / "packages"
        packages_root.mkdir(parents=True)

        async with db_config.session_factory() as sess:
            await sess.execute(
                text(
                    "INSERT INTO connector_packages ("
                    "id, package_key, version, name, "
                    "manifest_json, source, source_hash, "
                    "status, created_at, updated_at"
                    ") VALUES ("
                    "'pkg-bundled', 'bundled-pack', '1.0.0', "
                    "'B', '{}', 'bundled', 'aaaa', 'active', "
                    ":now, :now"
                    ")"
                ),
                {"now": _NOW},
            )
            await sess.commit()

        async with db_config.session_factory() as sess:
            with pytest.raises(
                ValidationError, match="bundled"
            ):
                await uninstall_package(
                    session=sess,
                    packages_root=packages_root,
                    package_key="bundled-pack",
                    version="1.0.0",
                    now_iso=_NOW,
                )


__all__: list[str] = []
