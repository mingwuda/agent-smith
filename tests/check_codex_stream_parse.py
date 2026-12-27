#!/usr/bin/env python3
"""codex_agent JSONL 解析器自检：不依赖真实 CLI，喂样例行验证事件流。

覆盖（2026-12-24 对 codex 0.180 实测的事件形状）：
  thread.started→init / turn.started 忽略 / reasoning→thought /
  command_execution started+completed→tool_start+tool_result（step 配对）/ 
  agent_message→result / error item→error_item / turn.completed→turn_done /
  turn.failed→turn_failed / 非 JSON 行容错 / 命令构造（resume 位置、prompt 收尾）
跑法：python3 tests/check_codex_stream_parse.py
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "agent_core"))

import codex_agent as ca  # noqa: E402


def _feed(lines):
    counter = [0]
    ids = {}
    out = []
    for ln in lines:
        out.extend(ca._parse_line(ln, counter, ids))
    return out


def main():
    sample = [
        '{"type":"thread.started","thread_id":"tid-1"}',
        'not-json garbage',
        '{"type":"turn.started"}',
        '{"type":"item.completed","item":{"id":"i1","type":"reasoning","text":"想一下"}}',
        '{"type":"item.started","item":{"id":"i2","type":"command_execution","command":"ls","aggregated_output":"","exit_code":null,"status":"in_progress"}}',
        '{"type":"item.completed","item":{"id":"i2","type":"command_execution","command":"ls","aggregated_output":"a.txt\\nb.txt","exit_code":0,"status":"completed"}}',
        '{"type":"item.started","item":{"id":"i3","type":"command_execution","command":"false","aggregated_output":"","exit_code":null,"status":"in_progress"}}',
        '{"type":"item.completed","item":{"id":"i3","type":"command_execution","command":"false","aggregated_output":"boom","exit_code":1,"status":"completed"}}',
        '{"type":"item.completed","item":{"id":"i4","type":"agent_message","text":"最终答案"}}',
        '{"type":"item.completed","item":{"id":"i5","type":"error","message":"model metadata missing"}}',
        '{"type":"turn.completed","usage":{"input_tokens":10,"output_tokens":5}}',
    ]
    evs = _feed(sample)
    kinds = [e["kind"] for e in evs]
    assert kinds == ["init", "thought", "tool_start", "tool_result",
                     "tool_start", "tool_result", "result", "error_item",
                     "turn_done"], kinds
    assert evs[0]["session_id"] == "tid-1"
    # step 配对：started/completed 同号
    assert evs[2]["step"] == evs[3]["step"] == 0
    assert evs[3]["result"] == "a.txt\nb.txt" and evs[3]["error"] is False
    assert evs[5]["error"] is True
    assert evs[6]["text"] == "最终答案"
    assert evs[8]["usage"] == {"input_tokens": 10, "output_tokens": 5}

    # mcp_tool_call started/completed → tool_start/tool_result（web_fetch MCP）
    mcp_evs = _feed([
        '{"type":"item.started","item":{"id":"m1","type":"mcp_tool_call","server":"web_fetch","tool":"web_fetch","arguments":{"url":"https://example.com"},"result":null,"error":null,"status":"in_progress"}}',
        '{"type":"item.completed","item":{"id":"m1","type":"mcp_tool_call","server":"web_fetch","tool":"web_fetch","arguments":{"url":"https://example.com"},"result":{"content":[{"type":"text","text":"Example Domain"}],"structured_content":null},"error":null,"status":"completed"}}',
    ])
    assert [e["kind"] for e in mcp_evs] == ["tool_start", "tool_result"]
    assert mcp_evs[0]["tool"] == mcp_evs[1]["tool"] == "mcp__web_fetch__web_fetch"
    assert mcp_evs[0]["step"] == mcp_evs[1]["step"]
    assert mcp_evs[1]["result"] == "Example Domain" and mcp_evs[1]["error"] is False

    # turn.failed
    evs2 = _feed(['{"type":"turn.failed","error":{"message":"boom"}}'])
    assert evs2[0]["kind"] == "turn_failed" and evs2[0]["text"] == "boom"

    # reasoning started（无文本）跳过
    evs3 = _feed(['{"type":"item.started","item":{"id":"r1","type":"reasoning","text":""}}'])
    assert evs3 == []

    # 命令构造：resume 子命令插在参数之后、prompt 收尾
    cmd = ca._build_cmd("hi")
    assert cmd[0].endswith("codex") and cmd[1] == "exec" and cmd[2] == "--json"
    assert "--skip-git-repo-check" in cmd
    # 审批（默认 interactive_approvals=True）：on-request + auto-review（2026-12-27 接入）。
    # reviewer=user 会被 codex exec 非交互模式立即拒绝（stderr 实测，整轮崩溃），
    # 管道下只有 auto-review 能完成审批判定。审批被拒的危险命令由 run_stream 以
    # permission_ask 事件推给前端同一张确认卡片做知情回执。
    # 显式传 interactive_approvals=False 时回退 --dangerously-bypass-approvals-and-sandbox（旧全放行）。
    assert 'approval_policy="on-request"' in cmd
    assert "--approvals-reviewer" in cmd and cmd[cmd.index("--approvals-reviewer") + 1] == "auto-review"
    assert "--dangerously-bypass-approvals-and-sandbox" not in cmd
    assert cmd[-1] == "hi"
    cmd2 = ca._build_cmd("next", "tid-9", resume=True, model="m1", workdir="/tmp")
    assert cmd2[cmd2.index("-m") + 1] == "m1"
    cmd_effort = ca._build_cmd("hi", effort="low")
    assert cmd_effort[cmd_effort.index("--effort") + 1] == "low"
    assert "--effort" not in ca._build_cmd("hi")
    assert cmd2[cmd2.index("-C") + 1] == "/tmp"
    assert cmd2[cmd2.index("resume") + 1] == "tid-9"
    assert cmd2[-1] == "next"
    # resume=True 但无 thread_id → 不带 resume（全新会话）
    cmd3 = ca._build_cmd("fresh", "", resume=True)
    assert "resume" not in cmd3

    # 历史摘要 + 组装
    hist = ca.build_history_context([
        {"role": "user", "content": "你好"},
        {"role": "assistant", "content": "x" * 600},
    ])
    assert "用户: 你好" in hist and "…(截断)" in hist
    assert ca.compose_message("", "x") == "x"
    assert "conversation_history" in ca.compose_message(hist, "x")

    # config.toml 写入：provider 前缀路由
    import tempfile
    old_home = ca.CODEX_HOME
    try:
        with tempfile.TemporaryDirectory() as td:
            ca.CODEX_HOME = td
            ca.write_config("", "m-test")
            cfg = open(os.path.join(td, "config.toml"), encoding="utf-8").read()
            assert 'base_url = "%s/v1"' % ca.SHIM_BASE_URL in cfg
            assert 'wire_api = "responses"' in cfg
            assert 'model = "m-test"' in cfg
            ca.write_config("ark", "m2")
            cfg2 = open(os.path.join(td, "config.toml"), encoding="utf-8").read()
            assert "/p/ark/v1" in cfg2
            # 0.180：disable_response_storage 已移除（写了会被忽略+警告），
            # model_catalog.json 必须存在且含本次模型（否则 metadata 警告）
            assert "disable_response_storage" not in cfg2
            assert 'model_catalog_json' in cfg2
            assert '[mcp_servers.web_fetch]' in cfg2
            assert 'mcp_fetch_server.py' in cfg2
            assert 'default_tools_approval_mode = "approve"' in cfg2
            catalog = json.load(open(os.path.join(td, "model_catalog.json"), encoding="utf-8"))
            slugs = {m.get("slug") for m in catalog["models"]}
            assert {"m-test", "m2"} <= slugs
    finally:
        ca.CODEX_HOME = old_home

    print("ALL PASS (8/8)")


if __name__ == "__main__":
    main()
