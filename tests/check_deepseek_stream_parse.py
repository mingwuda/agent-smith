#!/usr/bin/env python3
"""deepseek_agent ACP 更新映射自检（纯函数，不依赖真实 dsh/网络）。

覆盖：agent_thought_chunk → thought_delta；agent_message_chunk 同 messageId 累计 →
narration（带 id）；tool_call/tool_call_update → tool_start/tool_result（step 配对、
failed→error）；最终回答取最后一条 assistant 消息；request_permission → permission_ask；
版本号 _ver_key 的预发布比较（0.4.0-rc.2 > 0.1.5-rc.1，0.4.0 > 0.4.0-rc.2 不炸）。
跑法：python3 tests/check_deepseek_stream_parse.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "agent_core"))

import deepseek_agent as da  # noqa: E402
from updater import _ver_key  # noqa: E402


def main():
    st = da._DshState()
    evs = []
    for upd in [
        {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "想一下"}},
        {"sessionUpdate": "tool_call", "toolCallId": "c1", "title": "bash",
         "status": "in_progress", "rawInput": {"command": "echo hi"}},
        {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "completed",
         "content": [{"type": "content", "content": {"type": "text", "text": "hi\n"}}]},
        {"sessionUpdate": "tool_call", "toolCallId": "c2", "title": "bash",
         "status": "in_progress", "rawInput": {"command": "false"}},
        {"sessionUpdate": "tool_call_update", "toolCallId": "c2", "status": "failed",
         "content": [{"type": "content", "content": {"type": "text", "text": "boom"}}]},
        {"sessionUpdate": "agent_message_chunk", "messageId": "m1",
         "content": {"type": "text", "text": "过程"}},
        {"sessionUpdate": "agent_message_chunk", "messageId": "m2",
         "content": {"type": "text", "text": "po"}},
        {"sessionUpdate": "agent_message_chunk", "messageId": "m2",
         "content": {"type": "text", "text": "ng"}},
    ]:
        evs.extend(da._update_events(upd, st))
    kinds = [e["kind"] for e in evs]
    assert kinds == ["thought_delta", "tool_start", "tool_result", "tool_start",
                     "tool_result", "narration", "narration", "narration"], kinds
    assert evs[0]["text"] == "想一下"
    assert evs[1]["step"] == evs[2]["step"] == 0
    assert evs[1]["args"] == {"command": "echo hi"}
    assert evs[2]["result"] == "hi" and evs[2]["error"] is False
    assert evs[3]["step"] == evs[4]["step"] == 1
    assert evs[4]["error"] is True and evs[4]["result"] == "boom"
    # narration 同 messageId 累计替换（前端按 id 整块替换）
    assert evs[5]["text"] == "过程" and evs[5]["id"] == "m1"
    assert evs[6]["text"] == "po" and evs[7]["text"] == "pong" and evs[7]["id"] == "m2"
    assert da._final_answer(st) == "pong"

    # 审批请求 → permission_ask（step 复用 tool_call 已分配的编号）
    perm = da._permission_event(
        {"id": 7, "method": "session/request_permission",
         "params": {"toolCall": {"toolCallId": "c2"}}}, st)
    assert perm["kind"] == "permission_ask" and perm["step"] == 1 and perm["tool"] == "bash"

    # 思考档位映射
    assert da._dsh_effort("medium") == "high" and da._dsh_effort("xhigh") == "max"
    assert da._dsh_effort("") == ""

    # 补丁内容：禁 attachment-local + 模型目录含当前模型
    patch = da._patch_content("deepseek-v4-flash")
    assert "attachment-local" in patch and "disabled: true" in patch
    assert "deepseek-v4-flash" in patch

    # 预发布版本比较不炸且顺序正确
    assert _ver_key("0.4.0-rc.2") > _ver_key("0.1.5-rc.1")
    assert _ver_key("0.4.0") > _ver_key("0.4.0-rc.2")
    assert _ver_key("0.1.12") > _ver_key("0.1.9")

    print("check_deepseek_stream_parse: OK")


if __name__ == "__main__":
    main()
