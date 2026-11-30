# test_memory_settings_deep_merge.py
"""Regression tests for MemorySettingsManager.update() deep-merge and
nested project-override deltas. Run with: pytest test_memory_settings_deep_merge.py"""
import asyncio, json, tempfile
from pathlib import Path
from peldrun.memory.domain import MemorySettings
from peldrun.memory.domain.settings import deep_merge
from omweb.memory.manager.memory_settings_manager import MemorySettingsManager

def ok(cond, msg):
    assert cond, msg
    return cond
async def main():
    res = []
    d = Path(tempfile.mkdtemp()); m = MemorySettingsManager(path=d/"s.json")

    # extra_body is atomic: switching provider spelling must REPLACE, not merge
    await m.update(ai={"extraction": {"extraction_extra_body": {"chat_template_kwargs": {"enable_thinking": False}}}})
    s = await m.update(ai={"extraction": {"extraction_extra_body": {"thinking": {"type": "disabled"}}}})
    res.append(ok(s.ai.extraction.extraction_extra_body == {"thinking": {"type": "disabled"}}, "extra_body replaced atomically"))
    s = await m.update(ai={"extraction": {"extraction_extra_body": {}}})
    res.append(ok(s.ai.extraction.extraction_extra_body == {}, "extra_body can be emptied"))

    # full ai object (what AgenticSettingsForm sends) still works
    full_ai = (await m.update()).ai.model_dump(mode="json"); full_ai["graph_indexing_enabled"] = True
    s = await m.update(ai=full_ai)
    res.append(ok(s.ai.graph_indexing_enabled is True, "full ai object still accepted"))

    # validation still enforced on merged result
    try:
        await m.update(token_budget={"max_tokens": 100}); res.append(ok(False, "reserved>max rejected"))
    except Exception as e:
        res.append(ok("reserved_for_user_scope" in str(e), "reserved>max still rejected on partial PATCH"))
    s = await m.update(token_budget={"max_tokens": 2000})
    res.append(ok(s.token_budget.reserved_for_user_scope == 300, "partial token_budget keeps sibling"))

    # project override: delta survives reload, later GLOBAL change propagates
    base = await m.update()
    ov = MemorySettings.model_validate({"default_limit": 3, "retrieval": {"mode": "hybrid"}})
    await m.update(project_overrides=base.with_project_override("p1", ov).project_overrides)
    await m.update(min_relevance_score=0.5, retrieval={"rerank_enabled": True})
    cur = await m.update()
    eff = cur.effective_for_project("p1")
    raw = json.loads((d/"s.json").read_text())["project_overrides"]["p1"]
    res.append(ok(raw == {"default_limit": 3, "retrieval": {"mode": "hybrid"}}, f"on-disk override is a minimal delta: {raw}"))
    res.append(ok(eff.default_limit == 3 and eff.retrieval.mode == "hybrid", "override values win"))
    res.append(ok(eff.min_relevance_score == 0.5, "global top-level change propagates to project"))
    res.append(ok(eff.retrieval.rerank_enabled is True, "global NESTED change propagates to project"))

    # removing override + empty override
    s = await m.update(project_overrides=cur.without_project_override("p1").project_overrides)
    res.append(ok("p1" not in s.project_overrides, "override removal works"))
    base = await m.update()
    await m.update(project_overrides=base.with_project_override("empty", MemorySettings.model_validate({})).project_overrides)
    res.append(ok(json.loads((d/"s.json").read_text())["project_overrides"]["empty"] == {}, "empty override kept as {}"))

    # deep_merge purity
    a = {"x": {"y": 1}}; b = {"x": {"z": 2}}; deep_merge(a, b)
    res.append(ok(a == {"x": {"y": 1}} and b == {"x": {"z": 2}}, "deep_merge does not mutate inputs"))


def test_partial_patch_and_nested_override_delta():
    asyncio.run(main())
