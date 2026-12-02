# backend/omweb/automation/adapters/project/notebook_adapter.py

"""Filesystem-backed adapter for project notebooks.

Reads Markdown files from ``<workspace>/notebook/`` plus the
optional ``index.json`` metadata file that PELDRUN's notebook
system maintains.

Design notes
------------

1. **Folder is the source of truth, index is enrichment.**

   PELDRUN's existing notebook system writes ``index.json`` with
   ``{name, title, description}`` entries. If the index is
   missing, malformed, or stale, the adapter still returns the
   files that actually exist on disk. This mirrors
   ``project_prompting.list_knowledge_files``'s philosophy: the
   folder defines reality, metadata is a convenience layer.

2. **Missing-on-disk entries are surfaced, not hidden.**

   The plan (§16 "missing source policy") requires that an
   automation run must know when a cited source is no longer
   available. Returning a ``NotebookEntry`` with
   ``is_available=False`` lets the resolver record the citation
   AND flag the disappearance, instead of silently dropping the
   entry.

3. **Only Markdown in V1.**

   ``.md`` and ``.markdown`` extensions are listed. Other file
   types are ignored because rendering them (PDF, images, DOCX)
   is out of Phase 7's scope. The filter is a simple suffix
   check; if the user renames a file to ``.md``, it becomes
   visible on the next call.

4. **Path traversal uses the existing guard.**

   ``read_notebook`` calls ``omweb.projects.resolve_safe_path``
   for the same reason the knowledge adapter does -- the
   notebook name comes from automation input and could carry
   ``../`` segments. Reusing the helper keeps both adapters on
   the same defense.

5. **Size cap is enforced on read, not list.**

   Listing returns every file. Reading enforces a hard cap
   (default 1 MB) because prompt-injecting a 100 MB notebook
   is never useful. The cap matches
   ``KnowledgeAdapter._DEFAULT_MAX_BYTES`` so the two sources
   behave consistently.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Callable

from omweb.automation.ports.notebook_source import NotebookEntry
from omweb.automation.shared.errors import (
    ExecutionError,
    ValidationError,
)


logger = logging.getLogger(
    "omweb.automation.adapters.project.notebook_adapter"
)


#: Notebook folder name inside a workspace. Matches the plan's
#: §13 notebook layout (``<workspace>/notebook/``).
_NOTEBOOK_DIR_NAME = "notebook"

#: Index file name inside the notebook folder.
_INDEX_FILE_NAME = "index.json"

#: Recognised Markdown extensions. Case-insensitive.
_MARKDOWN_SUFFIXES = frozenset({".md", ".markdown"})

#: Default read cap. Same value as the knowledge adapter's.
_DEFAULT_MAX_BYTES = 1_000_000


class NotebookAdapter:
    """Filesystem-backed notebook reader."""

    def __init__(
        self,
        workspace_resolver: Callable[[str], Path],
        *,
        max_file_bytes: int = _DEFAULT_MAX_BYTES,
    ) -> None:
        if max_file_bytes <= 0:
            raise ValueError(
                "max_file_bytes must be positive, got "
                f"{max_file_bytes!r}"
            )
        self._resolve_workspace = workspace_resolver
        self._max_bytes = max_file_bytes

    async def list_notebooks(
        self, project_id: str
    ) -> list[NotebookEntry]:
        """Return every Markdown notebook in the project."""
        self._require_project_id(project_id)

        workspace = self._resolve_workspace(project_id)
        root = Path(workspace) / _NOTEBOOK_DIR_NAME
        if not root.is_dir():
            return []

        index = self._load_index(root)

        on_disk: dict[str, int] = {}
        for path in sorted(root.rglob("*")):
            try:
                if path.is_symlink() or not path.is_file():
                    continue
                rel = path.relative_to(root).as_posix()
                # Skip dot-files (temp files) and non-Markdown.
                if any(part.startswith(".") for part in rel.split("/")):
                    continue
                if path.suffix.lower() not in _MARKDOWN_SUFFIXES:
                    continue
                on_disk[rel] = path.stat().st_size
            except OSError:
                continue

        entries: list[NotebookEntry] = []

        # 1) Files present on disk (with metadata enrichment).
        for name, size in on_disk.items():
            meta = index.get(name) or {}
            display_name = (
                meta.get("title")
                if isinstance(meta.get("title"), str)
                and meta["title"].strip()
                else name
            )
            description = meta.get("description")
            if not isinstance(description, str) or not description.strip():
                description = None
            else:
                description = description.strip()
            entries.append(
                NotebookEntry(
                    name=name,
                    display_name=display_name,
                    description=description,
                    size_bytes=size,
                    is_available=True,
                )
            )

        # 2) Index entries whose file is gone -- surface them so
        #    the caller knows the citation is stale.
        for name, meta in index.items():
            if name in on_disk:
                continue
            display_name = (
                meta.get("title")
                if isinstance(meta.get("title"), str)
                and meta["title"].strip()
                else name
            )
            description = meta.get("description")
            if not isinstance(description, str) or not description.strip():
                description = None
            else:
                description = description.strip()
            entries.append(
                NotebookEntry(
                    name=name,
                    display_name=display_name,
                    description=description,
                    size_bytes=0,
                    is_available=False,
                )
            )

        return entries

    async def read_notebook(
        self, project_id: str, name: str
    ) -> str:
        """Return the text content of one notebook."""
        self._require_project_id(project_id)
        if not isinstance(name, str) or not name.strip():
            raise ValidationError(
                "Notebook name must be a non-empty string.",
                extra={"project_id": project_id, "name": name},
            )

        # Lazy import -- keeps the module load free of
        # ``omweb.projects`` transitively heavy imports.
        from omweb.projects import resolve_safe_path

        workspace = self._resolve_workspace(project_id)
        root = Path(workspace) / _NOTEBOOK_DIR_NAME
        if not root.is_dir():
            raise ExecutionError(
                f"Notebook folder does not exist for project "
                f"{project_id!r}.",
                extra={
                    "project_id": project_id,
                    "folder": str(root),
                },
            )

        try:
            target = resolve_safe_path(str(root), name)
        except Exception as exc:
            raise ValidationError(
                f"Invalid notebook path {name!r}: {exc}",
                extra={"project_id": project_id, "name": name},
            ) from exc

        if not target.is_file():
            raise ExecutionError(
                f"Notebook {name!r} not found.",
                extra={"project_id": project_id, "name": name},
            )

        try:
            stat = target.stat()
        except OSError as exc:
            raise ExecutionError(
                f"Cannot stat notebook {name!r}: {exc}",
                extra={"project_id": project_id, "name": name},
            ) from exc

        if stat.st_size > self._max_bytes:
            raise ExecutionError(
                f"Notebook {name!r} exceeds the "
                f"{self._max_bytes}-byte read limit "
                f"(actual: {stat.st_size} bytes).",
                extra={
                    "project_id": project_id,
                    "name": name,
                    "size": stat.st_size,
                    "limit": self._max_bytes,
                },
            )

        try:
            return target.read_text(
                encoding="utf-8", errors="replace"
            )
        except OSError as exc:
            raise ExecutionError(
                f"Cannot read notebook {name!r}: {exc}",
                extra={"project_id": project_id, "name": name},
            ) from exc

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    @staticmethod
    def _require_project_id(project_id: Any) -> None:
        if not isinstance(project_id, str) or not project_id.strip():
            raise ValidationError(
                "NotebookAdapter requires a non-empty project_id.",
                extra={"project_id": project_id},
            )

    @staticmethod
    def _load_index(root: Path) -> dict[str, dict[str, Any]]:
        """Return ``{name: {title, description}}`` from index.json.

        Malformed or missing index is tolerated: the adapter
        treats it as an empty metadata layer. A malformed index
        never blocks the listing -- that would be the same
        failure mode ``list_knowledge_files`` already refuses to
        adopt.
        """
        path = root / _INDEX_FILE_NAME
        if not path.is_file():
            return {}
        try:
            raw = json.loads(
                path.read_text(encoding="utf-8", errors="replace")
            )
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning(
                "NotebookAdapter: failed to read index.json "
                "(continuing without metadata): %s",
                exc,
            )
            return {}
        if not isinstance(raw, dict):
            return {}
        # Two shapes the index may use across versions:
        #   {"entries": [{name, title, description}, ...]}
        #   {"name.md": {title, description}, ...}
        entries = raw.get("entries")
        if isinstance(entries, list):
            result: dict[str, dict[str, Any]] = {}
            for item in entries:
                if not isinstance(item, dict):
                    continue
                name = item.get("name")
                if not isinstance(name, str) or not name.strip():
                    continue
                result[name.strip()] = {
                    "title": item.get("title"),
                    "description": item.get("description"),
                }
            return result
        # Fall through: treat top-level keys as file names.
        result = {}
        for key, value in raw.items():
            if isinstance(key, str) and isinstance(value, dict):
                result[key] = {
                    "title": value.get("title"),
                    "description": value.get("description"),
                }
        return result


__all__ = ["NotebookAdapter"]
