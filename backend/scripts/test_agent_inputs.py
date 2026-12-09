# backend/scripts/test_agent_inputs.py

"""Sanity check of the Phase 4 extensions to agent.run.

Validates:
  * ``AgentRunRequest`` accepts ``skills`` and ``mcp_servers``.
  * ``ExecutionContext`` accepts ``upstream_inputs``.
  * ``_extract_string_list`` handles all port shapes.

Does NOT touch the LLM, MCP, or skills subsystems.
"""
from __future__ import annotations

import sys
from pathlib import Path

_HERE = Path(__file__).resolve()
_BACKEND_DIR = _HERE.parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from omweb.automation.builtins.integrations.agent.executor import (
    _extract_string_list,
)
from omweb.automation.domain.automation.entity import ModelSelection
from omweb.automation.ports.agent_run import AgentRunRequest
from omweb.automation.ports.node_executor import ExecutionContext


def main() -> int:
    failures = 0

    def _check(label, condition, detail=""):
        nonlocal failures
        if condition:
            print(f"  [PASS] {label}")
        else:
            failures += 1
            print(f"  [FAIL] {label}{': ' + detail if detail else ''}")

    # ── 1. AgentRunRequest with skills + mcp_servers ──
    print("\n=== AgentRunRequest extended fields ===")
    try:
        req = AgentRunRequest(
            run_id="r1",
            prompt="test",
            model_selection=ModelSelection(
                provider_id="lmstudio", model_id="x"
            ),
            workspace_root="/tmp",
            skills=("skill_1", "skill_2"),
            mcp_servers=("filesystem",),
        )
        _check("constructs with skills + mcp_servers", True)
        _check(
            "skills preserved",
            req.skills == ("skill_1", "skill_2"),
        )
        _check(
            "mcp_servers preserved",
            req.mcp_servers == ("filesystem",),
        )
    except Exception as exc:
        _check("constructs", False, str(exc))

    # ── 2. Default agent_spec_id is "automation" ──
    print("\n=== Default agent identity ===")
    req_default = AgentRunRequest(
        run_id="r2",
        prompt="test",
        model_selection=ModelSelection(
            provider_id="lmstudio", model_id="x"
        ),
        workspace_root="/tmp",
    )
    _check(
        "default agent_spec_id is 'automation'",
        req_default.agent_spec_id == "automation",
        f"got {req_default.agent_spec_id!r}",
    )

    # ── 3. ExecutionContext accepts upstream_inputs ──
    print("\n=== ExecutionContext upstream_inputs ===")
    try:
        ctx = ExecutionContext(
            run_id="r1",
            node_id="n1",
            attempt=1,
            upstream_inputs={
                "tools": {"tools": ["web_search"]},
                "skills": ["skill_1"],
            },
        )
        _check("constructs with upstream_inputs", True)
        _check(
            "tools port dict preserved",
            ctx.upstream_inputs["tools"]["tools"] == ["web_search"],
        )
        _check(
            "skills port list preserved",
            ctx.upstream_inputs["skills"] == ["skill_1"],
        )
    except Exception as exc:
        _check("constructs", False, str(exc))

    # ── 4. _extract_string_list helper ──
    print("\n=== _extract_string_list ===")
    cases = [
        # (input, wrap_key, expected, label)
        (
            ["a", "b"],
            "tools",
            ("a", "b"),
            "bare list",
        ),
        (
            {"tools": ["a", "b"]},
            "tools",
            ("a", "b"),
            "wrapped dict",
        ),
        (
            {"tools": []},
            "tools",
            (),
            "empty wrapped list",
        ),
        (
            ["a", "", "b", "a", "  ", "c"],
            "tools",
            ("a", "b", "c"),
            "filter empty + dedupe",
        ),
        (
            None,
            "tools",
            (),
            "None",
        ),
        (
            {"other_key": ["a"]},
            "tools",
            (),
            "wrong wrap key",
        ),
        (
            [1, 2, "a"],
            "tools",
            ("a",),
            "non-string filtered",
        ),
        (
            {"tools": {"nested": ["a"]}},
            "tools",
            (),
            "nested dict not a list",
        ),
    ]
    for raw, wrap_key, expected, label in cases:
        actual = _extract_string_list(raw, wrap_key=wrap_key)
        _check(
            f"{label}: {expected}",
            actual == expected,
            f"got {actual}",
        )

    # ── 5. Result ──
    print()
    if failures == 0:
        print("ALL PASS")
        return 0
    print(f"{failures} FAILURE(S)")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
