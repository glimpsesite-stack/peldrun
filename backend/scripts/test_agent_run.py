# backend/scripts/test_agent_run.py

"""Sanity check for the Phase 3 agent adapter primitives.

Does NOT invoke the actual LLM — only validates the DTOs, the
``_scan_workspace`` / ``_build_deliverables`` helpers, and the
``_coerce_model_selection`` templating in ``agent/executor.py``.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

_HERE = Path(__file__).resolve()
_BACKEND_DIR = _HERE.parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from omweb.automation.adapters.agents.peldrun_agent_adapter import (
    _build_deliverables,
    _scan_workspace,
)
from omweb.automation.builtins.integrations.agent.executor import (
    _coerce_model_selection as _coerce_agent_model,
)
from omweb.automation.domain.automation.entity import ModelSelection
from omweb.automation.ports.agent_run import (
    AgentDeliverable,
    AgentRunRequest,
    AgentRunResult,
)


def main() -> int:
    failures = 0

    def _fail(label: str, detail: str = "") -> None:
        nonlocal failures
        failures += 1
        print(f"  [FAIL] {label}{': ' + detail if detail else ''}")

    def _pass(label: str) -> None:
        print(f"  [PASS] {label}")

    # ------------------------------------------------------------------
    # 1. AgentRunRequest DTO validation
    # ------------------------------------------------------------------
    print("\n=== AgentRunRequest DTO ===")
    try:
        req = AgentRunRequest(
            run_id="r1",
            prompt="hello",
            model_selection=ModelSelection(
                provider_id="lmstudio", model_id="test"
            ),
            workspace_root="/tmp/x",
        )
        assert req.max_steps == 30
        assert req.temperature == 0.2
        assert req.allowed_tools == ()
        _pass("minimal request constructs with defaults")
    except Exception as exc:
        _fail("minimal request", str(exc))

    try:
        AgentRunRequest(
            run_id="r1",
            prompt="",
            model_selection=ModelSelection(
                provider_id="lmstudio", model_id="t"
            ),
            workspace_root="/tmp/x",
        )
        _fail("empty prompt should be rejected")
    except Exception:
        _pass("empty prompt is rejected")

    # ------------------------------------------------------------------
    # 2. AgentRunResult defaults
    # ------------------------------------------------------------------
    print("\n=== AgentRunResult ===")
    try:
        res = AgentRunResult(
            output="done", status="succeeded"
        )
        assert res.deliverables == ()
        assert res.error is None
        assert res.metadata == {}
        _pass("minimal result constructs with defaults")
    except Exception as exc:
        _fail("minimal result", str(exc))

    # ------------------------------------------------------------------
    # 3. Workspace scanning + deliverable diffing
    # ------------------------------------------------------------------
    print("\n=== Workspace scanning ===")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        # Empty initially.
        before = _scan_workspace(root)
        if before == {}:
            _pass("empty workspace returns {}")
        else:
            _fail("empty workspace", f"expected {{}}, got {before}")

        # Add a file.
        (root / "a.txt").write_text("hi", encoding="utf-8")
        (root / "sub").mkdir()
        (root / "sub" / "b.md").write_text(
            "# hi", encoding="utf-8"
        )
        # Hidden file — must be skipped.
        (root / ".cache").write_text("x", encoding="utf-8")

        after = _scan_workspace(root)
        if "a.txt" in after and "sub/b.md" in after:
            _pass("visible files scanned")
        else:
            _fail(
                "visible files scanned",
                f"got {list(after.keys())}",
            )
        if ".cache" not in after:
            _pass("hidden files skipped")
        else:
            _fail("hidden files skipped")

        # Deliverables = files in `after` not in `before`.
        deliverables = _build_deliverables(
            before, after, root
        )
        names = [d.path for d in deliverables]
        if "a.txt" in names and "sub/b.md" in names:
            _pass("new files appear as deliverables")
        else:
            _fail(
                "new files as deliverables", f"got {names}"
            )

        # Second scan should return zero deliverables.
        deliverables2 = _build_deliverables(
            after, after, root
        )
        if deliverables2 == ():
            _pass("unchanged workspace returns no deliverables")
        else:
            _fail(
                "unchanged workspace deliverables",
                f"got {deliverables2}",
            )

    # ------------------------------------------------------------------
    # 4. Model coercion in agent/executor.py
    # ------------------------------------------------------------------
    print("\n=== _coerce_model_selection (agent) ===")
    literal = _coerce_agent_model(
        {"provider_id": "openai", "model_id": "gpt-4"}
    )
    if (
        literal is not None
        and literal.provider_id == "openai"
        and literal.model_id == "gpt-4"
    ):
        _pass("literal model")
    else:
        _fail("literal model", f"got {literal}")

    ctx = {"trigger": {"p": "lmstudio", "m": "test"}}
    templated = _coerce_agent_model(
        {
            "provider_id": "{{trigger.p}}",
            "model_id": "{{trigger.m}}",
        },
        data_context=ctx,
    )
    if (
        templated is not None
        and templated.provider_id == "lmstudio"
        and templated.model_id == "test"
    ):
        _pass("templated model")
    else:
        _fail("templated model", f"got {templated}")

    missing = _coerce_agent_model(
        {
            "provider_id": "{{trigger.missing}}",
            "model_id": "x",
        },
        data_context={"trigger": {}},
    )
    if missing is None:
        _pass("empty template degrades to None")
    else:
        _fail("empty template", f"got {missing}")

    # ------------------------------------------------------------------
    # 5. Deliverable DTO
    # ------------------------------------------------------------------
    print("\n=== AgentDeliverable ===")
    try:
        d = AgentDeliverable(
            path="x.txt", size_bytes=10, mime_type="text/plain"
        )
        assert d.path == "x.txt"
        _pass("deliverable constructs")
    except Exception as exc:
        _fail("deliverable", str(exc))

    # ------------------------------------------------------------------
    # Result
    # ------------------------------------------------------------------
    print()
    if failures == 0:
        print("ALL PASS")
        return 0
    print(f"{failures} FAILURE(S)")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
