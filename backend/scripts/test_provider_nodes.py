# backend/scripts/test_provider_nodes.py

"""Sanity check of the three provider nodes."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

_HERE = Path(__file__).resolve()
_BACKEND_DIR = _HERE.parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from omweb.automation.builtins.integrations.mcp_provider.definition import (
    MCP_PROVIDER_DEFINITION,
)
from omweb.automation.builtins.integrations.mcp_provider.executor import (
    McpProviderExecutor,
)
from omweb.automation.builtins.integrations.skills_provider.definition import (
    SKILLS_PROVIDER_DEFINITION,
)
from omweb.automation.builtins.integrations.skills_provider.executor import (
    SkillsProviderExecutor,
)
from omweb.automation.builtins.integrations.tools_provider.definition import (
    TOOLS_PROVIDER_DEFINITION,
)
from omweb.automation.builtins.integrations.tools_provider.executor import (
    ToolsProviderExecutor,
)
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.ports.node_executor import ExecutionContext


class _FakeNode:
    def __init__(self, node_id: str, parameters: dict):
        self.id = node_id
        self.parameters = parameters


async def _run(executor, definition, params, data_context=None):
    ctx = ExecutionContext(
        run_id="r1",
        node_id="n1",
        attempt=1,
        data_context=data_context or {},
    )
    node = _FakeNode("n1", params)
    return await executor.execute(
        node=node, definition=definition, context=ctx
    )


async def _main() -> int:
    failures = 0

    def _check(label, condition, detail=""):
        nonlocal failures
        if condition:
            print(f"  [PASS] {label}")
        else:
            failures += 1
            print(f"  [FAIL] {label}{': ' + detail if detail else ''}")

    # ── tools.provider ──
    print("\n=== tools.provider ===")
    r = await _run(
        ToolsProviderExecutor(),
        TOOLS_PROVIDER_DEFINITION,
        {"tool_ids": ["web_search", "file_saver", "web_search"]},
    )
    _check(
        "dedupe + normalize",
        r.output == {"tools": ["web_search", "file_saver"]},
        f"got {r.output}",
    )
    _check("port name", r.selected_outputs == ("tools",))

    r = await _run(
        ToolsProviderExecutor(),
        TOOLS_PROVIDER_DEFINITION,
        {"tool_ids": ["{{trigger.tool}}"]},
        data_context={"trigger": {"tool": "web_search"}},
    )
    _check(
        "template substitution",
        r.output == {"tools": ["web_search"]},
        f"got {r.output}",
    )

    # ── skills.provider ──
    print("\n=== skills.provider ===")
    r = await _run(
        SkillsProviderExecutor(),
        SKILLS_PROVIDER_DEFINITION,
        {"skill_ids": ["my_skill", "other_skill"]},
    )
    _check(
        "emits list",
        r.output == {"skills": ["my_skill", "other_skill"]},
        f"got {r.output}",
    )
    _check("port name", r.selected_outputs == ("skills",))

    # ── mcp.provider ──
    print("\n=== mcp.provider ===")
    r = await _run(
        McpProviderExecutor(),
        MCP_PROVIDER_DEFINITION,
        {"server_ids": ["filesystem", "github"]},
    )
    _check(
        "emits list",
        r.output == {"mcp_servers": ["filesystem", "github"]},
        f"got {r.output}",
    )
    _check("port name", r.selected_outputs == ("mcp",))

    # ── Result ──
    print()
    if failures == 0:
        print("ALL PASS")
        return 0
    print(f"{failures} FAILURE(S)")
    return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(_main()))
