#!/usr/bin/env python3
"""codex_agent app-server 通知映射自检（2026-12-28 切到 app-server 后）：

不依赖真实 CLI，喂 0.180 实测形状的通知验证：
  item/started+completed → tool_start/tool_result（step 配对）；
  reasoning 摘要增量 → thought_delta + thought；agentMessage(commentary) → narration；
  agentMessage(最终) → result；mcpToolCall / fileChange 工具卡；turn/completed → turn_done
  （含 usage）；error/warning → error_item；thread params（reviewer=user + workspace-write）。
跑法：python3 tests/check_codex_stream_parse.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "agent_core"))

import codex_agent as ca  # noqa: E402


def _feed(msgs):
    state = ca._CodexState()
    out = []
    for m in msgs:
        out.extend(ca._notification_events(m, state))
    return state, out


def main():
    state, evs = _feed([
        {"method": "item/started", "params": {"item": {
            "type": "reasoning", "id": "rs_1", "summary": []}}},
        {"method": "item/reasoning/summaryTextDelta",
         "params": {"itemId": "rs_1", "delta": "想一下"}},
        {"method": "item/completed", "params": {"item": {
            "type": "reasoning", "id": "rs_1", "summary": ["想一下"]}}},
        {"method": "item/started", "params": {"item": {
            "type": "commandExecution", "id": "c1", "command": "ls",
            "status": "inProgress", "aggregatedOutput": None, "exitCode": None}}},
        {"method": "item/completed", "params": {"item": {
            "type": "commandExecution", "id": "c1", "command": "ls",
            "status": "completed", "aggregatedOutput": "a.txt\nb.txt", "exitCode": 0}}},
        {"method": "item/started", "params": {"item": {
            "type": "commandExecution", "id": "c2", "command": "false",
            "status": "inProgress", "aggregatedOutput": None, "exitCode": None}}},
        {"method": "item/completed", "params": {"item": {
            "type": "commandExecution", "id": "c2", "command": "false",
            "status": "failed", "aggregatedOutput": "boom", "exitCode": 1}}},
        {"method": "item/completed", "params": {"item": {
            "type": "agentMessage", "id": "m0", "text": "我先查一下", "phase": "commentary"}}},
        {"method": "item/completed", "params": {"item": {
            "type": "agentMessage", "id": "m1", "text": "最终答案", "phase": None}}},
        {"method": "warning", "params": {"message": "metadata missing"}},
        {"method": "thread/tokenUsage/updated", "params": {"tokenUsage": {"total": {
            "inputTokens": 10, "outputTokens": 5, "totalTokens": 15}}}},
        {"method": "turn/completed", "params": {"turn": {"id": "t1", "status": "completed"}}},
    ])
    kinds = [e["kind"] for e in evs]
    assert kinds == ["thought_delta", "thought", "tool_start", "tool_result",
                     "tool_start", "tool_result", "narration", "result",
                     "error_item", "turn_done"], kinds
    assert evs[0]["text"] == "想一下" and evs[1]["text"] == "想一下"
    # step 配对：started/completed 同号，且不同 item 递增
    assert evs[2]["step"] == evs[3]["step"] == 0
    assert evs[3]["result"] == "a.txt\nb.txt" and evs[3]["error"] is False
    assert evs[5]["step"] == 1 and evs[5]["error"] is True
    assert evs[6]["text"] == "我先查一下"
    assert evs[7]["text"] == "最终答案"
    assert evs[9]["usage"] == {"input_tokens": 10, "output_tokens": 5}

    # mcpToolCall started/completed → tool_start/tool_result（web_fetch MCP）
    st2, mcp_evs = _feed([
        {"method": "item/started", "params": {"item": {
            "type": "mcpToolCall", "id": "mc1", "server": "web_fetch",
            "tool": "web_fetch", "arguments": {"url": "https://example.com"},
            "status": "inProgress", "result": None, "error": None}}},
        {"method": "item/completed", "params": {"item": {
            "type": "mcpToolCall", "id": "mc1", "server": "web_fetch",
            "tool": "web_fetch", "arguments": {"url": "https://example.com"},
            "status": "completed",
            "result": {"content": [{"type": "text", "text": "Example Domain"}]},
            "error": None}}},
    ])
    assert [e["kind"] for e in mcp_evs] == ["tool_start", "tool_result"]
    assert mcp_evs[0]["tool"] == mcp_evs[1]["tool"] == "mcp__web_fetch__web_fetch"
    assert mcp_evs[0]["step"] == mcp_evs[1]["step"] == 0
    assert mcp_evs[1]["result"] == "Example Domain" and mcp_evs[1]["error"] is False

    # fileChange → apply_patch 卡片
    _, fc_evs = _feed([
        {"method": "item/started", "params": {"item": {
            "type": "fileChange", "id": "f1", "status": "inProgress",
            "changes": [{"path": "a.txt", "kind": {"type": "update"}, "diff": "@@"}]}}},
        {"method": "item/completed", "params": {"item": {
            "type": "fileChange", "id": "f1", "status": "declined",
            "changes": [{"path": "a.txt", "kind": {"type": "update"}, "diff": "@@"}]}}},
    ])
    assert [e["kind"] for e in fc_evs] == ["tool_start", "tool_result"]
    assert fc_evs[0]["tool"] == "apply_patch" and fc_evs[0]["args"]["files"] == ["a.txt"]
    assert fc_evs[1]["error"] is True

    # turn failed → turn_failed；error 通知拼 additionalDetails
    _, fe = _feed([
        {"method": "error", "params": {"error": {
            "message": "Reconnecting... 1/5",
            "additionalDetails": "unexpected status 401 Unauthorized"}}},
        {"method": "turn/completed", "params": {"turn": {
            "id": "t2", "status": "failed", "error": {"message": "boom"}}}},
    ])
    assert [e["kind"] for e in fe] == ["error_item", "turn_failed"]
    assert "401" in fe[0]["text"] and fe[1]["text"] == "boom"

    # 线程参数：交互模式 reviewer=user + on-request + workspace-write；非交互全放行
    tp = ca._thread_params("/tmp", "m1", True)
    assert tp == {"model": "m1", "cwd": "/tmp", "approvalPolicy": "on-request",
                  "approvalsReviewer": "user", "sandbox": "workspace-write"}, tp
    tp2 = ca._thread_params("", "", False)
    assert tp2 == {"approvalPolicy": "never", "sandbox": "danger-full-access"}, tp2

    # 历史摘要 + 组装
    hist = ca.build_history_context([
        {"role": "user", "content": "你好"},
        {"role": "assistant", "content": "x" * 600},
    ])
    assert "用户: 你好" in hist and "…(截断)" in hist
    assert ca.compose_message("", "x") == "x"
    assert "conversation_history" in ca.compose_message(hist, "x")

    # config.toml 写入：provider 前缀路由 + MCP web_fetch
    import json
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

    print("ALL PASS (check_codex_stream_parse)")


if __name__ == "__main__":
    main()
