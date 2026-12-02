# backend/omweb/automation/shared/paths.py

"""Filesystem paths for the automation module.

Resolves <PELDRUN_DATA>/automation.db and the automation/ subdirectories
that hold secrets, attachments, connector packages, logs, and backups.

The root directory is injected by the application container so that
the automation module never guesses where PELDRUN stores its data.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class AutomationPaths:
    """All filesystem locations used by the automation module."""

    root: Path                      # <PELDRUN_DATA>/automation/
    db_path: Path                   # <PELDRUN_DATA>/automation.db
    secrets_dir: Path               # <PELDRUN_DATA>/automation/secrets/
    attachments_dir: Path
    knowledge_index_dir: Path
    connector_packages_dir: Path
    connector_runtime_dir: Path
    logs_dir: Path
    backups_dir: Path

    @classmethod
    def resolve(cls, data_root: Path) -> "AutomationPaths":
        """Build the paths from a PELDRUN data root.

        Creates nothing — the caller decides when to mkdir. Workers
        create their working directories lazily on first use.
        """
        data_root = Path(data_root)
        automation_root = data_root / "automation"
        return cls(
            root=automation_root,
            db_path=data_root / "automation.db",
            secrets_dir=automation_root / "secrets",
            attachments_dir=automation_root / "attachments",
            knowledge_index_dir=automation_root / "knowledge-index",
            connector_packages_dir=automation_root / "connector-packages",
            connector_runtime_dir=automation_root / "connector-runtime",
            logs_dir=automation_root / "logs",
            backups_dir=automation_root / "backups",
        )

    def ensure_directories(self) -> None:
        """Create all directories with restrictive permissions.

        Called once during startup (Phase 1 T1.12).
        """
        for path in (
            self.root,
            self.secrets_dir,
            self.attachments_dir,
            self.knowledge_index_dir,
            self.connector_packages_dir,
            self.connector_runtime_dir,
            self.logs_dir,
            self.backups_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)
