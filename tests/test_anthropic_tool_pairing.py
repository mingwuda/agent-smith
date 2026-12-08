# -*- coding: utf-8 -*-
"""shim 的 Anthropic→OpenAI 转换：tool_use / tool_result 配对不变式。

背景（线上 2026-12-08 17:47，会话 7808baf1）：上游返回
`400 code=11148 "tool calls and tool results do not match"`，并提示"直接重试无效，请新建任务"。
查 Claude CLI 转录（`~/.claude/projects/.../1463b316-*.jsonl`）发现被拒的形状是：

    assistant(tool_use call_00 Read)
    assistant(tool_use call_01 Bash)        ← Anthropic 允许同角色相邻，官方会合并
    user(tool_result call_00, tool_result call_01, text "[Image: 2416x752 ...]")

Anthropic 侧这合法（相邻同角色消息合并）；但 `to_openai` 逐条照搬，上游（OpenAI 协议）
看到的是「assistant(tool_calls) → user(text) → tool」，于是判配对不匹配。触发条件是
**并行工具调用 + 同一条 user 消息里夹了 text**（读图后的 "[Image: ...]" 占位、
system-reminder 注入），所以是偶发的。

本测试锁定转换后必须满足的两条不变式：
  1. 不存在相邻的两条 assistant 消息（并行 tool_calls 已合并进同一条）；
  2. 每条带 tool_calls 的 assistant 后面紧跟的角色必须是 role=tool，
     且 tool_call_id 与 tool_calls 的 id 一一按序对应；不允许游离的 tool 消息。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent_core"))

import anthropic_compat as A  # noqa: E402


def _assert_pairs_valid(msgs):
    """校验 OpenAI 消息序列里 tool_calls 与 tool 结果严格配对。"""
    i = 0
    while i < len(msgs):
        m = msgs[i]
        if m.get("role") == "assistant" and i + 1 < len(msgs):
            assert msgs[i + 1].get("role") != "assistant", (
                f"第 {i} 条 assistant 后紧邻另一条 assistant：{msgs[i]}"
            )
        ids = [tc.get("id") for tc in (m.get("tool_calls") or [])]
        if ids:
            follow = msgs[i + 1:i + 1 + len(ids)]
            assert [f.get("role") for f in follow] == ["tool"] * len(ids), (
                f"tool_calls {ids} 后面没有紧跟等量的 tool 消息，实际 {[f.get('role') for f in follow]}"
            )
            assert [f.get("tool_call_id") for f in follow] == ids, (
                f"tool 结果顺序/ID 与 tool_calls 不一致：{[f.get('tool_call_id') for f in follow]} != {ids}"
            )
            i += 1 + len(ids)
            continue
        assert m.get("role") != "tool", f"游离的 tool 消息（前面无 tool_calls）：{m}"
        i += 1


def _body(messages):
    return {"model": "deepseek-v4.1-flash", "system": "sys", "messages": messages}


def test_parallel_tool_use_with_inline_text_stays_paired():
    """线上故障形状：两条 assistant 各带一个 tool_use + user 里混 text。"""
    out = A.to_openai(_body([
        {"role": "user", "content": [{"type": "text", "text": "帮我看图"}]},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "call_00", "name": "Read", "input": {}}]},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "call_01", "name": "Bash", "input": {}}]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "call_00", "content": "ok"},
            {"type": "tool_result", "tool_use_id": "call_01", "content": "ok"},
            {"type": "text", "text": "[Image: original 2416x752, displayed at 2000x623 ...]"},
        ]},
    ]))
    msgs = out["messages"]
    _assert_pairs_valid(msgs)
    # 并行调用必须合并进同一条 assistant，且两个 id 按原序保留
    assistant = [m for m in msgs if m.get("role") == "assistant"]
    assert len(assistant) == 1, assistant
    assert [tc["id"] for tc in assistant[0]["tool_calls"]] == ["call_00", "call_01"]


def test_text_before_tool_results_keeps_tool_adjacent():
    """text 写在 tool_result 前面时，tool 消息仍须紧贴 assistant。"""
    out = A.to_openai(_body([
        {"role": "user", "content": [{"type": "text", "text": "go"}]},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "Read", "input": {}}]},
        {"role": "user", "content": [
            {"type": "text", "text": "<system-reminder>x</system-reminder>"},
            {"type": "tool_result", "tool_use_id": "t1", "content": "ok"},
        ]},
    ]))
    _assert_pairs_valid(out["messages"])


def test_separate_user_messages_do_not_break_pairing():
    """tool_result 与 text 分成两条 user 消息（CLI 未合并）时也不能插在中间。"""
    out = A.to_openai(_body([
        {"role": "user", "content": [{"type": "text", "text": "go"}]},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "Read", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]},
        {"role": "user", "content": [{"type": "text", "text": "[Image: 2416x752]"}]},
    ]))
    _assert_pairs_valid(out["messages"])


def test_normal_turn_unchanged():
    """常规单工具轮次不受影响：assistant 文本与 tool_calls 保留，结果照旧紧随。"""
    out = A.to_openai(_body([
        {"role": "user", "content": [{"type": "text", "text": "go"}]},
        {"role": "assistant", "content": [
            {"type": "text", "text": "我查一下"},
            {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "/a"}},
        ]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]},
        {"role": "assistant", "content": [{"type": "text", "text": "好了"}]},
    ]))
    msgs = out["messages"]
    _assert_pairs_valid(msgs)
    roles = [m["role"] for m in msgs]
    assert roles == ["system", "user", "assistant", "tool", "assistant"], roles
    assert msgs[2]["content"] == "我查一下"
    assert msgs[2]["tool_calls"][0]["function"]["name"] == "Read"
    assert msgs[4]["content"] == "好了"
