#!/usr/bin/env python3
"""claude_agent stream-json 解析器自检：不依赖真实 CLI，喂样例行验证事件流。

覆盖：init / text / thinking / tool_use→tool_result 配对（step 同号）/ result /
非 JSON 行容错 / is_error 传递。跑法：python3 tests/check_claude_stream_parse.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "agent_core"))

import claude_agent as ca  # noqa: E402


def _feed(lines):
    counter = [0]
    names = {}
    out = []
    for ln in lines:
        out.extend(ca._parse_stream_line(ln, counter, names))
    return out


def main():
    sample = [
        '{"type":"system","subtype":"init","session_id":"sid-123"}',
        'not-json garbage line',  # 容错：非 JSON 行直接忽略
        '{"type":"assistant","message":{"content":[{"type":"thinking","thinking":"先看看目录"}]}}',
        '{"type":"assistant","message":{"content":[{"type":"text","text":"我来查一下"}]}}',
        '{"type":"assistant","message":{"content":[{"type":"tool_use","id":"tu_1","name":"Bash","input":{"command":"ls"}}]}}',
        '{"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"tu_1","content":"a.txt\\nb.txt"}]}}',
        '{"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"tu_2","content":[{"type":"text","text":"块数组结果"}],"is_error":true}]}}',
        '{"type":"assistant","message":{"content":[{"type":"tool_use","id":"tu_3","name":"Read","input":{"path":"x"}}]}}',
        '{"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"tu_3","content":"ok"}]}}',
        '{"type":"result","result":"最终答案","is_error":false,"session_id":"sid-999"}',
    ]
    evs = _feed(sample)
    kinds = [e["kind"] for e in evs]

    # 1. 事件序列完整
    assert kinds == ["init", "thought", "text", "tool_start", "tool_result",
                     "tool_result", "tool_start", "tool_result", "result"], kinds
    # 2. init 捕获 session_id
    assert evs[0]["session_id"] == "sid-123"
    # 3. thinking → thought
    assert evs[1]["text"] == "先看看目录"
    # 4. tool_start 带工具名与参数
    assert evs[3]["tool"] == "Bash" and evs[3]["args"] == {"command": "ls"}
    # 5. tool_result 与 tool_start 同 step（前端卡片配对的关键）
    assert evs[4]["step"] == evs[3]["step"] == 0
    assert evs[4]["result"] == "a.txt\nb.txt" and evs[4]["error"] is False
    # 6. 块数组结果拼接 + is_error 传递；未知 id 的 result 也能独立成事件
    assert evs[5]["result"] == "块数组结果" and evs[5]["error"] is True
    # 7. 孤儿 result（未知 id）走兜底计数器占 step 1（不丢事件不撞号），
    #    第二个工具 tool_start 顺延为 step 2，且与其 tool_result 配对
    assert evs[5]["step"] == 1
    assert evs[6]["step"] == 2 and evs[6]["tool"] == "Read"
    assert evs[7]["step"] == 2
    # 8. result 终态
    assert evs[8]["text"] == "最终答案" and evs[8]["session_id"] == "sid-999"

    # 9. is_error 的 result 会带错误标记（路由层据此抛错）
    evs2 = _feed(['{"type":"result","result":"boom","is_error":true,"session_id":"s"}'])
    assert evs2[0]["is_error"] is True and evs2[0]["text"] == "boom"

    # 10. 命令构造：stream-json + verbose + skip-permissions；resume 追加
    cmd = ca._build_cmd("hi", "", "m1")
    assert "--output-format" in cmd and "stream-json" in cmd
    assert "--verbose" in cmd and "--dangerously-skip-permissions" in cmd
    assert ca._build_cmd("hi", "sid-9", "m1")[-2:] == ["--resume", "sid-9"]

    print("ALL PASS (10/10)")


if __name__ == "__main__":
    main()
