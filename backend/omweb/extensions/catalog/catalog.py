# backend\omweb\extensions\catalog\catalog.py
"""
Extension Catalog -- remote + local catalog for one-click extension install.

This module mirrors ``omweb.skills.catalog.catalog.SkillCatalog`` (which in
turn mirrors ``omweb.provider_packages.catalog.ProviderPackageCatalog``)
but is specialized for MCP extensions. The design is intentionally
parallel so the frontend can render all catalogs with the same visual
pattern (two-tab UI, cards with brand color + icon + Install button).

Sources (in merge priority, lowest first)
==========================================
    1. **builtin**  -- ``builtin_catalog.json`` shipped with PELDRUN.
    2. **remote**   -- fetched from ``PELDRUN_EXTENSION_CATALOG_URL``.
    3. **custom**   -- local file at ``PELDRUN_EXTENSION_CATALOG_PATH``.
    4. **extra**    -- passed via constructor (tests only).

Design invariants
=================
    1. ``checksum_sha256`` is mandatory for install. No exception.
    2. HTTP(S)-only URL schemes.
    3. Streaming download with a hard byte cap (100 MB for the ZIP --
       bundles may vendor dependencies, so the cap matches the Provider
       Package limit rather than the 10 MB skill limit).
    4. Bounded redirect chain (max 3 hops).
    5. Atomic cache write via tmp + rename.
    6. Cache key includes source_url -- stale cache from a previous
       URL is ignored after the env var changes.
    7. Catalog item IDs are normalized to the canonical bundle-ID form
       so that ``catalogItem.id === installedExtension.id`` on the
       frontend.
    8. Install delegates to ``McpBundleManager.install_bundle`` -- the
       exact same code path as a manual ZIP upload (zip-slip guards,
       manifest normalization, dependency install, registry write,
       tool-cache invalidation). Config-only servers are published as
       manifest-only ZIPs so there is exactly ONE install pipeline.
    9. A catalog item whose ID collides with a builtin manifest is
       rejected with a conflict error. Builtins are never shadowed.
   10. Installs never auto-activate a server. The registered status is
       whatever the bundle manager defaults to ("ready"); the user
       configures credentials and activates explicitly.
   11. One in-flight install per item ID. The bundle manager replaces
       the bundle directory in place, so concurrent installs of the
       same item would race on the filesystem.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

import httpx

from omweb.extensions.bundle_manager import (
    McpBundleManager,
    mcp_bundle_manager as default_manager,
)
from omweb.extensions.catalog.errors import (
    BUILTIN_CONFLICT,
    CHECKSUM_MISMATCH,
    DOWNLOAD_EMPTY_BODY,
    DOWNLOAD_FAILED,
    DOWNLOAD_HTTP_ERROR,
    DOWNLOAD_TIMEOUT,
    DOWNLOAD_TOO_LARGE,
    INSTALL_IN_PROGRESS,
    INVALID_ITEM,
    ITEM_NOT_FOUND,
    NOT_INSTALLABLE,
    UNSAFE_URL,
    ExtensionCatalogError,
)
from omweb.extensions.catalog.schema import (
    ExtensionCatalogItem,
    installability_reason,
    is_installable,
    normalize_extension_id,
)
from omweb.extensions.mcp_pool import mcp_session_pool as default_session_pool
from omweb.extensions.registry import (
    ExtensionRegistry,
    extension_registry as default_registry,
)

logger = logging.getLogger("omweb.extensions.catalog")

# -- Constants ---------------------------------------------------------

BUILTIN_CATALOG_FILENAME = "builtin_catalog.json"
CUSTOM_CATALOG_ENV_VAR = "PELDRUN_EXTENSION_CATALOG_PATH"
REMOTE_CATALOG_ENV_VAR = "PELDRUN_EXTENSION_CATALOG_URL"
ENABLED_ENV_VAR = "PELDRUN_EXTENSION_CATALOG_ENABLED"

# Default remote catalog URL. Shipped with PELDRUN so the catalog works
# out of the box once the catalog repository is published. Operators
# override via env var, disable via empty string.
DEFAULT_REMOTE_CATALOG_URL = (
    "https://peldrunai.github.io/peldrun-extensions-catalog/catalog.json"
)

REMOTE_CATALOG_CACHE_FILENAME = "extension_catalog_remote_cache.json"
REMOTE_CATALOG_TTL_SECONDS = 24 * 60 * 60
# Negative cache TTL: after a FAILED remote fetch (HTTP error, network
# error, malformed body), do not retry for this many seconds. Without
# this, every catalog listing would hit the remote host again --
# spamming the logs and burning a network round-trip -- even when the
# host has been 404ing for days. Mirrors the skill catalog behavior.
REMOTE_CATALOG_NEGATIVE_TTL_SECONDS = 5 * 60
REMOTE_CATALOG_FETCH_TIMEOUT_SECONDS = 15.0
REMOTE_CATALOG_MAX_BYTES = 2 * 1024 * 1024
REMOTE_CATALOG_MAX_REDIRECTS = 3
REMOTE_CATALOG_CACHE_SCHEMA_VERSION = 1

# Timeout for the ZIP download itself. Bundles are usually small but may
# vendor dependencies; 120s is generous and still bounded.
DOWNLOAD_TIMEOUT_SECONDS = 120.0
MAX_DOWNLOAD_REDIRECTS = 3
MAX_EXTENSION_ZIP_BYTES = 100 * 1024 * 1024  # 100 MB hard cap


# -- Module-level helpers ----------------------------------------------

def _resolve_remote_catalog_url() -> str:
    """Resolve the effective remote catalog URL."""
    if REMOTE_CATALOG_ENV_VAR in os.environ:
        return os.environ[REMOTE_CATALOG_ENV_VAR].strip()
    return DEFAULT_REMOTE_CATALOG_URL


def _is_catalog_enabled() -> bool:
    """Feature kill switch. Default true."""
    raw = os.environ.get(ENABLED_ENV_VAR, "true").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _default_cache_dir() -> Path:
    """<backend>/data/ -- same location as the provider/skill caches."""
    backend_root = Path(__file__).resolve().parent.parent.parent.parent
    return backend_root / "data"


def _parse_catalog_payload(
    payload: Any,
    *,
    source_path: Path,
) -> Dict[str, ExtensionCatalogItem]:
    """
    Parse a decoded JSON payload into a dict keyed by item ID.

    Malformed items are logged and skipped; the rest of the catalog
    remains usable. IDs are normalized before validation so downstream
    lookups and frontend comparisons always use canonical form.
    """
    if not isinstance(payload, dict):
        logger.warning(
            "Extension catalog %s root is not an object (got %s); ignoring.",
            source_path,
            type(payload).__name__,
        )
        return {}

    raw_items = payload.get("items")
    if not isinstance(raw_items, list):
        logger.warning(
            "Extension catalog %s has no 'items' array (got %s); ignoring.",
            source_path,
            type(raw_items).__name__,
        )
        return {}

    items: Dict[str, ExtensionCatalogItem] = {}
    for idx, raw in enumerate(raw_items):
        if not isinstance(raw, dict):
            logger.warning(
                "Extension catalog %s: item at index %d is not an object; "
                "skipping.",
                source_path,
                idx,
            )
            continue

        if isinstance(raw.get("id"), str):
            raw = {**raw, "id": normalize_extension_id(raw["id"])}

        try:
            item = ExtensionCatalogItem.model_validate(raw)
        except Exception as exc:
            logger.warning(
                "Extension catalog %s: item %d failed validation (%s); "
                "skipping.",
                source_path,
                idx,
                exc,
            )
            continue

        if not item.id:
            continue

        item.installable = is_installable(item)
        item.installability_reason = installability_reason(item)
        items[item.id] = item

    return items


def _load_builtin_catalog() -> Dict[str, ExtensionCatalogItem]:
    """Load the shipped builtin catalog."""
    builtin_path = Path(__file__).resolve().parent / BUILTIN_CATALOG_FILENAME
    if not builtin_path.is_file():
        logger.info(
            "Builtin extension catalog not found at %s; starting empty.",
            builtin_path,
        )
        return {}
    try:
        # utf-8-sig tolerates a UTF-8 BOM (common when operators edit
        # JSON files with Windows Notepad) and reads plain UTF-8 too.
        raw = builtin_path.read_text(encoding="utf-8-sig")
        return _parse_catalog_payload(json.loads(raw), source_path=builtin_path)
    except Exception as exc:
        logger.warning("Builtin extension catalog unreadable: %s", exc)
        return {}


def _load_custom_catalog() -> Dict[str, ExtensionCatalogItem]:
    """Load the operator-configured custom catalog (if any)."""
    path_str = os.environ.get(CUSTOM_CATALOG_ENV_VAR, "").strip()
    if not path_str:
        return {}
    try:
        path = Path(path_str).expanduser().resolve()
    except Exception:
        return {}
    if not path.is_file():
        logger.warning("Custom extension catalog path %s does not exist.", path)
        return {}
    try:
        return _parse_catalog_payload(
            json.loads(path.read_text(encoding="utf-8-sig")),
            source_path=path,
        )
    except Exception as exc:
        logger.warning("Custom extension catalog unreadable: %s", exc)
        return {}


def _load_extra_paths(paths: Iterable[Path]) -> Dict[str, ExtensionCatalogItem]:
    """Load additional local catalog paths (tests). Highest priority."""
    merged: Dict[str, ExtensionCatalogItem] = {}
    for path in paths:
        try:
            if not path.is_file():
                continue
            items = _parse_catalog_payload(
                json.loads(path.read_text(encoding="utf-8-sig")),
                source_path=path,
            )
            merged.update(items)
        except Exception as exc:
            logger.warning("Extra extension catalog %s unreadable: %s", path, exc)
    return merged


# -- ExtensionCatalog ----------------------------------------------------

class ExtensionCatalog:
    """
    Merged extension catalog with remote fetch + install orchestration.

    Mirror of ``SkillCatalog`` with two extension-specific behaviors:

    * Install delegates to ``McpBundleManager.install_bundle`` (the
      manual-upload pipeline), wrapped in ``asyncio.to_thread`` because
      the manager is synchronous and may run pip/npm for minutes.
    * Before replacing an existing installation (upgrade), every
      workspace-bound MCP session for the server is closed so no
      orphaned subprocess keeps files locked (notably on Windows).

    Thread-safety: reads are safe without a lock because ``dict`` reads
    are atomic in CPython. Writes swap ``self._items`` in a single
    assignment, so concurrent readers see either old or new state.
    """

    def __init__(
        self,
        *,
        extra_paths: Optional[Iterable[Path]] = None,
        manager: Optional[McpBundleManager] = None,
        registry: Optional[ExtensionRegistry] = None,
        session_pool: Optional[Any] = None,
        cache_dir: Optional[Path] = None,
        ttl_seconds: int = REMOTE_CATALOG_TTL_SECONDS,
    ) -> None:
        self._extra_paths: List[Path] = [
            Path(p).expanduser().resolve() for p in (extra_paths or [])
        ]
        self._manager = manager or default_manager
        self._registry = registry or default_registry
        # Duck-typed: any object exposing
        # ``async close_server_sessions(server_id: str)``.
        self._session_pool = session_pool or default_session_pool

        self._cache_dir = cache_dir or _default_cache_dir()
        self._cache_path = self._cache_dir / REMOTE_CATALOG_CACHE_FILENAME
        self._ttl_seconds = int(ttl_seconds)

        self._builtin_items: Dict[str, ExtensionCatalogItem] = {}
        self._custom_items: Dict[str, ExtensionCatalogItem] = {}
        self._extra_items: Dict[str, ExtensionCatalogItem] = {}
        self._remote_items: Dict[str, ExtensionCatalogItem] = {}

        self._items: Dict[str, ExtensionCatalogItem] = {}
        self._remote_loaded_at: float = 0.0
        # Wall-clock timestamp of the last fetch ATTEMPT (success or
        # failure). Used for the negative cache: after a failure,
        # ``ensure_fresh`` must not retry until the negative TTL
        # elapses, regardless of ``_remote_loaded_at`` (which only
        # tracks SUCCESSFUL fetches).
        self._remote_last_attempt_at: float = 0.0
        self._remote_last_error: Optional[str] = None

        # One asyncio.Lock per item ID, created lazily inside the
        # running event loop. Guards against concurrent installs of
        # the same item (the bundle manager replaces directories in
        # place). Bounded by the catalog size; never evicted.
        self._install_locks: Dict[str, asyncio.Lock] = {}

        self.reload()

    # -- Reads -----------------------------------------------------------

    def list_items(self) -> List[ExtensionCatalogItem]:
        """Return every catalog item sorted by display name."""
        items = list(self._items.values())
        items.sort(key=lambda i: (i.display_name or i.name or i.id).lower())
        return items

    def get_item(self, item_id: str) -> Optional[ExtensionCatalogItem]:
        if not item_id:
            return None
        return self._items.get(normalize_extension_id(item_id))

    def get_or_raise(self, item_id: str) -> ExtensionCatalogItem:
        item = self.get_item(item_id)
        if item is None:
            raise ExtensionCatalogError(
                f"Extension catalog item {item_id!r} does not exist.",
                code=ITEM_NOT_FOUND,
                details={"item_id": item_id},
            )
        return item

    # -- Reload / refresh --------------------------------------------------

    def reload(self) -> int:
        """Reload from disk (no network). Returns item count."""
        self._builtin_items = _load_builtin_catalog()
        self._custom_items = _load_custom_catalog()
        self._extra_items = _load_extra_paths(self._extra_paths)
        self._load_remote_cache()
        self._rebuild_merged_items()
        logger.info(
            "Extension catalog reloaded: %d items "
            "(builtin=%d, custom=%d, extra=%d, remote=%d).",
            len(self._items),
            len(self._builtin_items),
            len(self._custom_items),
            len(self._extra_items),
            len(self._remote_items),
        )
        return len(self._items)

    def _rebuild_merged_items(self) -> None:
        """Merge priority (lowest first): builtin, remote, custom, extra."""
        merged: Dict[str, ExtensionCatalogItem] = {}
        merged.update(self._builtin_items)
        merged.update(self._remote_items)
        merged.update(self._custom_items)
        merged.update(self._extra_items)
        self._items = merged

    # -- Remote fetch --------------------------------------------------------

    async def ensure_fresh(self, force: bool = False) -> bool:
        """
        Fetch the remote catalog if stale or forced. Never raises.

        Two TTLs apply:

        * **Positive TTL** (default 24h): after a SUCCESSFUL fetch,
          skip further fetches until the TTL expires.
        * **Negative TTL** (5 min): after a FAILED fetch, skip retries
          so a persistently-404ing remote is not hit on every listing.

        ``force=True`` (the "Refresh" button) bypasses BOTH TTLs.
        """
        if not _is_catalog_enabled():
            return False

        url = _resolve_remote_catalog_url()
        if not url:
            return True  # offline mode, builtin only

        if not force:
            if self._remote_loaded_at > 0:
                age = time.time() - self._remote_loaded_at
                if age <= self._ttl_seconds:
                    return True
            if self._remote_last_attempt_at > 0:
                fail_age = time.time() - self._remote_last_attempt_at
                if fail_age <= REMOTE_CATALOG_NEGATIVE_TTL_SECONDS:
                    return False

        ok = await self._fetch_remote(url)
        if ok:
            self._rebuild_merged_items()
        return ok

    async def refresh(self) -> bool:
        """Force-fetch, ignoring TTL."""
        return await self.ensure_fresh(force=True)

    async def _fetch_remote(self, url: str) -> bool:
        """Download + cache the remote catalog. Never raises."""
        # Record the attempt timestamp BEFORE any I/O so the negative
        # cache covers all failure paths that follow.
        self._remote_last_attempt_at = time.time()

        if not url.lower().startswith(("http://", "https://")):
            msg = f"Extension catalog URL scheme not HTTP(S): {url!r}"
            logger.warning(msg)
            self._remote_last_error = msg
            return False

        try:
            async with httpx.AsyncClient(
                timeout=REMOTE_CATALOG_FETCH_TIMEOUT_SECONDS,
                follow_redirects=True,
                max_redirects=REMOTE_CATALOG_MAX_REDIRECTS,
            ) as client:
                async with client.stream("GET", url) as response:
                    if response.status_code != 200:
                        msg = (
                            f"Extension catalog HTTP {response.status_code} "
                            f"from {url}"
                        )
                        logger.warning(msg)
                        self._remote_last_error = msg
                        return False
                    content = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
                        content.extend(chunk)
                        if len(content) > REMOTE_CATALOG_MAX_BYTES:
                            msg = (
                                f"Extension catalog exceeds "
                                f"{REMOTE_CATALOG_MAX_BYTES} bytes"
                            )
                            logger.warning(msg)
                            self._remote_last_error = msg
                            return False
                    raw = json.loads(bytes(content).decode("utf-8"))
        except Exception as exc:
            msg = f"Extension catalog fetch failed: {exc}"
            logger.warning(msg)
            self._remote_last_error = msg
            return False

        # Structural validation. An EMPTY items array is a legitimate
        # state (a freshly-bootstrapped catalog repository); only
        # malformed payloads count as fetch errors.
        if not isinstance(raw, dict):
            self._remote_last_error = (
                "Extension catalog root is not a JSON object."
            )
            return False
        if not isinstance(raw.get("items"), list):
            self._remote_last_error = (
                "Extension catalog has no 'items' array."
            )
            return False

        items = _parse_catalog_payload(raw, source_path=Path(url))
        fetched_at = time.time()
        self._remote_items = items
        self._remote_loaded_at = fetched_at
        self._remote_last_error = None

        await asyncio.to_thread(self._write_remote_cache, items, url, fetched_at)
        logger.info(
            "Fetched %d items from extension catalog (%s).", len(items), url
        )
        return True

    def _load_remote_cache(self) -> bool:
        """Load the remote catalog from the on-disk cache (sync)."""
        url = _resolve_remote_catalog_url()
        if not url:
            self._remote_items = {}
            self._remote_loaded_at = 0.0
            return False

        if not self._cache_path.is_file():
            return False

        try:
            payload = json.loads(self._cache_path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Extension catalog cache unreadable: %s", exc)
            return False

        if not isinstance(payload, dict):
            return False

        meta = payload.get("_cache_meta")
        items_raw = payload.get("_items")
        if not isinstance(meta, dict) or not isinstance(items_raw, dict):
            return False

        if meta.get("schema_version") != REMOTE_CATALOG_CACHE_SCHEMA_VERSION:
            return False
        if meta.get("source_url") != url:
            return False

        items: Dict[str, ExtensionCatalogItem] = {}
        for item_id, item_dict in items_raw.items():
            if not isinstance(item_dict, dict):
                continue
            try:
                item = ExtensionCatalogItem.model_validate(item_dict)
                item.installable = is_installable(item)
                item.installability_reason = installability_reason(item)
                items[item_id] = item
            except Exception:
                continue

        self._remote_items = items
        self._remote_loaded_at = float(meta.get("fetched_at") or 0.0)
        logger.info(
            "Loaded %d items from extension catalog cache (age=%.1fs).",
            len(items),
            max(0.0, time.time() - self._remote_loaded_at),
        )
        return True

    def _write_remote_cache(
        self,
        items: Dict[str, ExtensionCatalogItem],
        url: str,
        fetched_at: float,
    ) -> None:
        """Persist the remote catalog to disk atomically. Never raises."""
        try:
            self._cache_dir.mkdir(parents=True, exist_ok=True)
            tmp = self._cache_path.with_suffix(".tmp")
            payload = {
                "_cache_meta": {
                    "schema_version": REMOTE_CATALOG_CACHE_SCHEMA_VERSION,
                    "fetched_at": fetched_at,
                    "source_url": url,
                    "item_count": len(items),
                },
                "_items": {k: v.model_dump() for k, v in items.items()},
            }
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            tmp.replace(self._cache_path)
        except Exception as exc:
            logger.warning("Extension catalog cache write failed: %s", exc)

    # -- Install -----------------------------------------------------------

    async def install_from_catalog(
        self,
        item_id: str,
        *,
        progress_callback: Optional[Callable[[str], None]] = None,
    ) -> Dict[str, Any]:
        """
        Download, verify, and install a catalog extension.

        Delegates the actual install to ``McpBundleManager.install_bundle``
        -- the same code path as a manual ZIP upload. This guarantees
        catalog installs pass through the exact same validation as
        uploads (zip-slip guards, manifest normalization, dependency
        install with rollback, registry write, tool-cache invalidation).

        ``McpBundleError`` from the install pipeline propagates unchanged
        (the router maps it); catalog-level failures raise
        ``ExtensionCatalogError`` with a stable code.
        """

        def _progress(message: str) -> None:
            """Fire the callback, swallowing consumer errors."""
            if progress_callback is None:
                return
            try:
                progress_callback(message)
            except Exception:
                pass

        # Best-effort refresh so a freshly published item is installable
        # without waiting for the listing endpoint's TTL.
        try:
            await self.ensure_fresh()
        except Exception:
            pass

        item = self.get_or_raise(item_id)

        if not is_installable(item):
            raise ExtensionCatalogError(
                f"Catalog item {item.id!r} cannot be installed: "
                f"{installability_reason(item)}",
                code=NOT_INSTALLABLE,
                details={"item_id": item.id, "reason": "not_installable"},
            )

        # Defensive: is_installable() guarantees non-None; narrow the
        # types for static checkers and add a runtime invariant check.
        if not item.download_url or not item.checksum_sha256:
            raise ExtensionCatalogError(
                f"Catalog item {item.id!r} is missing download_url or "
                f"checksum_sha256.",
                code=INVALID_ITEM,
                details={"item_id": item.id},
            )

        # Never shadow a builtin manifest. The registry treats the
        # presence of builtins/{id}.json as authoritative; a catalog
        # item with the same ID would create a confusing custom copy.
        builtin_path = self._registry.builtin_dir / f"{item.id}.json"
        if builtin_path.is_file():
            raise ExtensionCatalogError(
                f"Catalog item {item.id!r} conflicts with a builtin "
                f"extension. Builtins cannot be replaced from the catalog.",
                code=BUILTIN_CONFLICT,
                details={"item_id": item.id},
            )

        # One in-flight install per item. No await between the check
        # and the acquisition, so this is race-free on the event loop.
        lock = self._install_locks.setdefault(item.id, asyncio.Lock())
        if lock.locked():
            raise ExtensionCatalogError(
                f"An install for {item.id!r} is already in progress.",
                code=INSTALL_IN_PROGRESS,
                details={"item_id": item.id},
            )

        async with lock:
            display = item.display_name or item.name or item.id
            _progress(
                f"[system] Downloading {display} v{item.version} "
                f"from {item.download_url}"
            )

            expected_sha256 = item.checksum_sha256.strip().lower()
            zip_bytes = await self._download_zip(
                url=item.download_url,
                expected_sha256=expected_sha256,
                extension_hint=item.id,
            )

            _progress(
                f"[system] Downloaded {len(zip_bytes)} bytes; "
                f"SHA-256 verified."
            )

            # Upgrade safety: close every workspace-bound session for
            # the existing installation BEFORE the manager replaces the
            # bundle directory, so no orphaned subprocess keeps files
            # locked (Windows) or survives the replacement.
            await self._close_existing_sessions(item.id)

            _progress(
                f"[system] Installing bundle {item.id} v{item.version}..."
            )

            # The manager is synchronous and may run pip/npm for minutes;
            # run it in a worker thread to keep the event loop responsive.
            result = await asyncio.to_thread(
                self._manager.install_bundle,
                zip_bytes,
                source_filename=f"{item.id}-{item.version}.zip",
            )

            if not isinstance(result, dict):
                raise ExtensionCatalogError(
                    "Install pipeline returned an unexpected result type.",
                    details={
                        "item_id": item.id,
                        "result_type": type(result).__name__,
                    },
                )

            # Response-level provenance. Phase 2 additionally persists
            # install metadata inside the bundle directory.
            enriched = dict(result)
            enriched["source"] = "catalog"
            enriched["catalog_item_id"] = item.id
            enriched["catalog_version"] = item.version
            enriched["checksum_sha256"] = expected_sha256

            _progress(
                f"[system] Installation completed successfully "
                f"({item.id}@{item.version})."
            )
            return enriched

    async def _close_existing_sessions(self, extension_id: str) -> None:
        """Best-effort teardown of sessions for an existing installation."""
        try:
            existing = self._registry.get_extension(extension_id)
        except Exception as exc:
            logger.debug(
                "Registry lookup failed for %r (skipping session teardown): %s",
                extension_id,
                exc,
            )
            return
        if not existing:
            return
        try:
            await self._session_pool.close_server_sessions(extension_id)
        except Exception as exc:
            logger.warning(
                "Session teardown failed for %r before upgrade: %s",
                extension_id,
                exc,
            )

    async def _download_zip(
        self,
        *,
        url: str,
        expected_sha256: str,
        extension_hint: str,
    ) -> bytes:
        """Download, verify, and return the ZIP content."""
        scheme = (url or "").strip().lower()
        if not (scheme.startswith("http://") or scheme.startswith("https://")):
            raise ExtensionCatalogError(
                f"Extension {extension_hint!r} declares an unsafe download "
                f"URL scheme. Only http:// and https:// are allowed.",
                code=UNSAFE_URL,
                details={"item_id": extension_hint, "reason": "unsafe_url_scheme"},
            )

        content = bytearray()
        hasher = hashlib.sha256()

        try:
            async with httpx.AsyncClient(
                timeout=DOWNLOAD_TIMEOUT_SECONDS,
                follow_redirects=True,
                max_redirects=MAX_DOWNLOAD_REDIRECTS,
            ) as client:
                async with client.stream("GET", url) as response:
                    if response.status_code != 200:
                        raise ExtensionCatalogError(
                            f"Extension {extension_hint!r} download failed: "
                            f"HTTP {response.status_code}.",
                            code=DOWNLOAD_FAILED,
                            details={
                                "item_id": extension_hint,
                                "status_code": response.status_code,
                            },
                        )
                    async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
                        if not chunk:
                            continue
                        if len(content) + len(chunk) > MAX_EXTENSION_ZIP_BYTES:
                            raise ExtensionCatalogError(
                                f"Extension {extension_hint!r} download exceeds "
                                f"{MAX_EXTENSION_ZIP_BYTES} bytes. Aborting.",
                                code=DOWNLOAD_TOO_LARGE,
                                details={
                                    "item_id": extension_hint,
                                    "max_bytes": MAX_EXTENSION_ZIP_BYTES,
                                },
                            )
                        content.extend(chunk)
                        hasher.update(chunk)
        except ExtensionCatalogError:
            raise
        except httpx.TimeoutException as exc:
            raise ExtensionCatalogError(
                f"Extension {extension_hint!r} download timed out: {exc}",
                code=DOWNLOAD_TIMEOUT,
                details={"item_id": extension_hint},
            ) from exc
        except httpx.HTTPError as exc:
            raise ExtensionCatalogError(
                f"Extension {extension_hint!r} download failed: {exc}",
                code=DOWNLOAD_HTTP_ERROR,
                details={"item_id": extension_hint},
            ) from exc
        except Exception as exc:
            raise ExtensionCatalogError(
                f"Extension {extension_hint!r} download failed unexpectedly: "
                f"{exc}",
                code=DOWNLOAD_FAILED,
                details={"item_id": extension_hint},
            ) from exc

        if not content:
            raise ExtensionCatalogError(
                f"Extension {extension_hint!r} download returned empty body.",
                code=DOWNLOAD_EMPTY_BODY,
                details={"item_id": extension_hint},
            )

        actual = hasher.hexdigest()
        if actual != expected_sha256:
            raise ExtensionCatalogError(
                f"Extension {extension_hint!r} SHA-256 mismatch. Expected "
                f"{expected_sha256[:16]}..., got {actual[:16]}...",
                code=CHECKSUM_MISMATCH,
                details={
                    "item_id": extension_hint,
                    "expected": expected_sha256,
                    "actual": actual,
                },
            )

        logger.info(
            "Downloaded & verified extension %r (%d bytes, sha256=%s...).",
            extension_hint,
            len(content),
            actual[:16],
        )
        return bytes(content)

    # -- Status (debug) ------------------------------------------------------

    def get_status(self) -> Dict[str, Any]:
        """Snapshot for admin/debug endpoints. No side effects."""
        now = time.time()
        effective_url = _resolve_remote_catalog_url()
        explicit_override = (
            REMOTE_CATALOG_ENV_VAR in os.environ
            and bool(os.environ.get(REMOTE_CATALOG_ENV_VAR, "").strip())
        )
        explicit_disable = (
            REMOTE_CATALOG_ENV_VAR in os.environ
            and not os.environ.get(REMOTE_CATALOG_ENV_VAR, "").strip()
        )
        return {
            "enabled": _is_catalog_enabled(),
            "item_count": len(self._items),
            "builtin_count": len(self._builtin_items),
            "custom_count": len(self._custom_items),
            "extra_count": len(self._extra_items),
            "remote_count": len(self._remote_items),
            "remote_url_configured": bool(effective_url),
            "remote_url_effective": effective_url or None,
            "remote_url_source": (
                "env_override"
                if explicit_override
                else "disabled"
                if explicit_disable
                else "default"
            ),
            "remote_cache_age_seconds": (
                max(0.0, now - self._remote_loaded_at)
                if self._remote_loaded_at > 0
                else None
            ),
            "remote_last_attempt_age_seconds": (
                max(0.0, now - self._remote_last_attempt_at)
                if self._remote_last_attempt_at > 0
                else None
            ),
            "remote_ttl_seconds": self._ttl_seconds,
            "remote_negative_cache_ttl_seconds": (
                REMOTE_CATALOG_NEGATIVE_TTL_SECONDS
            ),
            "remote_last_error": self._remote_last_error,
            "cache_path": str(self._cache_path),
        }


# -- Singleton -----------------------------------------------------------

_instance: Optional[ExtensionCatalog] = None


def get_extension_catalog() -> ExtensionCatalog:
    """Return the process-wide ExtensionCatalog singleton."""
    global _instance
    if _instance is None:
        _instance = ExtensionCatalog()
    return _instance


def reset_extension_catalog_for_tests() -> None:
    """Reset the singleton. Tests only."""
    global _instance
    _instance = None


__all__ = [
    "BUILTIN_CATALOG_FILENAME",
    "CUSTOM_CATALOG_ENV_VAR",
    "REMOTE_CATALOG_ENV_VAR",
    "ENABLED_ENV_VAR",
    "DEFAULT_REMOTE_CATALOG_URL",
    "REMOTE_CATALOG_CACHE_FILENAME",
    "REMOTE_CATALOG_TTL_SECONDS",
    "REMOTE_CATALOG_NEGATIVE_TTL_SECONDS",
    "REMOTE_CATALOG_FETCH_TIMEOUT_SECONDS",
    "REMOTE_CATALOG_MAX_BYTES",
    "REMOTE_CATALOG_MAX_REDIRECTS",
    "REMOTE_CATALOG_CACHE_SCHEMA_VERSION",
    "DOWNLOAD_TIMEOUT_SECONDS",
    "MAX_DOWNLOAD_REDIRECTS",
    "MAX_EXTENSION_ZIP_BYTES",
    "ExtensionCatalog",
    "get_extension_catalog",
    "reset_extension_catalog_for_tests",
]
