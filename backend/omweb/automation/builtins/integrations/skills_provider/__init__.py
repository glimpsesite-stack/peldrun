# backend/omweb/automation/builtins/integrations/skills_provider/__init__.py

"""Skills Provider node — emits a list of skill IDs for ``agent.run.skills``."""

from __future__ import annotations

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.register import register_node
from omweb.automation.builtins.integrations.skills_provider.definition import (
    SKILLS_PROVIDER_DEFINITION,
)
from omweb.automation.builtins.integrations.skills_provider.executor import (
    SkillsProviderExecutor,
)


def register_skills_provider_nodes(catalog: NodeCatalog) -> None:
    register_node(
        catalog,
        definition=SKILLS_PROVIDER_DEFINITION,
        executor=SkillsProviderExecutor(),
    )


__all__ = ["register_skills_provider_nodes"]
