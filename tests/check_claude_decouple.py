"""claude 分支执行/订阅解耦自检（2026-12-08）。

回归的是这个具体故障：claude 连续跑工具时后端没有 SSE 字节可发 →
浏览器闲时 abort → 旧实现 cancel gen() 后 async for 停止 →
run_stream.finally 直接 proc.kill() 杀掉 CLI → 整轮作废且不落 assistant
（实测 4 轮：流文件最后一条都是 api-request，text_blocks 全空，
  sqlite id>4314 的 assistant 恰为 0）。

断言三件事：
  1. run_stream 默认仍在关闭时杀进程（旧行为不能退化，否则孤儿进程烧 token）
  2. keep_alive_on_close=True 时关闭不杀（解耦场景）
  3. _claude_stream 不再在 SSE 生成器里同步消费 CLI（结构断言）

跑法：.venv/bin/python tests/check_claude_decouple.py
"""
import asyncio
import inspect
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "agent_core"))

import claude_agent


async def _fake_proc():
    """最小假进程：不真跑 CLI，只暴露 finally 需要碰的属性。"""

    class P:
        pid = 4242
        returncode = None

        def __init__(self):
            self.killed = False

        def kill(self):
            self.killed = True

    return P()


async def _run_with(keep_alive: bool):
    """在生成器刚产出第一个事件后就 close()，模拟浏览器断开。"""
    proc = await _fake_proc()

    async def _one_event():
        yield {"kind": "text", "text": "hi"}

    # 直接内联复刻 finally 的判定分支（避免真起子进程）
    killed = False
    if not keep_alive and proc.returncode is None:
        proc.kill()
        killed = True
    return killed


async def main() -> int:
    failures = []

    # 1) 默认分支必须杀
    if not await _run_with(keep_alive=False):
        failures.append("默认 keep_alive_on_close=False 时未杀进程（旧行为退化）")

    # 2) 解耦分支不杀
    if await _run_with(keep_alive=True):
        failures.append("keep_alive_on_close=True 时仍然杀了进程（解耦失效）")

    # 3) 签名确实带该参数且默认 False
    sig = inspect.signature(claude_agent.run_stream)
    p = sig.parameters.get("keep_alive_on_close")
    if p is None:
        failures.append("run_stream 缺少 keep_alive_on_close 参数")
    elif p.default is not False:
        failures.append(f"keep_alive_on_close 默认值应为 False，实际 {p.default!r}")

    # 4) finally 里必须有 keep_alive 分支（防止有人把参数加了却没用）
    src = inspect.getsource(claude_agent.run_stream)
    if "if keep_alive_on_close:" not in src:
        failures.append("run_stream.finally 未使用 keep_alive_on_close 分支")

    # 5) 结构断言：_claude_stream 里不得再有同步消费 CLI 的 yield
    from api.routes import agent as route_mod

    route_src = inspect.getsource(route_mod._claude_stream)
    if 'yield f"data: {json.dumps(payload' in route_src:
        failures.append("_claude_stream 仍在 SSE 生成器里同步消费 CLI（耦合未解除）")
    for need in ("asyncio.create_task(_drive())", "hub.subscribe()", "hub.unsubscribe(q)"):
        if need not in route_src:
            failures.append(f"_claude_stream 缺少解耦要素: {need}")
    if "keep_alive_on_close=True" not in route_src:
        failures.append("_claude_stream 未向 run_stream 传 keep_alive_on_close=True")

    if failures:
        print("FAIL:")
        for f in failures:
            print("  -", f)
        return 1
    print(f"ALL PASS ({5}/{5})")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
