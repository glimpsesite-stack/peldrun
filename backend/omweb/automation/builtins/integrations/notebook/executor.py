# backend/omweb/automation/builtins/integrations/notebook/executor.py

"""Executors for ``notebook.list`` and ``notebook.read``.

Both read from ``services.notebook_source`` (the
``NotebookAdapter`` instance wired per-run by the composition
root). The adapter performs path traversal checks, size caps,
and folder existence checks; the executors translate its
exceptions into the ``error`` port.
"""

from __future__ import annotations

from omweb.automation.application.workflows.template import substitute
from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.ports.node_executor import (
    ExecutionContext,
    NodeResult,
)
from omweb.automation.shared.errors import ExecutionError


def _require_project_scope(
    context: ExecutionContext, node_id: str
) -> str:
    project_id = getattr(context.services, "project_id", None)
    if not isinstance(project_id, str) or not project_id.strip():
        raise ExecutionError(
            f"Node {node_id!r} requires a project-scoped "
            f"automation. This run is global and has no "
            f"notebook folder.",
            extra={
                "reason": "project_scope_required",
                "node_id": node_id,
            },
        )
    return project_id.strip()


class NotebookListExecutor:
    """Return every notebook in the project."""

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        if context.services is None:
            raise ExecutionError(
                f"Node {node.id!r} (notebook.list) requires "
                f"ExecutionServices.",
                extra={
                    "reason": "missing_services",
                    "node_id": node.id,
                },
            )
        project_id = _require_project_scope(context, node.id)
        try:
            adapter = context.services.require_notebook_source()
        except Exception as exc:
            raise ExecutionError(
                f"Node {node.id!r} (notebook.list) requires a "
                f"NotebookSource.",
                extra={
                    "reason": "missing_notebook_source",
                    "node_id": node.id,
                },
            ) from exc

        try:
            entries = await adapter.list_notebooks(project_id)
        except Exception as exc:
            return NodeResult(
                output={
                    "code": "notebook_list_failed",
                    "message": str(exc),
                    "type": type(exc).__name__,
                },
                selected_outputs=("error",),
                metadata={"reason": "list_exception"},
            )

        payload = [
            {
                "name": e.name,
                "display_name": e.display_name,
                "description": e.description,
                "size_bytes": int(e.size_bytes),
                "is_available": bool(e.is_available),
            }
            for e in entries
        ]
        return NodeResult(
            output={
                "notebooks": payload,
                "count": len(payload),
            },
            selected_outputs=("success",),
            metadata={"project_id": project_id},
        )


class NotebookReadExecutor:
    """Return the content of one notebook file."""

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        if context.services is None:
            raise ExecutionError(
                f"Node {node.id!r} (notebook.read) requires "
                f"ExecutionServices.",
                extra={
                    "reason": "missing_services",
                    "node_id": node.id,
                },
            )
        project_id = _require_project_scope(context, node.id)
        try:
            adapter = context.services.require_notebook_source()
        except Exception as exc:
            raise ExecutionError(
                f"Node {node.id!r} (notebook.read) requires a "
                f"NotebookSource.",
                extra={
                    "reason": "missing_notebook_source",
                    "node_id": node.id,
                },
            ) from exc

        params = node.parameters or {}
        raw_name = params.get("name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            return NodeResult(
                output={
                    "code": "missing_name",
                    "message": (
                        "notebook.read requires a non-empty "
                        "'name' parameter."
                    ),
                },
                selected_outputs=("error",),
            )
        name = substitute(raw_name, context.data_context).strip()
        if not name:
            return NodeResult(
                output={
                    "code": "empty_name",
                    "message": (
                        "The 'name' parameter resolved to an "
                        "empty string after template substitution."
                    ),
                },
                selected_outputs=("error",),
            )

        try:
            content = await adapter.read_notebook(
                project_id, name
            )
        except Exception as exc:
            return NodeResult(
                output={
                    "code": "notebook_read_failed",
                    "message": str(exc),
                    "type": type(exc).__name__,
                    "name": name,
                },
                selected_outputs=("error",),
                metadata={"reason": "read_exception"},
            )

        return NodeResult(
            output={
                "name": name,
                "content": content,
                "size_bytes": len(content.encode("utf-8")),
            },
            selected_outputs=("success",),
            metadata={"project_id": project_id},
        )


__all__ = ["NotebookListExecutor", "NotebookReadExecutor"]
