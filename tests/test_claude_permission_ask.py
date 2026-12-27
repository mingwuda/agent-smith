"""claude 权限询问（can_use_tool）闸门的回归测试。

协议链路（实测 CLI 2.1.352）：
  claude CLI（--input-format stream-json --permission-prompt-tool stdio
              --permission-mode manual）
    → stdout: control_request(can_use_tool, request_id=...)
    → 宿主 yield permission_ask 并挂起
    → POST /sessions/{sid}/permission/{ask_id}/resolve → resolve_permission()
    → stdin: control_response(allow/deny) → CLI 同一轮内继续 → result
  无人确认（PERMISSION_WAIT_TIMEOUT）→ 自动 deny。

跑法：python -m pytest tests/test_claude_permission_ask.py -q
"""
import asyncio
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "agent_core"))

import claude_agent  # noqa: E402


# ── 1. 解析层：control_request → permission_ask ──────────────────────

def test_parse_control_request_can_use_tool():
    line = json.dumps({
        "type": "control_request", "request_id": "rid-1",
        "request": {"subtype": "can_use_tool", "tool_name": "Bash",
                    "input": {"command": "rm -rf /tmp/x"}},
    })
    evs = claude_agent._parse_stream_line(line, [0], {}, set())
    assert len(evs) == 1 and evs[0]["kind"] == "permission_ask"
    assert evs[0]["request_id"] == "rid-1"
    assert evs[0]["tool"] == "Bash"
    assert evs[0]["input"] == {"command": "rm -rf /tmp/x"}


def test_parse_control_request_other_subtype_ignored():
    line = json.dumps({"type": "control_request", "request_id": "r",
                       "request": {"subtype": "can_use_tool_other"}})
    assert claude_agent._parse_stream_line(line, [0], {}, set()) == []


# ── 2. resolve_permission 的归属校验与幂等 ───────────────────────────

def test_resolve_permission_checks_thread_key_and_is_idempotent():
    p = claude_agent._PendingPermission("ask-1", "u1:s1", "Bash", {"command": "x"})
    claude_agent._permission_asks["ask-1"] = p
    try:
        # 不存在的 ask
        assert claude_agent.resolve_permission("nope", "u1:s1", "allow") is False
        # 跨用户 / 跨会话：必须拒绝，且不得唤醒挂起的询问
        assert claude_agent.resolve_permission("ask-1", "u2:s1", "allow") is False
        assert claude_agent.resolve_permission("ask-1", "u1:s2", "allow") is False
        assert not p.event.is_set()
        # 正确归属 → 放行
        assert claude_agent.resolve_permission("ask-1", "u1:s1", "allow") is True
        assert p.event.is_set() and p.decision == "allow"
        # 已处理 → 二次 resolve 不再改判（前端显示「已失效」）
        assert claude_agent.resolve_permission("ask-1", "u1:s1", "deny") is False
        assert p.decision == "allow"
    finally:
        claude_agent._permission_asks.pop("ask-1", None)


# ── 3. run_stream 集成：挂起 → resolve → control_response → result ────

class _FakeStdin:
    def __init__(self):
        self.writes = []

    def write(self, b):
        self.writes.append(json.loads(b.decode()))

    async def drain(self):
        pass

    def close(self):
        pass


class _FakeStdout:
    def __init__(self, lines):
        self._lines = list(lines)

    async def readline(self):
        await asyncio.sleep(0.01)
        return self._lines.pop(0) if self._lines else b""


class _FakeStderr:
    async def read(self):
        return b""


class _FakeProc:
    def __init__(self, lines):
        self.stdout = _FakeStdout(lines)
        self.stderr = _FakeStderr()
        self.stdin = _FakeStdin()
        self.returncode = None
        self.killed = False

    async def wait(self):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9


def _lines():
    return [
        json.dumps({"type": "control_request", "request_id": "rid-9",
                    "request": {"subtype": "can_use_tool", "tool_name": "Bash",
                                "input": {"command": "rm -rf /tmp/victim"}}}).encode() + b"\n",
        json.dumps({"type": "result", "result": "done"}).encode() + b"\n",
    ]


async def _run(decision: str):
    proc = _FakeProc(_lines())
    orig = claude_agent.asyncio.create_subprocess_exec

    async def fake_exec(*a, **kw):
        return proc

    claude_agent.asyncio.create_subprocess_exec = fake_exec
    try:
        got, asks = [], []
        async for ev in claude_agent.run_stream("hi", workdir="/tmp", model="m",
                                                resume=False, ask_key="u1:s1"):
            got.append(ev["kind"])
            if ev["kind"] == "permission_ask":
                asks.append(ev)
                assert claude_agent.resolve_permission(ev["ask_id"], "u1:s1",
                                                       decision) is True
        return proc, got, asks
    finally:
        claude_agent.asyncio.create_subprocess_exec = orig


