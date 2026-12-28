#!/usr/bin/env python3
"""codex_agent 审批闸门自检（2026-12-28 app-server 版）：

app-server 的审批是真实双向闸门（reviewer=user）：
  - 审批服务端请求 → permission_ask 事件（tool/args/step/item_id）；
  - 用户 allow/deny → JSON-RPC result（accept/decline，permissions 特例）；
  - resolve_approval 校验归属键、幂等（重复点击 False）；
  - 拒绝/超时 → decline（不自动放行）。
跑法：python3 tests/check_codex_permission_ask.py
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "agent_core"))

import codex_agent as ca  # noqa: E402


def main():
    state = ca._CodexState()
    params = {"kind": "command", "threadId": "t1", "turnId": "u1",
              "itemId": "c1", "startedAtMs": 1,
              "reason": "write file", "command": "/bin/bash -lc 'touch x'",
              "cwd": "/tmp"}
    ev = ca._approval_event("item/commandExecution/requestApproval", params, state)
    assert ev["kind"] == "permission_ask" and ev["tool"] == "bash"
    assert ev["args"] == {"command": "/bin/bash -lc 'touch x'"}
    assert ev["step"] == 0 and ev["item_id"] == "c1"
    # 同一 itemId 再取同一 step（与 tool_start 配对）
    assert ca._approval_event("item/commandExecution/requestApproval",
                              params, state)["step"] == 0

    # 响应 schema：command/fileChange 用 decision；permissions 用 granted profile
    assert ca._approval_result("item/commandExecution/requestApproval", params,
                               True) == {"decision": "accept"}
    assert ca._approval_result("item/commandExecution/requestApproval", params,
                               False) == {"decision": "decline"}
    assert ca._approval_result("item/fileChange/requestApproval", params,
                               False) == {"decision": "decline"}
    perm_params = {"itemId": "p1", "reason": "net",
                   "permissions": {"network": {"enabled": True}}}
    pev = ca._approval_event("item/permissions/requestApproval", perm_params, state)
    assert pev["tool"] == "permissions"
    assert ca._approval_result("item/permissions/requestApproval", perm_params,
                               True) == {"permissions": {"network": {"enabled": True}},
                                         "scope": "turn"}
    assert ca._approval_result("item/permissions/requestApproval", perm_params,
                               False) == {"permissions": {}, "scope": "turn"}

    # resolve_approval 归属校验 + 幂等
    async def _resolve_check():
        p = ca._PendingApproval("ask-1", "u1:s1",
                                "item/commandExecution/requestApproval",
                                params, params["command"], 0)
        ca._approval_asks["ask-1"] = p
        try:
            assert ca.resolve_approval("nope", "u1:s1", "allow") is False
            assert ca.resolve_approval("ask-1", "u2:s1", "allow") is False
            assert ca.resolve_approval("ask-1", "u1:s1", "allow") is True
            assert p.decision == "allow" and p.event.is_set()
            assert ca.resolve_approval("ask-1", "u1:s1", "deny") is False  # 幂等
        finally:
            ca._approval_asks.pop("ask-1", None)

    asyncio.run(_resolve_check())

    # 默认重试：decline 时 decision 为 deny（不会放行）
    p2 = ca._PendingApproval("ask-2", "u1:s1",
                             "item/commandExecution/requestApproval",
                             params, params["command"], 0)
    assert p2.decision == "" and not p2.event.is_set()

    print("✅ check_codex_permission_ask: all assertions passed")


if __name__ == "__main__":
    main()
