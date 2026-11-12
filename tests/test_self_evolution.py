"""Phase 1 自进化：反思分类、结构化记忆与负向注入的单元测试。

只覆盖不依赖网络/真实 LLM 的核心逻辑（ponytail：非平凡逻辑留一个可跑的 check）。
端点级联调需用运行中的 app（TestClient + 真实会话），留作手动/集成验证。
"""
import asyncio

# 必须先导入 main 以触发 agent_core/main.py 顶部的 sys.path 注入，
# 否则 session_store / agent 里的顶层 import 会找不到模块。
from agent_core.main import app  # noqa: F401
from agent_core.agent import DesktopAgent
from memory.local_memory import get_memory
from langchain_core.messages import AIMessage


UID = "test_self_evo"


def _make_agent():
    # ponytail: 避免触发重型 __init__（建图/连 LLM），仅分配实例并设置所需属性
    a = DesktopAgent.__new__(DesktopAgent)
    a._user_id = UID
    return a


class _FakeLLM:
    def __init__(self, text):
        self._text = text
        self.request_timeout = None

    async def ainvoke(self, msgs):
        return AIMessage(content=self._text)


def test_classify_reflection_routing():
    a = _make_agent()
    assert a._classify_reflection("zip分析|先解压再分析", outcome="success", feedback=None) == {
        "t": "technique", "v": "zip分析|先解压再分析"}
    assert a._classify_reflection("根因是路径拼错", outcome="error", feedback=None) == {
        "t": "pitfall", "v": "根因是路径拼错"}
    assert a._classify_reflection("不要|重复解压同一文件", outcome="feedback", feedback="x") == {
        "t": "pitfall", "v": "重复解压同一文件"}
    assert a._classify_reflection("偏好|用中文回复", outcome="feedback", feedback="x") == {
        "t": "preference", "v": "用中文回复"}
    assert a._classify_reflection("用户喜欢简洁", outcome="feedback", feedback="x") == {
        "t": "preference", "v": "用户喜欢简洁"}


def test_reflect_failure_returns_pitfall():
    a = _make_agent()
    a._build_review_llm = lambda: _FakeLLM("根因是并发写同一文件")
    a._build_llm = lambda: _FakeLLM("根因是并发写同一文件")
    res = asyncio.run(a.reflect_on_task(
        "做一件事", [{"type": "tool_start", "tool": "run_shell", "args": {}}],
        "执行失败", outcome="error",
    ))
    assert res == {"t": "pitfall", "v": "根因是并发写同一文件"}


def test_reflect_no_tool_calls_returns_none_on_success():
    a = _make_agent()
    res = asyncio.run(a.reflect_on_task("你好", [], "你好", outcome="success"))
    assert res is None


def test_reflect_accepts_tool_call_steps_for_success():
    """P0-1：非流式路径 agent.run/_extract_steps_from_messages 产出 type='tool_call'，
    以前被 reflect_on_task 的 'tool_start' 过滤漏掉 → 反思直接 return None。
    现在 tool_start 与 tool_call 都应触发成功反思。"""
    a = _make_agent()
    a._build_review_llm = lambda: _FakeLLM("zip分析|先解压再逐文件分析")
    a._build_llm = lambda: _FakeLLM("zip分析|先解压再逐文件分析")
    res = asyncio.run(a.reflect_on_task(
        "分析 zip",
        [{"type": "tool_call", "tool": "run_shell", "args": {"command": "unzip x"}}],
        "解析完成", outcome="success",
    ))
    assert res == {"t": "technique", "v": "zip分析|先解压再逐文件分析"}


def test_learned_patterns_includes_avoid_and_legacy():
    a = _make_agent()
    mem = get_memory(UID)
    keys = []
    try:
        mem.set("_avoid_abc123", {"t": "pitfall", "v": "重复解压同一文件"})
        mem.set("_learned_def456", {"t": "technique", "v": "zip分析|先解压再分析"})
        mem.set("_learned_old999", "关键词|旧格式一句话")  # 向后兼容旧纯字符串
        keys = ["_avoid_abc123", "_learned_def456", "_learned_old999"]

        out = a._load_learned_patterns()
        assert "不要 重复解压同一文件" in out
        assert "zip分析|先解压再分析" in out
        assert "旧格式一句话" in out
        assert "历史踩坑与用户纠正（务必避免）" in out
        assert "从过往任务中学到的经验" in out
    finally:
        for k in keys:
            try:
                mem.delete(k)
            except Exception:
                pass


# ─────────────────────────────────────────────────────────────
# P0：让反思看到工具返回值 → 并让经验「带出处」
# ─────────────────────────────────────────────────────────────

def test_evidence_trace_pairs_tool_call_with_its_result():
    """反思必须看到工具返回值：退出码 / 空结果 / 报错原文才是经验的依据。"""
    a = _make_agent()
    steps = [
        {"type": "tool_start", "tool": "run_shell", "args": {"command": "unzip x.zip"}},
        {"type": "tool_result", "tool": "run_shell", "status": "ok", "result": "Archive:  x.zip\n  inflating: a.py"},
        {"type": "tool_start", "tool": "read_file", "args": {"path": "nope.py"}},
        {"type": "tool_result", "tool": "read_file", "status": "error", "error_msg": "文件不存在"},
    ]
    trace = a._build_evidence_trace(
        [s for s in steps if s["type"] == "tool_start"], steps
    )
    assert "unzip x.zip" in trace
    assert "[ok]" in trace
    assert "inflating: a.py" in trace          # 返回值正文可见
    assert "[error]" in trace
    assert "文件不存在" in trace               # 错误原文可见
    assert trace.count("→") == 2


