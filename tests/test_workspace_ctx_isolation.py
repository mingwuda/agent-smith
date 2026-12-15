"""回归测试：工具层 workspace / current_user 必须按 async 请求隔离（ContextVar）。

验证两件事：
1. 在 /run/stream 的 async 任务里 set_workspace 后，真实 @tool.ainvoke 路径
   （LangChain 内部 asyncio 线程池 + copy_context）能读到该值，而不是退化到默认。
2. 两个并发请求各自 set 不同 workspace，工具执行互不串目录 / 不串用户。

用 asyncio.run 包裹，避免引入 pytest-asyncio 依赖。

ponytail: 必须 `from agent_core.main import app` 触发 sys.path 注入——本文件只
import agent_core.tools.*，而 agent_core/tools/shell_tools.py 顶部有扁平导入
`from tool_result import ...`（tool_result.py 在 agent_core/ 目录下）。不注入
sys.path 时单独跑本文件必挂 ModuleNotFoundError；跟其他先导入 agent_core.main
的文件一起跑才碰巧通过（隐式顺序依赖，2026-12 排查 test_tool_parallelism 假绿
问题时发现）。
"""
import asyncio
from pathlib import Path

from agent_core.main import app  # noqa: F401  (sys.path 注入，见文件头说明)


def _ws_of(uid: str) -> Path:
    return Path.home() / ".desktop_agent" / "sessions" / uid / "ws"


def _expected_ws(uid: str, marker: str) -> str:
    # set_workspace 会 expanduser().resolve()（防符号链接逃逸，是正确行为）；
    # macOS 上 /var 是 /private/var 的符号链接，必须比对解析后的路径，
    # 否则拿未解析的 Path.home() 比字符串必挂。
    return str((_ws_of(uid) / marker).resolve())


async def _run_request(uid: str, marker: str):
    from agent_core.tools import file_tools, shell_tools

    ws = _ws_of(uid) / marker
    file_tools.set_workspace(ws)
    shell_tools.set_workspace(ws)
    file_tools.set_current_user(uid)
    shell_tools.set_current_user(uid)

    got_ws = await file_tools.get_workspace_path.ainvoke({})
    got_user = file_tools._current_user_ctx.get()
    shell_user = shell_tools._current_user_ctx.get()
    return str(got_ws), got_user, shell_user


def test_workspace_propagates_into_tool_thread():
    ws = asyncio.run(_run_request("alice", "REQ_A"))
    assert ws[0] == _expected_ws("alice", "REQ_A"), f"工作区未传播: {ws[0]}"


def test_concurrent_requests_isolated():
    """用两个独立 asyncio.Task 模拟两个并发请求（每个 Task 有独立 context 拷贝）。"""
    async def _main():
        t_alice = asyncio.create_task(_run_request("alice", "REQ_A"))
        t_bob = asyncio.create_task(_run_request("bob", "REQ_B"))
        return await t_alice, await t_bob

    r_alice, r_bob = asyncio.run(_main())
    assert r_alice[0] == _expected_ws("alice", "REQ_A"), r_alice
    assert r_alice[1] == "alice" and r_alice[2] == "alice", r_alice
    assert r_bob[0] == _expected_ws("bob", "REQ_B"), r_bob
    assert r_bob[1] == "bob" and r_bob[2] == "bob", r_bob
    assert r_alice != r_bob


def test_subagent_thread_inherits_context(tmp_path):
    """子代理跑在独立线程（_run_coro_in_thread）：必须继承调用方的 workspace / user。"""
    from agent_core.tools import file_tools

    async def _child():
        # 在子线程的新事件循环里读 ContextVar：修复前为默认值/None
        return str(file_tools.resolve_workspace()), file_tools._current_user_ctx.get()

    async def _parent():
        file_tools.set_workspace(tmp_path / "sub_ws")
        file_tools.set_current_user("alice")
        import importlib
        # 与生产运行期同模块实例（main 注入的是扁平 tools.*；按包导入的实例已在上方使用）
        try:
            import tools.subagents as _sa
        except Exception:
            import subagents as _sa
        return _sa._run_coro_in_thread(_child())

    ws, uid = asyncio.run(_parent())
    assert ws == str((tmp_path / "sub_ws").resolve())
    assert uid == "alice"
