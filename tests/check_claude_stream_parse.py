#!/usr/bin/env python3
"""claude_agent stream-json 解析器自检：不依赖真实 CLI，喂样例行验证事件流。

覆盖：init / narration / thinking / tool_use→tool_result 配对（step 同号）/ result /
非 JSON 行容错 / is_error 传递。跑法：python3 tests/check_claude_stream_parse.py
"""
import json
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
    assert kinds == ["init", "thought", "narration", "tool_start", "tool_result",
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

    # 10. 命令构造：stream-json + verbose + manual 权限（can_use_tool）；resume 追加
    cmd = ca._build_cmd("", "m1")
    assert "--output-format" in cmd and "stream-json" in cmd
    assert "--verbose" in cmd
    # P0 安全边界：不再全局跳过权限检查（2026-12-14）
    assert "--dangerously-skip-permissions" not in cmd
    # 2026-12-27：dontAsk → manual（权限询问走 can_use_tool，消息走 stdin 的 stream-json）
    assert cmd[cmd.index("--permission-mode") + 1] == "manual"
    assert cmd[cmd.index("--input-format") + 1] == "stream-json"
    assert cmd[cmd.index("--permission-prompt-tool") + 1] == "stdio"
    assert "-p" not in cmd, "消息改走 stdin，不能再传 -p（-p 模式读不到 control_response）"
    assert ca._build_cmd("sid-9", "m1")[-2:] == ["--resume", "sid-9"]

    # 11. MCP 挂载：无配置时不出现在命令里；有配置时 --resume 仍在最后
    assert "--mcp-config" not in cmd, "无 MCP 配置时不应挂载"
    # 11b. 技能桥接：仓库根有 .claude-plugin 时挂 --plugin-dir（在 --resume 之前）
    if ca._PLUGIN_DIR:
        # --plugin-dir 指向仓库根会把宿主工作目录整个挂成插件树，仓库内
        # 的 Edit/Write/Bash 重定向会被拦（2026-12-15 实测）。必须是镜像目录。
        assert os.path.realpath(ca._PLUGIN_DIR) != os.path.realpath(ca._REPO_ROOT), \
            "--plugin-dir 不得指向仓库根（仓库内写操作会被拦）"
        assert "--plugin-dir" in cmd and "--resume" not in cmd
        assert ca._build_cmd("sid-9", "m1")[-2:] == ["--resume", "sid-9"], \
            "--plugin-dir 不得挤掉 --resume 的末位"
    import tools.mcp_tools as mcp
    orig = mcp.build_effective_config
    mcp.build_effective_config = lambda ws: [{
        "name": "demo", "command": "uvx", "args": ["demo-mcp"],
        "env": {"K": "V"}, "source": "global"}]
    try:
        cmd2 = ca._build_cmd("sid-9", "m1", "/tmp")
        cfg_i = cmd2.index("--mcp-config")
        mcp_cfg = json.loads(cmd2[cfg_i + 1])
        assert mcp_cfg["mcpServers"]["demo"]["command"] == "uvx"
        assert mcp_cfg["mcpServers"]["demo"]["args"] == ["demo-mcp"]
        assert mcp_cfg["mcpServers"]["demo"]["env"] == {"K": "V"}
        assert cmd2[-2:] == ["--resume", "sid-9"], "--resume 必须保持在最后"
        assert "--strict-mcp-config" in cmd2
        # 坏配置降级：缺 command 的 server 被跳过，不炸
        mcp.build_effective_config = lambda ws: [{"name": "bad"}]
        assert "--mcp-config" not in ca._build_cmd("", "m1", "/tmp")
    finally:
        mcp.build_effective_config = orig

    # 12. 累积快照去重：同一 message 多次出现、thinking 块按 content_index
    #     原样重发，thought 只应发一次；其它块（tool_use）不受影响、逐条照发
    counter3, names3, sent3 = [0], {}, set()
    dup = [
        '{"type":"assistant","message":{"content":[{"type":"thinking","content_index":0,"thinking":"想一下"}]}}',
        '{"type":"assistant","message":{"content":[{"type":"thinking","content_index":0,"thinking":"想一下"},'
        '{"type":"text","content_index":1,"text":"先看看"}]}}',
    ]
    dup_evs = []
    for ln in dup:
        dup_evs.extend(ca._parse_stream_line(ln, counter3, names3, sent3))
    assert [e["kind"] for e in dup_evs] == ["thought", "narration"], dup_evs
    assert dup_evs[1]["text"] == "先看看"

    # 13. narration 带稳定 id（content_index），前端据此区分「同一段增长」和「新一段输出」
    assert dup_evs[1]["id"] == 1, dup_evs[1]

    # 14. --include-partial-messages 增量思考 → thought_delta（逐 token 打字机流式）
    assert "--include-partial-messages" in cmd, "缺少 --include-partial-messages（thinking 不会流式）"
    partial = [
        '{"type":"stream_event","event":{"type":"content_block_delta","index":0,'
        '"delta":{"type":"thinking_delta","thinking":"先"}}}',
        '{"type":"stream_event","event":{"type":"content_block_delta","index":0,'
        '"delta":{"type":"thinking_delta","thinking":"看看"}}}',
        # 非 thinking delta（text / input_json）不当作 thought_delta 产出
        '{"type":"stream_event","event":{"type":"content_block_delta","index":1,'
        '"delta":{"type":"text_delta","text":"好"}}}',
        '{"type":"stream_event","event":{"type":"content_block_start","index":0,'
        '"content_block":{"type":"thinking","thinking":""}}}',
    ]
    partial_evs = _feed(partial)
    assert partial_evs == [
        {"kind": "thought_delta", "text": "先"},
        {"kind": "thought_delta", "text": "看看"},
    ], partial_evs

    # 15. 完整 thinking 块仍按旧逻辑输出 thought（供落库/历史回放），不因增量而丢失
    evs_after = _feed([
        '{"type":"assistant","message":{"content":[{"type":"thinking","thinking":"先看看"}]}}',
    ])
    assert [e["kind"] for e in evs_after] == ["thought"], evs_after

    # 16. control_request(can_use_tool) → permission_ask（claude 模式的确认卡片来源）
    ctr = _feed(['{"type":"control_request","request_id":"rq-1",'
                 '"request":{"subtype":"can_use_tool","tool_name":"Bash",'
                 '"input":{"command":"rm -rf x"},"tool_use_id":"tu_x"}}'])
    assert len(ctr) == 1 and ctr[0]["kind"] == "permission_ask", ctr
    assert ctr[0]["request_id"] == "rq-1" and ctr[0]["tool"] == "Bash"
    assert ctr[0]["input"] == {"command": "rm -rf x"} and ctr[0]["tool_use_id"] == "tu_x"
    # 非 can_use_tool 的 control_request 不产出事件（如 control_cancel_request）
    assert _feed(['{"type":"control_request","request_id":"rq-2",'
                  '"request":{"subtype":"interrupt"}}']) == []

    print("ALL PASS (16/16)")


if __name__ == "__main__":
    main()
