"""P1-4/P1-5 回归：技能目录截断 + 基础提示去重。

背景：技能目录常驻 system prompt，个别描述长达 500+ 字吃掉 token；
并行搜索段与工作规范第 6 条重复。截断只作用于目录，命中技能时仍注入完整指令。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent_core"))

from skills.loader import SkillDefinition  # noqa: E402
from skills.registry import SkillRegistry  # noqa: E402
from config import _default_system_prompt  # noqa: E402


def _skill(name, desc="", triggers=None):
    s = SkillDefinition(name, Path("/tmp"))
    s.description = desc
    s.triggers = triggers or []
    s.instructions = "完整工作流指令（不应被截断）"
    return s


def test_summary_truncates_long_description():
    long = "很长的描述" * 40
    summary = _skill("x", desc=long).to_prompt_summary()
    assert len(summary) < len(long)
    assert "…" in summary
    assert summary.count("\n") == 1  # name + 一条截断描述


def test_summary_truncates_long_trigger_list():
    triggers = ["用户提到" + "关键词" * 30, "短触发"]
    summary = _skill("x", triggers=triggers).to_prompt_summary()
    assert "…" in summary
    assert len(summary) < 200


def test_full_instructions_not_truncated():
    """目录截断不能影响命中时注入的完整工作流。"""
    s = _skill("x", desc="描述" * 100)
    assert "完整工作流指令（不应被截断）" in s.to_tool_description()
    assert "描述" * 100 in s.to_tool_description()  # 完整描述仍在


def test_registry_block_is_bounded():
    r = SkillRegistry()
    for i in range(20):
        r.register(_skill(f"skill{i}", desc="长描述" * 60))
    block = r.generate_prompt_block()
    # 20 个技能目录应远小于 20 × 500 字的原始量
    assert len(block) < 20 * 120


def test_system_prompt_has_no_duplicate_parallel_search_section():
    p = _default_system_prompt()
    assert "## 并行搜索" not in p
    # 核心指引仍在工作规范第 6 条保留
    assert "delegate_tasks_parallel 派发多个 searcher 子代理" in p
