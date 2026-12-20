"""自检：claude 分支长工具期间 stdout 静默时，run_stream 必须周期 yield ping 心跳，
且 IDLE_TIMEOUT 仍能把真正卡死的 CLI 杀掉（不能因心跳无限续命）。

背景：前端 15s 无字节判定流僵死并接管，claude 无心跳导致执行中卡片被清空。
跑法：python tests/check_claude_heartbeat.py
"""
import asyncio
import inspect
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "agent_core"))

import claude_agent


class _FakeStdout:
    def __init__(self, lines, gap):
        self._lines = list(lines)
        self._gap = gap

    async def readline(self):
        await asyncio.sleep(self._gap)
        return self._lines.pop(0) if self._lines else b""


class _FakeStderr:
    async def read(self):
        return b""


class _FakeProc:
    def __init__(self, lines, gap):
        self._lines = lines
        self._gap = gap
        self.stdout = _FakeStdout(lines, gap)
        self.stderr = _FakeStderr()
        self.returncode = None
        self.killed = False

    async def wait(self):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9


async def main() -> int:
    failures = []
    orig_exec = claude_agent.asyncio.create_subprocess_exec
    orig_hb, orig_idle = claude_agent.HEARTBEAT_INTERVAL, claude_agent.IDLE_TIMEOUT
    claude_agent.HEARTBEAT_INTERVAL = 0.02
    claude_agent.IDLE_TIMEOUT = 0.8
    try:
        init = json.dumps({"type": "system", "subtype": "init", "session_id": "s1"}).encode() + b"\n"
        res = json.dumps({"type": "result", "result": "ok", "session_id": "s1"}).encode() + b"\n"
        proc = _FakeProc([init, res], gap=0.1)

        async def fake_exec(*a, **kw):
            return proc

        claude_agent.asyncio.create_subprocess_exec = fake_exec
        got = []
        async for ev in claude_agent.run_stream("hi", model="m"):
            got.append(ev["kind"])
        pings = got.count("ping")
        if pings < 2:
            failures.append(f"stdout 静默期间未持续发 ping: {got}")
        if "init" not in got or "result" not in got:
            failures.append(f"正常事件缺失: {got}")

        # 真卡死：长时间无输出必须仍超时报错，而不是被心跳永久续命
        claude_agent.IDLE_TIMEOUT = 0.12
        stuck = _FakeProc([], gap=5)

        async def fake_exec_stuck(*a, **kw):
            return stuck

        claude_agent.asyncio.create_subprocess_exec = fake_exec_stuck
        kinds = []
        try:
            async for ev in claude_agent.run_stream("hi", model="m"):
                kinds.append(ev["kind"])
            failures.append("CLI 无输出但未触发 IDLE_TIMEOUT")
        except RuntimeError:
            if "ping" not in kinds:
                failures.append("超时前未发过 ping")
            if not stuck.killed:
                failures.append("超时后未 kill CLI")
    finally:
        claude_agent.asyncio.create_subprocess_exec = orig_exec
        claude_agent.HEARTBEAT_INTERVAL, claude_agent.IDLE_TIMEOUT = orig_hb, orig_idle

    from api.routes import agent as route_mod
    if 'kind == "ping"' not in inspect.getsource(route_mod._claude_stream):
        failures.append("_claude_stream 未处理 ping 事件（心跳到不了前端）")

    if failures:
        print("FAIL:")
        for f in failures:
            print("  -", f)
        return 1
    print("ALL PASS (heartbeat + idle timeout)")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
