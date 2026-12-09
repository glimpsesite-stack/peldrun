# backend/omweb/automation/adapters/agents/notebook_tool.py

"""Build ``WebToolAdapter`` instances wrapping a ``NotebookSource``.

Used by ``PeldrunAgentAdapter.run`` to expose the project's
notebook files as ``notebook_list`` and ``notebook_read`` tools to
the agent — but ONLY when the workflow author explicitly wires the
corresponding capability node into ``agent.run.tools``.

Unlike ``knowledge_search`` (which is auto-attached for every
project-scoped run), the notebook tools honour the user's explicit
selection: adding them to ``allowed_tools`` is the signal that the
agent should be able to call them.

Design notes
------------

* **Two tools, one module.** ``notebook_list`` and ``notebook_read``
  are two halves of the same capability (discover + read). Splitting
  them into separate modules would duplicate the parameter/format
  logic and force the adapter to import two paths. Keeping them
  together mirrors their single source (``NotebookSource``).

* **Lazily built per run.** Like ``knowledge_tool``, the adapters
  close over a ``NotebookSource`` bound to the run's project scope.
  A cached adapter would leak a project_id across runs.

* **Never raises.** All exceptions are converted into
  ``ToolResult(is_error=True)`` so the agent can decide whether to
  retry, apologize, or escalate.
"""

from __future__ import annotations

import logging
from typing import Any

from peldrun.tools.contract import ToolResult


logger = logging.getLogger(
    "omweb.automation.adapters.agents.notebook_tool"
)


_NOTEBOOK_LIST_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "required": [],
    # additionalProperties must be False so the model does not
    # hallucinate filters that the underlying adapter ignores.
    "additionalProperties": False,
}


_NOTEBOOK_LIST_DESCRIPTION = (
    "Return every Markdown notebook in the current project's "
    "`notebook/` folder. Each entry carries a `name` (the file "
    "name to pass to `notebook_read`), a display name, a short "
    "description when available, and an `is_available` flag "
    "(False means the index still references a file that has "
    "been deleted). ALWAYS call this before `notebook_read` "
    "when you do not already know the exact file name."
)


_NOTEBOOK_READ_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "name": {
            "type": "string",
            "description": (
                "Notebook file name, exactly as returned by "
                "`notebook_list` (e.g. `project-plan.md`). "
                "Relative paths are relative to the `notebook/` "
                "folder. Absolute paths and `..` segments are "
                "rejected."
            ),
        },
    },
    "required": ["name"],
    "additionalProperties": False,
}


_NOTEBOOK_READ_DESCRIPTION = (
    "Read the full text content of one Markdown notebook from "
    "the current project. Use `notebook_list` first to "
    "discover available names. Files larger than 1 MB are "
    "rejected to keep the prompt budget reasonable."
)


def build_notebook_list_tool(
    *,
    notebook_source: Any,
    project_id: str,
    workspace_root: str,
):
    """Return a ``WebToolAdapter`` for ``notebook_list``."""
    from omweb.adapters.core_adapter import WebToolAdapter

    async def _execute_notebook_list() -> ToolResult:
        try:
            entries = await notebook_source.list_notebooks(project_id)
        except Exception as exc:
            logger.warning(
                "notebook_list_tool.list_failed",
                extra={
                    "project_id": project_id,
                    "error": str(exc),
                },
            )
            return ToolResult(
                output=f"Notebook listing failed: {exc}",
                exit_code=1,
                is_error=True,
                metadata={
                    "error_code": "NOTEBOOK_LIST_FAILED",
                    "project_id": project_id,
                },
            )

        if not entries:
            return ToolResult(
                output=(
                    "No notebooks found in this project. The "
                    "project's `notebook/` folder is empty or "
                    "does not exist."
                ),
                exit_code=0,
                is_error=False,
                metadata={"count": 0},
            )

        lines: list[str] = [
            f"Found {len(entries)} notebook(s) in this project:",
            "",
        ]
        for entry in entries:
            status = "" if entry.is_available else "  [MISSING]"
            lines.append(f"- `{entry.name}`{status}")
            if entry.display_name and entry.display_name != entry.name:
                lines.append(f"  {entry.display_name}")
            if entry.description:
                lines.append(f"  {entry.description}")
            if entry.size_bytes > 0:
                lines.append(f"  ({entry.size_bytes} bytes)")
            lines.append("")

        return ToolResult(
            output="\n".join(lines),
            exit_code=0,
            is_error=False,
            metadata={"count": len(entries)},
        )

    return WebToolAdapter(
        name="notebook_list",
        description=_NOTEBOOK_LIST_DESCRIPTION,
        parameters=_NOTEBOOK_LIST_PARAMETERS,
        executor=_execute_notebook_list,
        workspace_root=str(workspace_root),
    )


def build_notebook_read_tool(
    *,
    notebook_source: Any,
    project_id: str,
    workspace_root: str,
):
    """Return a ``WebToolAdapter`` for ``notebook_read``."""
    from omweb.adapters.core_adapter import WebToolAdapter

    async def _execute_notebook_read(name: str) -> ToolResult:
        raw_name = str(name or "").strip()
        if not raw_name:
            return ToolResult(
                output="Error: 'name' must be non-empty.",
                exit_code=1,
                is_error=True,
                metadata={"error_code": "EMPTY_NAME"},
            )

        try:
            content = await notebook_source.read_notebook(
                project_id, raw_name
            )
        except Exception as exc:
            logger.warning(
                "notebook_read_tool.read_failed",
                extra={
                    "project_id": project_id,
                    "name": raw_name,
                    "error": str(exc),
                },
            )
            return ToolResult(
                output=f"Notebook read failed: {exc}",
                exit_code=1,
                is_error=True,
                metadata={
                    "error_code": "NOTEBOOK_READ_FAILED",
                    "project_id": project_id,
                    "name": raw_name,
                },
            )

        header = (
            f"### Content of `{raw_name}`\n\n"
        )
        return ToolResult(
            output=header + content,
            exit_code=0,
            is_error=False,
            metadata={
                "name": raw_name,
                "size_bytes": len(content.encode("utf-8")),
            },
        )

    return WebToolAdapter(
        name="notebook_read",
        description=_NOTEBOOK_READ_DESCRIPTION,
        parameters=_NOTEBOOK_READ_PARAMETERS,
        executor=_execute_notebook_read,
        workspace_root=str(workspace_root),
    )


__all__ = [
    "build_notebook_list_tool",
    "build_notebook_read_tool",
]
