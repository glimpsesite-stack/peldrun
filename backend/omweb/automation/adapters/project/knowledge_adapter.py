# backend/omweb/automation/adapters/project/knowledge_adapter.py

"""Adapter for reading PELDRUN Knowledge Base files.

Wraps ``project_prompting.list_knowledge_files`` and the workspace
resolver behind the read slice of ``ProjectContextPort``. The
knowledge folder lives at ``<workspace>/.peldrun/knowledge/`` and
is managed by the existing ``project_knowledge`` router; this
adapter reads it, never writes.

Design notes
------------

1. **The workspace resolver is injected.**

   Production uses ``_get_project_workspace_path`` from
   ``omweb.routers.projects``. Tests pass a lambda returning a temp
   directory. The adapter never imports ``_get_project_workspace_path``
   at module level -- that would tie the automation test suite to
   ``omweb.routers.projects``'s full import graph.

2. **Path traversal is blocked at the port boundary.**

   ``read_knowledge_file`` calls ``resolve_safe_path`` before any
   filesystem access, matching the existing router's own defense.
   This is critical because knowledge filenames come from
   automation input (potentially indirect, e.g., via an AI step
   decision) and could carry ``../`` segments.

3. **File-size cap is enforced on read, not list.**

   ``list_knowledge_files`` returns every visible file -- the
   caller decides whether it fits its token budget. ``read_*``
   enforces a hard cap because reading a 100 MB file into memory
   is never useful for prompt assembly. Default cap: 1 MB, which
   covers every realistic reference doc.

4. **UTF-8 with replacement.**

   Binary files (PDF, images) are not read here; the port's
   ``read_knowledge_file`` contract is "text content". Reading
   with ``errors='replace'`` lets a mislabeled text file succeed
   without crashing the caller -- the caller checks for the
   replacement character and treats it as unreadable if needed.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable

from omweb.automation.ports.project_context import KnowledgeFile
from omweb.automation.shared.errors import (
    ExecutionError,
    ValidationError,
)


logger = logging.getLogger(
    "omweb.automation.adapters.project.knowledge_adapter"
)


#: Default cap on a single knowledge file read. Large enough for
#: realistic reference docs (contracts, specs); small enough that
#: accidental binary reads fail fast.
_DEFAULT_MAX_BYTES = 1_000_000


class KnowledgeAdapter:
    """Read-only Knowledge Base access."""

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

    async def list_knowledge_files(
        self, project_id: str
    ) -> list[KnowledgeFile]:
        """Return every visible file in the project's knowledge folder."""
        self._require_project_id(project_id)
        # Lazy import -- ``project_prompting`` pulls in nothing heavy
        # today, but keeping the import at call time is cheap and
        # preserves the adapter's "no dependencies at module load"
        # rule.
        from omweb.projects.project_prompting import (
            list_knowledge_files as _list_files,
        )

        workspace = self._resolve_workspace(project_id)
        raw = _list_files(workspace) or []

        result: list[KnowledgeFile] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            path = item.get("path")
            size = item.get("size")
            if (
                not isinstance(name, str)
                or not isinstance(path, str)
                or not isinstance(size, int)
            ):
                continue
            result.append(
                KnowledgeFile(name=name, path=path, size=size)
            )
        return result

    async def read_knowledge_file(
        self, project_id: str, name: str
    ) -> str:
        """Return the UTF-8 text content of one knowledge file."""
        self._require_project_id(project_id)
        if not isinstance(name, str) or not name.strip():
            raise ValidationError(
                "Knowledge file name must be a non-empty string.",
                extra={"project_id": project_id, "name": name},
            )

        # Lazy imports -- see ``list_knowledge_files``.
        from omweb.projects.project_prompting import (
            knowledge_dir,
        )
        from omweb.projects import resolve_safe_path

        workspace = self._resolve_workspace(project_id)
        root = knowledge_dir(workspace)
        if not root.is_dir():
            raise ExecutionError(
                f"Knowledge folder does not exist for project "
                f"{project_id!r}.",
                extra={
                    "project_id": project_id,
                    "folder": str(root),
                },
            )

        # Raises on traversal attempts or escaping symlinks.
        try:
            target = resolve_safe_path(str(root), name)
        except Exception as exc:
            raise ValidationError(
                f"Invalid knowledge file path {name!r}: {exc}",
                extra={
                    "project_id": project_id,
                    "name": name,
                },
            ) from exc

        if not target.is_file():
            raise ExecutionError(
                f"Knowledge file {name!r} not found.",
                extra={
                    "project_id": project_id,
                    "name": name,
                },
            )

        try:
            stat = target.stat()
        except OSError as exc:
            raise ExecutionError(
                f"Cannot stat knowledge file {name!r}: {exc}",
                extra={
                    "project_id": project_id,
                    "name": name,
                },
            ) from exc

        if stat.st_size > self._max_bytes:
            raise ExecutionError(
                f"Knowledge file {name!r} exceeds the "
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
                f"Cannot read knowledge file {name!r}: {exc}",
                extra={
                    "project_id": project_id,
                    "name": name,
                },
            ) from exc

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    @staticmethod
    def _require_project_id(project_id: Any) -> None:
        if not isinstance(project_id, str) or not project_id.strip():
            raise ValidationError(
                "KnowledgeAdapter requires a non-empty project_id.",
                extra={"project_id": project_id},
            )


__all__ = ["KnowledgeAdapter"]
