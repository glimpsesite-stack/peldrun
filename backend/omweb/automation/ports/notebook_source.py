# backend/omweb/automation/ports/notebook_source.py

"""Port for reading PELDRUN project notebooks from Automation.

Notebooks are Markdown files in a ``notebook/`` folder under the
project workspace, with metadata in ``index.json``. The existing
system manages them via the workspace API; Automation reads them
directly from disk through this port so a scheduled AI step can
cite a project notebook the same way a chat run does.

Design notes
------------

1. **Read-only, filesystem-backed.**

   Automation never modifies ``notebook/`` or ``index.json``.
   The port exposes only list + read operations. A future
   ``update_notebook`` operation would be Phase 9 work, gated by
   the Policy Broker.

2. **Markdown-only in V1.**

   Notebook entries are ``.md`` files. Other formats (embedded
   images, attachments) are not surfaced in Phase 7 -- they
   require a rendering pipeline that the plan explicitly defers.

3. **Metadata is best-effort.**

   ``index.json`` may be missing, malformed, or out of sync with
   the folder. The port treats the folder as the source of truth
   for *which* files exist, and uses ``index.json`` only to
   enrich the display name and description. A broken
   ``index.json`` produces a working listing with empty
   metadata fields, not a failure.

4. **Path traversal is blocked.**

   ``read_notebook`` calls the same ``resolve_safe_path`` guard
   that ``KnowledgeAdapter`` uses, so a compromised notebook
   name cannot escape the ``notebook/`` folder.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


# ---------------------------------------------------------------------------
# DTO
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NotebookEntry:
    """One notebook file.

    Attributes:
        name: Relative filename within the ``notebook/`` folder.
            Path separators use ``/`` for consistency with the
            knowledge adapter's ``KnowledgeFile.name``.
        display_name: Human-friendly title from ``index.json``,
            or ``name`` itself when the index does not carry a
            title for this entry.
        description: Optional free-text description from
            ``index.json``. ``None`` when absent or empty.
        size_bytes: On-disk file size.
        is_available: ``True`` when the file exists and is
            readable. ``False`` for entries that are declared in
            ``index.json`` but missing on disk (the plan's
            "treat missing files explicitly, not silently" rule).
    """

    name: str
    display_name: str
    description: str | None
    size_bytes: int
    is_available: bool


# ---------------------------------------------------------------------------
# Port
# ---------------------------------------------------------------------------


@runtime_checkable
class NotebookSourcePort(Protocol):
    """Read-only access to project notebooks."""

    async def list_notebooks(
        self, project_id: str
    ) -> list[NotebookEntry]:
        """Return every notebook entry the index declares.

        Files declared in ``index.json`` but missing on disk are
        returned with ``is_available=False`` -- the caller can
        decide whether to filter them out or show a warning.
        Files on disk but not in ``index.json`` are ALSO returned,
        with ``display_name=name`` and ``description=None``, so
        the caller sees the complete picture.
        """
        ...

    async def read_notebook(
        self, project_id: str, name: str
    ) -> str:
        """Return the UTF-8 text content of one notebook file.

        Raises:
            ValidationError: empty ``project_id`` or ``name``,
                or path traversal attempts.
            ExecutionError: missing file, unreadable file, or
                file exceeding the configured size cap.
        """
        ...


__all__ = ["NotebookEntry", "NotebookSourcePort"]
