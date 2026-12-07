"""自检：run_stream 生成器被提前关闭时，claude 子进程必须被杀掉。

复现 2026-12-07 事故：SSE 客户端断开 → gen() 被 cancel → async for 停止 →
run_stream 的 finally 执行 → 此前 finally 只 cancel stderr_task，CLI 变孤儿
进程继续烧上游 token（实测挂起 1 小时、29 次 api-request）。
修复：finally 里 proc.returncode is None 时 kill。

用法：python3 check_claude_orphan_kill.py
"""
import asyncio
import os
import signal
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent_core"))
os.environ.setdefault("CLAUDE_AGENT_IDLE_TIMEOUT", "30")


async def main():
    import claude_agent

    # 用一个必然长时间运行的命令模拟「CLI 还在跑、输出还没来」：
    # claude -p 本身启动慢，这里直接用 run_stream 跑一个会 sleep 的假 CLI 不可行，
    # 所以用真实 claude 但消息让它执行一个长 sleep —— 或者更简单：
    # 启动 run_stream，拿到第一个事件后立刻关闭生成器，断言进程被杀。
    # claude 未安装时跳过（CI 环境无 CLI）。
    if not claude_agent.available():
        print("SKIP: claude CLI 未安装")
        return 0

    agen = claude_agent.run_stream("只回复 ok", session_id="", workdir="/tmp",
                                   resume=False)
    got_event = False
    async for ev in agen:
        got_event = True
        break  # 拿到 init 事件就关闭生成器，模拟 SSE 客户端断开
    assert got_event, "run_stream 未产出任何事件"
    await agen.aclose()  # 触发 finally

    # 给 kill 一点时间生效。只看本脚本的直接子进程：
    # 按 cmdline 匹配会误伤同机的其他 claude 进程（如桌面服务/agent 自身）
    deadline = time.time() + 5
    while time.time() < deadline:
        leftover = _our_claude_children()
        if not leftover:
            print("PASS: 生成器关闭后 claude 子进程已被杀掉")
            return 0
        await asyncio.sleep(0.2)
    print("FAIL: 生成器关闭后仍有 claude 子进程存活:", leftover)
    for pid in leftover:
        os.kill(pid, signal.SIGKILL)
    return 1


def _our_claude_children() -> list[int]:
    me = os.getpid()
    leftover = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/stat", "rb") as f:
                ppid = int(f.read().split(b")")[-1].split()[1])
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cmd = f.read().decode("utf-8", "replace")
        except (FileNotFoundError, PermissionError, ProcessLookupError, ValueError, IndexError):
            continue
        if ppid == me and cmd.startswith("claude"):
            leftover.append(int(pid))
    return leftover


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
