# backend/omweb/automation/builtins/integrations/skills_provider/executor.py

"""Executor for ``skills.provider``."""

from __future__ import annotations

from omweb.automation.application.workflows.template import substitute
from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.ports.node_executor import (
    ExecutionContext,
    NodeResult,
)


class SkillsProviderExecutor:
    """Emit a normalized list of skill IDs."""

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        params = node.parameters or {}
        raw = params.get("skill_ids") or []

        skills: list[str] = []
        if isinstance(raw, list):
            for entry in raw:
                if not isinstance(entry, str):
                    continue
                resolved = substitute(entry, context.data_context)
                if not isinstance(resolved, str):
                    resolved = str(resolved)
                v = resolved.strip()
                if v and v not in skills:
                    skills.append(v)

        return NodeResult(
            output={"skills": skills},
            selected_outputs=("skills",),
        )


__all__ = ["SkillsProviderExecutor"]
