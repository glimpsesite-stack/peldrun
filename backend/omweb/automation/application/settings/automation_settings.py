# backend/omweb/automation/application/settings/automation_settings.py

"""Persistent runtime settings for the automation platform.

Unlike the static YAML config that ships with the repo, these
values are edited by the operator from ``/automations/settings``.
They control worker tuning (batch sizes, lease durations, poll
intervals) and are read on every worker construction.

Storage
-------
JSON file at ``<storage_root>/automation_settings.json``. A JSON
file (rather than a DB table) is chosen because:

  * Settings must be readable BEFORE ``create_database`` runs —
    lease durations are passed INTO the engine bootstrap path.
  * A DB table would require a migration every time a new field
    lands.
  * The file is tiny (< 2 KB) and edited infrequently.

Concurrency
-----------
Writes use atomic replace (``os.replace``). Two simultaneous
PATCH requests are serialized by an asyncio.Lock. Readers always
see a complete JSON snapshot, never a partial file.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


logger = logging.getLogger(
    "omweb.automation.application.settings"
)


_MIN_LEASE_SECONDS = 30
_MAX_LEASE_SECONDS = 3600
_MIN_POLL_INTERVAL = 1.0
_MAX_POLL_INTERVAL = 60.0
_MIN_BATCH_SIZE = 1
_MAX_BATCH_SIZE = 100
_MIN_SLA_HOURS = 1
_MAX_SLA_HOURS = 168
_MIN_ARCHIVE_HOURS = 1
_MAX_ARCHIVE_HOURS = 720

@dataclass
class AutomationSettings:
    """Tunable worker parameters, persisted to disk.

    Every field has a conservative default matching the
    pre-settings behaviour, so an installation that never
    touches the settings page behaves exactly like before.
    """

    # --- Inbox worker ---
    inbox_batch_size: int = 5
    """Events claimed per pass. Higher = faster drain, but each
    event holds a DB transaction longer. 5 keeps the transaction
    short while still amortizing the SELECT."""

    inbox_worker_idle_sleep_seconds: float = 1.0
    """Sleep between empty passes."""

    inbox_retry_after_seconds: int = 30
    """Delay before retrying a failed event claim."""

    # --- Run worker ---
    run_lease_duration_seconds: int = 300
    """Lease on a queue item. 300s covers even the slowest
    DeepSeek call plus retries. Anything shorter lets the
    RecoveryWorker reclaim a still-processing item."""

    run_recover_interval_seconds: int = 30
    """How often the RunWorker scans for expired leases."""

    run_idle_sleep_seconds: float = 0.5
    """Sleep between empty lease attempts."""

    # --- Outbox worker ---
    outbox_lease_duration_seconds: int = 60
    """Lease on an outbox delivery."""

    # --- Connector poller ---
    connector_poll_interval_seconds: float = 5.0
    """How often the poller walks active connections."""

    # --- Support cases ---
    case_human_sla_hours: int = 24
    """Hours a human operator keeps sole control before the bot
    resumes automatically. Applies whenever ``handling_mode``
    becomes ``"human"`` via a manual reply or ``escalate_case``.
    Lower values mean the bot comes back faster; higher values
    give the operator more breathing room."""

    case_default_status: str = "open"
    """Status a NEW case starts in. Allowed values:
    ``"open"`` (operator must review before the bot replies) or
    ``"waiting_customer"`` (the bot already replied). Applied
    only when ``dispatch_inbound_event`` creates a case; reused
    cases keep their existing status."""

    case_auto_archive_enabled: bool = False
    """When True, the archive worker moves stale cases to
    ``archived_at`` after ``case_auto_archive_after_hours``.
    Defaults to False so operators can enable it explicitly
    once they trust the criteria."""

    case_auto_archive_after_hours: int = 24
    """Age in hours after which an idle case becomes eligible
    for archiving. Only consulted when
    ``case_auto_archive_enabled`` is True."""

    def validate(self) -> "AutomationSettings":
        """Clamp every field to a safe range (never raises).

        Invalid values are clamped with a warning so a typo can
        never take down a running platform. The clamped values
        ARE persisted on the next PATCH, so a subsequent GET
        reflects the effective values rather than the raw typed
        values.
        """
        def _clamp_int(name, value, lo, hi, default):
            try:
                v = int(value)
            except (TypeError, ValueError):
                logger.warning(
                    "settings.invalid_%s", name,
                    extra={"value": value, "using": default},
                )
                return default
            if v < lo or v > hi:
                logger.warning(
                    "settings.out_of_range_%s", name,
                    extra={"value": v, "lo": lo, "hi": hi},
                )
                return max(lo, min(hi, v))
            return v

        def _clamp_float(name, value, lo, hi, default):
            try:
                v = float(value)
            except (TypeError, ValueError):
                logger.warning(
                    "settings.invalid_%s", name,
                    extra={"value": value, "using": default},
                )
                return default
            if v < lo or v > hi:
                logger.warning(
                    "settings.out_of_range_%s", name,
                    extra={"value": v, "lo": lo, "hi": hi},
                )
                return max(lo, min(hi, v))
            return v

        self.inbox_batch_size = _clamp_int(
            "inbox_batch_size", self.inbox_batch_size,
            _MIN_BATCH_SIZE, _MAX_BATCH_SIZE, 5,
        )
        self.inbox_worker_idle_sleep_seconds = _clamp_float(
            "inbox_worker_idle_sleep_seconds",
            self.inbox_worker_idle_sleep_seconds,
            0.1, 10.0, 1.0,
        )
        self.inbox_retry_after_seconds = _clamp_int(
            "inbox_retry_after_seconds",
            self.inbox_retry_after_seconds, 1, 600, 30,
        )
        self.run_lease_duration_seconds = _clamp_int(
            "run_lease_duration_seconds",
            self.run_lease_duration_seconds,
            _MIN_LEASE_SECONDS, _MAX_LEASE_SECONDS, 300,
        )
        self.run_recover_interval_seconds = _clamp_int(
            "run_recover_interval_seconds",
            self.run_recover_interval_seconds, 5, 600, 30,
        )
        self.run_idle_sleep_seconds = _clamp_float(
            "run_idle_sleep_seconds",
            self.run_idle_sleep_seconds, 0.1, 10.0, 0.5,
        )
        self.outbox_lease_duration_seconds = _clamp_int(
            "outbox_lease_duration_seconds",
            self.outbox_lease_duration_seconds,
            _MIN_LEASE_SECONDS, _MAX_LEASE_SECONDS, 60,
        )
        self.connector_poll_interval_seconds = _clamp_float(
            "connector_poll_interval_seconds",
            self.connector_poll_interval_seconds,
            _MIN_POLL_INTERVAL, _MAX_POLL_INTERVAL, 5.0,
        )
        self.case_human_sla_hours = _clamp_int(
            "case_human_sla_hours", self.case_human_sla_hours,
            _MIN_SLA_HOURS, _MAX_SLA_HOURS, 24,
        )
        # case_default_status is an enum-like string; clamp only
        # the two allowed values, fallback to "open".
        if self.case_default_status not in ("open", "waiting_customer"):
            logger.warning(
                "settings.invalid_case_default_status",
                extra={
                    "value": self.case_default_status,
                    "using": "open",
                },
            )
            self.case_default_status = "open"
        # case_auto_archive_enabled is a boolean; coerce robustly.
        if not isinstance(self.case_auto_archive_enabled, bool):
            logger.warning(
                "settings.invalid_case_auto_archive_enabled",
                extra={
                    "value": self.case_auto_archive_enabled,
                    "using": False,
                },
            )
            self.case_auto_archive_enabled = False
        self.case_auto_archive_after_hours = _clamp_int(
            "case_auto_archive_after_hours",
            self.case_auto_archive_after_hours,
            _MIN_ARCHIVE_HOURS, _MAX_ARCHIVE_HOURS, 24,
        )
        return self


class AutomationSettingsStore:
    """Loads, saves, and caches the settings JSON."""

    def __init__(self, settings_path: Path) -> None:
        self._path = Path(settings_path)
        self._lock = asyncio.Lock()
        self._cache: AutomationSettings | None = None

    def load(self) -> AutomationSettings:
        """Return the effective settings (from cache or disk)."""
        if self._cache is not None:
            return self._cache

        if not self._path.is_file():
            self._cache = AutomationSettings()
            return self._cache

        try:
            raw = json.loads(
                self._path.read_text(encoding="utf-8")
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "settings.read_failed: %s (using defaults)", exc
            )
            self._cache = AutomationSettings()
            return self._cache

        if not isinstance(raw, dict):
            logger.warning(
                "settings.not_a_dict (using defaults)"
            )
            self._cache = AutomationSettings()
            return self._cache

        known = set(AutomationSettings.__dataclass_fields__)
        filtered = {k: v for k, v in raw.items() if k in known}
        try:
            settings = AutomationSettings(**filtered)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "settings.construct_failed: %s (using defaults)",
                exc,
            )
            settings = AutomationSettings()
        self._cache = settings.validate()
        return self._cache

    async def save(
        self, updates: dict[str, Any]
    ) -> AutomationSettings:
        """Merge ``updates`` into the current settings and persist."""
        async with self._lock:
            current = self.load()
            merged_raw = asdict(current)
            for k, v in updates.items():
                if k in merged_raw:
                    merged_raw[k] = v
            merged = AutomationSettings(**merged_raw)
            merged.validate()

            self._path.parent.mkdir(
                parents=True, exist_ok=True
            )
            tmp = self._path.with_suffix(".json.tmp")
            payload = asdict(merged)
            payload["_updated_at"] = (
                datetime.now(tz=timezone.utc)
                .isoformat()
                .replace("+00:00", "Z")
            )
            tmp.write_text(
                json.dumps(payload, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            os.replace(tmp, self._path)
            self._cache = merged
            logger.info(
                "settings.saved",
                extra={
                    "path": str(self._path),
                    "keys": sorted(updates.keys()),
                },
            )
            return merged

    def invalidate_cache(self) -> None:
        self._cache = None


_STORE: AutomationSettingsStore | None = None


def init_automation_settings(
    settings_path: Path,
) -> AutomationSettingsStore:
    global _STORE
    _STORE = AutomationSettingsStore(settings_path)
    return _STORE


def get_automation_settings_store() -> AutomationSettingsStore:
    if _STORE is None:
        raise RuntimeError(
            "AutomationSettingsStore not initialized. "
            "Call init_automation_settings(path) in main.py "
            "lifespan before any worker is constructed."
        )
    return _STORE


__all__ = [
    "AutomationSettings",
    "AutomationSettingsStore",
    "get_automation_settings_store",
    "init_automation_settings",
]
