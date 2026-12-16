"""claude 分支执行/订阅解耦自检（2026-12-15 更新）。

回归的是这个具体故障：claude 连续跑工具时后端没有 SSE 字节可发 →
浏览器闲时 abort → 旧实现 cancel gen() 后 async for 停止 →
run_stream.finally 直接 proc.kill() 杀掉 CLI → 整轮作废且不落 assistant
（实测 4 轮：流文件最后一条都是 api-request，text_blocks 全空，
  sqlite id>4314 的 assistant 恰为 0）。

执行已挪进后台 driver 后，生成器只在 driver 内被消费；被提前关闭只剩
「用户点停止 → /cancel」这一种情况，必须杀 CLI，不能再用 keep_alive_on_close
跳过 kill（否则停止按钮只停前端、子进程继续跑）。

断言：
  1. run_stream 生成器被提前关闭时必须杀进程（无 keep_alive 逃逸）
  2. keep_alive_on_close 参数已移除
  3. _claude_stream 不再在 SSE 生成器里同步消费 CLI，且不传 keep_alive_on_close

跑法：.venv/bin/python tests/check_claude_decouple.py
"""
import inspect
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "agent_core"))

import claude_agent


async def main() -> int:
    failures = []

    # 1) 签名不应再有 keep_alive_on_close 逃逸开关
    sig = inspect.signature(claude_agent.run_stream)
    if "keep_alive_on_close" in sig.parameters:
        failures.append("run_stream 仍保留 keep_alive_on_close（停止时可能不杀 CLI）")

    # 2) finally 必须无条件 kill 仍在运行的进程
    src = inspect.getsource(claude_agent.run_stream)
    if "if proc_ref.returncode is None:" not in src or "proc_ref.kill()" not in src:
        failures.append("run_stream.finally 缺少无条件 proc_ref.kill()")
    if "keeping CLI alive" in src:
        failures.append("run_stream.finally 仍存在 keep alive 分支")

    # 3) 结构断言：_claude_stream 里不得再有同步消费 CLI 的 yield，也不传逃逸开关
    from api.routes import agent as route_mod

    route_src = inspect.getsource(route_mod._claude_stream)
    if 'yield f"data: {json.dumps(payload' in route_src:
        failures.append("_claude_stream 仍在 SSE 生成器里同步消费 CLI（耦合未解除）")
    for need in ("asyncio.create_task(_drive())", "hub.subscribe()", "hub.unsubscribe(q)"):
        if need not in route_src:
            failures.append(f"_claude_stream 缺少解耦要素: {need}")
    if "keep_alive_on_close" in route_src:
        failures.append("_claude_stream 仍在传 keep_alive_on_close（停止时 CLI 不杀）")

    if failures:
        print("FAIL:")
        for f in failures:
            print("  -", f)
        return 1
    print("ALL PASS (3/3)")
    return 0


if __name__ == "__main__":
    sys.exit(__import__("asyncio").run(main()))