def test_evidence_trace_does_not_invent_result_when_missing():
    """没有配对结果时如实标「未返回」，绝不能编造成功。"""
    a = _make_agent()
    trace = a._build_evidence_trace(
        [{"type": "tool_start", "tool": "run_shell", "args": {"command": "sleep 999"}}], []
    )
    assert "[未返回]" in trace
    assert "[ok]" not in trace


def test_evidence_trace_handles_legacy_result_without_status():
    """旧事件无 status 字段时用 classify 现算，不能一律当成功。"""
    a = _make_agent()
    steps = [
        {"type": "tool_start", "tool": "run_shell", "args": {"command": "false"}},
        {"type": "tool_result", "tool": "run_shell", "result": "❌ 命令失败"},
    ]
    trace = a._build_evidence_trace([steps[0]], steps)
    assert "[error]" in trace


def test_reflect_technique_carries_evidence():
    """反思产出 `关键词|结论|依据` → v 与 evidence 分开存，且 v 不含依据。"""
    a = _make_agent()
    a._build_review_llm = lambda: _FakeLLM("zip分析|先解压再逐文件分析|unzip 退出码 0，ls 列出 12 个文件")
    a._build_llm = a._build_review_llm
    res = asyncio.run(a.reflect_on_task(
        "分析 zip",
        [
            {"type": "tool_start", "tool": "run_shell", "args": {"command": "unzip x.zip"}},
            {"type": "tool_result", "tool": "run_shell", "status": "ok", "result": "inflating: a.py"},
        ],
        "解析完成", outcome="success",
    ))
    assert res["t"] == "technique"
    assert res["v"] == "zip分析|先解压再逐文件分析"
    assert res["evidence"] == "unzip 退出码 0，ls 列出 12 个文件"


def test_reflect_technique_two_part_has_no_evidence_key():
    """旧两段格式保持原形状（不凭空塞 evidence 键），避免下游断言/存量读取回归。"""
    a = _make_agent()
    a._build_review_llm = lambda: _FakeLLM("zip分析|先解压再分析")
    a._build_llm = a._build_review_llm
    res = asyncio.run(a.reflect_on_task(
        "分析 zip", [{"type": "tool_start", "tool": "run_shell", "args": {}}],
        "完成", outcome="success",
    ))
    assert res == {"t": "technique", "v": "zip分析|先解压再分析"}


def test_evidence_injected_into_system_prompt():
    """带出处的经验在注入提示词时要显示依据，且与结论同屏。"""
    a = _make_agent()
    mem = get_memory(UID)
    key = "_learned_ev123456"
    try:
        mem.set(key, {"t": "technique", "v": "zip分析|先解压再分析", "evidence": "unzip 退出码 0"})
        out = a._load_learned_patterns()
        assert "zip分析|先解压再分析" in out
        assert "依据: unzip 退出码 0" in out
    finally:
        try:
            mem.delete(key)
        except Exception:
            pass


def test_evidence_absent_keeps_prompt_clean():
    """没有出处时不注入「依据: 」空壳，保持提示词干净。"""
    a = _make_agent()
    mem = get_memory(UID)
    key = "_learned_noev12345"
    try:
        mem.set(key, {"t": "technique", "v": "zip分析|先解压再分析"})
        out = a._load_learned_patterns()
        assert "zip分析|先解压再分析" in out
        assert "依据:" not in out
    finally:
        try:
            mem.delete(key)
        except Exception:
            pass


def test_evidence_trace_pairs_same_tool_in_order():
    """同名工具连续调用时必须按顺序配对，不能把第 2 次的结果配给第 1 次。

    这是真实高频场景（连续两条 run_shell），配错会让反思把「成功」当成「失败」，
    或者反过来把失败当成功 —— 出处的可信度直接崩掉。
    """
    a = _make_agent()
    steps = [
        {"type": "tool_start", "tool": "run_shell", "args": {"command": "git status"}, "step": 1},
        {"type": "tool_result", "tool": "run_shell", "step": 1, "status": "ok",
         "result": "## master...origin/master", "error": False},
        {"type": "tool_start", "tool": "run_shell", "args": {"command": "pytest"}, "step": 2},
        {"type": "tool_result", "tool": "run_shell", "step": 2, "status": "error",
         "result": "❌ 3 failed", "error": True, "error_kind": "exit_code_1"},
    ]
    trace = a._build_evidence_trace(
        [s for s in steps if s["type"] == "tool_start"], steps
    )
    line1, line2 = trace.splitlines()
    assert "[ok]" in line1 and "git status" in line1
    assert "origin/master" in line1
    assert "[error]" in line2 and "pytest" in line2
    assert "exit_code_1" in line2
    # 关键：失败信息绝不能串到第 1 条
    assert "exit_code_1" not in line1
