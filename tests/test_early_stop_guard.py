"""行动预告式早停守卫（post_model_hook）测试。

背景：agnes-3.0-flash 稳定出现「我先查一下…」这类完整句子就 finish=stop，
无 tool_calls，图正常收尾但任务没做；prompt 软约束无效。守卫在模型输出
行动预告且本轮没碰过工具时，用 Command(goto="agent") 把它拉回来续跑，最多 3 次。
"""
from agent_core.main import app  # noqa: F401  触发 agent_core 的 sys.path 注入

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.prebuilt import create_react_agent
from langgraph.types import Command

from agent_helpers import (
    _EARLY_STOP_MARK,
    _looks_like_action_preview,
    _make_early_stop_post_hook,
)
from tools.todo_tools import manage_todo

THREAD_KEY = "early_stop_test_user:sess1"


class _FakeToolModel(FakeMessagesListChatModel):
    """FakeMessagesListChatModel 不实现 bind_tools；create_react_agent 需要它。"""

    def bind_tools(self, tools, **kwargs):  # noqa: D102
        return self


def _cfg(key=THREAD_KEY):
    return {"configurable": {"thread_id": key}}


def _state(*messages):
    return {"messages": list(messages)}


# ── 检测器：真实日志样本 ────────────────────────────────────────

def test_detects_real_preview_samples():
    for text in (
        "我继续查实际运行时配置和 WorkBuddy 相关日志，重点确认“当前模型请求是否还走了 WorkBuddy shim”。",
        "我直接做端到端复现：先确认 shim 当前活着、再实际打一次 chat 接口、看返回什么。",
        "我需要先确认这次失败的实际堆栈，这决定根因到底是代理没注入成功，还是别的。",
        "我按之前 12-03 的套路来：先找宿主 WorkBuddy 进程 → 拿它的 WB_USER_DATA。",
        "我查一下 24.6 天这个数字的出处，以及 token 实际 `exp` 时间。",
        "先做最小闭环：确认 agent 进程当前 `NO_PROXY` 是否真在、shim 是否活着。",
        "我先核对仓库当前实际状态，确认“改动点没看到”是因为没提交、在别分支。",
        "我先做三件事：确认当前 agent 是否还报错、shim 实际能否直连出 200。",
    ):
        assert _looks_like_action_preview(text), text


def test_does_not_flag_normal_final_answers():
    for text in (
        "## 结论\ngit pull 产生冲突，原因是本地分支落后。",
        "**实锤了。** 看 2409 行附近堆栈里这一行：",
        "## 已修好\n按这个顺序操作即可。",
        "现在证据齐了，可以下结论了。",
        "已解决。冲突已处理完毕。",
        "shim 代码本身已经通了（签",  # 未闭合标点属于截断，走另一条兜底
        "我先查一下这件事，结论是你看反了。",  # 有结论措辞 → 放行
        "我先" + "查" * 300 + "。",  # 过长 → 放行
    ):
        assert not _looks_like_action_preview(text), text


# ── 守卫各分支 ─────────────────────────────────────────────────

def test_guard_passes_on_tool_call_turn():
    hook = _make_early_stop_post_hook()
    ai = AIMessage(
        content="",
        tool_calls=[{"name": "manage_todo", "args": {"action": "list_todo"}, "id": "c1"}],
    )
    assert hook(_state(HumanMessage(content="做吧"), ai), None, _cfg()) is None


def test_guard_passes_on_real_final_answer():
    hook = _make_early_stop_post_hook()
    assert hook(
        _state(HumanMessage(content="做吧"), AIMessage(content="## 结论\n已完成。")),
        None, _cfg(),
    ) is None


def test_guard_injects_reminder_and_gotos_agent():
    hook = _make_early_stop_post_hook()
    cmd = hook(
        _state(HumanMessage(content="排查下"), AIMessage(content="我先查一下日志。")),
        None, _cfg(),
    )
    assert isinstance(cmd, Command)
    assert cmd.goto == "agent"
    injected = cmd.update["messages"][-1]
    assert _EARLY_STOP_MARK in injected.content
    assert "1/3" in injected.content