def test_run_stream_suspends_and_sends_allow_control_response():
    proc, got, asks = asyncio.run(_run("allow"))
    assert got.count("permission_ask") == 1 and "result" in got
    assert asks[0]["tool"] == "Bash" and asks[0]["args"] == {"command": "rm -rf /tmp/victim"}
    # 首条 stdin 是 user 消息（--input-format stream-json），第二条是 control_response
    assert proc.stdin.writes[0]["type"] == "user"
    resp = proc.stdin.writes[1]
    assert resp["type"] == "control_response"
    assert resp["response"]["request_id"] == "rid-9"
    assert resp["response"]["response"] == {"behavior": "allow",
                                            "updatedInput": {"command": "rm -rf /tmp/victim"}}
    assert not claude_agent._permission_asks, "询问结束后必须从登记表摘除（防泄漏）"


def test_run_stream_sends_deny_control_response():
    proc, got, _ = asyncio.run(_run("deny"))
    body = proc.stdin.writes[1]["response"]["response"]
    assert body["behavior"] == "deny" and "用户取消" in body["message"]
    assert "result" in got


def test_run_stream_timeout_auto_denies(monkeypatch):
    proc = _FakeProc(_lines())
    orig_exec = claude_agent.asyncio.create_subprocess_exec
    orig_to = claude_agent.PERMISSION_WAIT_TIMEOUT

    async def fake_exec(*a, **kw):
        return proc

    claude_agent.asyncio.create_subprocess_exec = fake_exec
    monkeypatch.setattr(claude_agent, "HEARTBEAT_INTERVAL", 0.01)
    claude_agent.PERMISSION_WAIT_TIMEOUT = 0.05
    try:
        async def collect():
            return [ev["kind"] async for ev in claude_agent.run_stream(
                "hi", workdir="/tmp", model="m", resume=False, ask_key="u1:s1")]

        got = asyncio.run(collect())
    finally:
        claude_agent.asyncio.create_subprocess_exec = orig_exec
        claude_agent.PERMISSION_WAIT_TIMEOUT = orig_to

    body = proc.stdin.writes[1]["response"]["response"]
    assert body["behavior"] == "deny"
    assert "未确认" in body["message"]
    assert "permission_ask" in got and "result" in got
    assert not claude_agent._permission_asks


def test_run_stream_cancel_while_waiting_cleans_registry():
    """等用户确认时被取消（用户点停止 → driver cancel → 生成器 aclose）也要摘除登记。"""
    proc = _FakeProc(_lines())
    orig_exec = claude_agent.asyncio.create_subprocess_exec

    async def fake_exec(*a, **kw):
        return proc

    claude_agent.asyncio.create_subprocess_exec = fake_exec
    try:
        async def main():
            agen = claude_agent.run_stream("hi", workdir="/tmp", model="m",
                                           resume=False, ask_key="u1:s1")
            try:
                async for ev in agen:
                    if ev["kind"] == "permission_ask":
                        break
                await agen.aclose()
            finally:
                await agen.aclose()
        asyncio.run(main())
    finally:
        claude_agent.asyncio.create_subprocess_exec = orig_exec

    assert not claude_agent._permission_asks, "取消后询问登记未摘除（泄漏）"
    # 摘除后旧 ask_id 再 resolve 必须失败
    assert ca_resolve("rid-9") is False


def ca_resolve(ask_id):
    return claude_agent.resolve_permission(ask_id, "u1:s1", "allow")


# ── 4. 前端确认卡片：回放守卫 + 端点对齐（源码级，前端无测试框架）──────

def _streaming_src():
    from pathlib import Path
    return (Path(__file__).resolve().parents[1] / "desktop" / "js" / "features"
            / "streaming.js").read_text(encoding="utf-8")


def _permission_case_block():
    import re
    src = _streaming_src()
    m = re.search(r"case 'permission_ask':", src)
    assert m, "streaming.js 未处理 permission_ask 事件（确认卡片不会弹）"
    rest = src[m.end():]
    nxt = re.search(r"\n    case '", rest)
    return rest[:nxt.start()] if nxt else rest


def test_frontend_permission_ask_replay_guard_and_endpoint():
    block = _permission_case_block()
    assert "_isReplaying && !_isReconstructing" in block, \
        "缺回放守卫：刷新/切到已结束会话会重弹陈旧的确认卡片"
    assert "/permission/" in block and "/resolve" in block
    assert "httpOk" in block, "必须检查 resp.ok，否则 404 会被报成含糊的「已失效」"


def test_backend_permission_resolve_route_matches_frontend_path():
    """前后端路径必须对齐（历史事故：前端打到不存在的 /agent/sessions/... → 404）。"""
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "agent_core" / "api" / "routes"
           / "agent.py").read_text(encoding="utf-8")
    assert '/sessions/{session_id}/permission/{ask_id}/resolve' in src


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
