#!/usr/bin/env python3
"""codex_agent 审批感知自检（2026-12-27）：

不依赖真实 CLI，喂样例行验证：
  - command_execution 审批受阻（status=failed + 空输出）→ tool_result + permission_ask
  - 正常 command_execution（status=completed）→ 只有 tool_result，不误报审批
  - 有输出的失败命令（普通 exec 错误）→ 只有 tool_result，不误报审批
  - 命令构造含 read-only + on-request + reviewer=user
跑法：python3 tests/check_codex_permission_ask.py
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "agent_core"))

import codex_agent as ca  # noqa: E402


def _feed(lines, interactive_approvals=True):
    counter = [0]
    ids = {}
    out = []
    for ln in lines:
        out.extend(ca._parse_line(ln, counter, ids,
                                   interactive_approvals=interactive_approvals))
    return out


def main():
    # 1) 审批受阻（interactive_approvals=True）：status=failed + 空 aggregated_output + 有 command
    evs = _feed([
        '{"type":"thread.started","thread_id":"tid-1"}',
        '{"type":"item.started","item":{"id":"i1","type":"command_execution","command":"rm -rf /x","aggregated_output":"","exit_code":null,"status":"in_progress"}}',
        '{"type":"item.completed","item":{"id":"i1","type":"command_execution","command":"rm -rf /x","aggregated_output":"","exit_code":1,"status":"failed"}}',
    ])
    kinds = [e["kind"] for e in evs]
    assert kinds == ["init", "tool_start", "tool_result", "permission_ask"], kinds
    ask = evs[3]
    assert ask["command"] == "rm -rf /x"
    assert ask["step"] == 0
    assert "自动审批" in ask["hint"]

    # 1b) 同一行 interactive_approvals=False → 不发 permission_ask（旧行为）
    evs_off = _feed([
        '{"type":"item.completed","item":{"id":"i1","type":"command_execution","command":"rm -rf /x","aggregated_output":"","exit_code":1,"status":"failed"}}',
    ], interactive_approvals=False)
    assert [e["kind"] for e in evs_off] == ["tool_result"], [e["kind"] for e in evs_off]

    # 2) 正常命令：status=completed → 不误报审批
    evs2 = _feed([
        '{"type":"thread.started","thread_id":"tid-1"}',
        '{"type":"item.started","item":{"id":"i2","type":"command_execution","command":"ls","aggregated_output":"","exit_code":null,"status":"in_progress"}}',
        '{"type":"item.completed","item":{"id":"i2","type":"command_execution","command":"ls","aggregated_output":"a.txt","exit_code":0,"status":"completed"}}',
    ])
    kinds2 = [e["kind"] for e in evs2]
    assert kinds2 == ["init", "tool_start", "tool_result"], kinds2

    # 3) 有输出的失败命令（普通 exec 错误）→ 不误报审批
    evs3 = _feed([
        '{"type":"thread.started","thread_id":"tid-1"}',
        '{"type":"item.started","item":{"id":"i3","type":"command_execution","command":"false","aggregated_output":"","exit_code":null,"status":"in_progress"}}',
        '{"type":"item.completed","item":{"id":"i3","type":"command_execution","command":"false","aggregated_output":"boom","exit_code":1,"status":"completed"}}',
    ])
    kinds3 = [e["kind"] for e in evs3]
    assert kinds3 == ["init", "tool_start", "tool_result"], kinds3
    assert evs3[2]["error"] is True

    # 4) 命令构造（默认 interactive_approvals=True：on-request + auto-review）
    cmd = ca._build_cmd("hi")
    assert 'approval_policy="on-request"' in cmd
    assert cmd[cmd.index("--approvals-reviewer") + 1] == "auto-review"
    assert "--dangerously-bypass-approvals-and-sandbox" not in cmd
    # 显式 interactive_approvals=False → 回退旧全放行开关
    cmd_bypass = ca._build_cmd("hi", interactive_approvals=False)
    assert "--dangerously-bypass-approvals-and-sandbox" in cmd_bypass

    print("✅ check_codex_permission_ask: all 4 assertions passed")


if __name__ == "__main__":
    main()