def test_guard_passes_when_waiting_for_confirm_or_permission():
    hook = _make_early_stop_post_hook()
    for marker in (
        "__CONFIRM_NEEDED__::高危命令::__CMD__::rm -rf /tmp/x",
        "__PERMISSION_NEEDED__:/etc/hosts",
    ):
        msgs = [
            HumanMessage(content="做吧"),
            ToolMessage(content=marker, tool_call_id="call_1"),
            AIMessage(content="我先等你确认。"),
        ]
        assert hook(_state(*msgs), None, _cfg()) is None, marker


def test_guard_passes_after_three_nudges_in_this_turn():
    """最多 3 次；计数只看本轮（以未标记的 HumanMessage 为边界）。"""
    hook = _make_early_stop_post_hook()
    msgs = [HumanMessage(content="做吧")]
    for _ in range(3):
        msgs.append(AIMessage(content="我先查一下。"))
        msgs.append(HumanMessage(content=f"{_EARLY_STOP_MARK}\n继续执行"))
    msgs.append(AIMessage(content="我先再查一下。"))
    assert hook(_state(*msgs), None, _cfg()) is None


def test_guard_passes_when_tools_already_ran_this_turn():
    hook = _make_early_stop_post_hook()
    msgs = [
        HumanMessage(content="做吧"),
        AIMessage(content="", tool_calls=[{"name": "t", "args": {}, "id": "c1"}]),
        ToolMessage(content="done", tool_call_id="c1"),
        AIMessage(content="我先总结一下结果。"),
    ]
    assert hook(_state(*msgs), None, _cfg()) is None


def test_guard_counter_resets_for_new_user_turn():
    """上一轮用满 3 次，不影响新的一轮用户消息。"""
    hook = _make_early_stop_post_hook()
    msgs = [HumanMessage(content="旧任务")]
    for _ in range(3):
        msgs.append(AIMessage(content="我先查一下。"))
        msgs.append(HumanMessage(content=f"{_EARLY_STOP_MARK}\n继续执行"))
    msgs += [
        AIMessage(content="旧任务结论"),
        HumanMessage(content="新任务"),
        AIMessage(content="我先查一下新任务。"),
    ]
    cmd = hook(_state(*msgs), None, _cfg())
    assert isinstance(cmd, Command) and cmd.goto == "agent"


# ── 集成：真的让模型多跑一轮 ────────────────────────────────────

def test_integration_preview_then_real_answer():
    model = _FakeToolModel(responses=[
        AIMessage(content="我先查一下日志。"),
        AIMessage(content="## 结论\n根因是代理配置。"),
    ])
    agent = create_react_agent(
        model, [manage_todo], post_model_hook=_make_early_stop_post_hook()
    )
    out = agent.invoke({"messages": [HumanMessage(content="排查下")]}, _cfg())

    contents = [str(m.content) for m in out["messages"] if isinstance(m, AIMessage)]
    assert contents == ["我先查一下日志。", "## 结论\n根因是代理配置。"], contents
    assert any(_EARLY_STOP_MARK in str(m.content) for m in out["messages"])


def test_integration_stops_after_three_nudges():
    # 必须是不同的消息对象：add_messages 按 id 去重，复用同一个对象会被合并成一条
    model = _FakeToolModel(responses=[AIMessage(content="我先查一下。") for _ in range(4)])
    agent = create_react_agent(
        model, [manage_todo], post_model_hook=_make_early_stop_post_hook()
    )
    out = agent.invoke({"messages": [HumanMessage(content="做吧")]}, _cfg())

    ai_count = sum(isinstance(m, AIMessage) for m in out["messages"])
    nudge_count = sum(
        isinstance(m, HumanMessage) and _EARLY_STOP_MARK in str(m.content)
        for m in out["messages"]
    )
    assert ai_count == 4, f"1 次初始 + 3 次续跑，实际 {ai_count}"
    assert nudge_count == 3, f"最多 3 次续跑，实际 {nudge_count}"
