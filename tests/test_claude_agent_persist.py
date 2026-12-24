"""回归测试：请求级 agent=claude 必须写回会话绑定（session_store.set_agent）。

背景（2026-12-07）：/run/stream 的 claude 分支此前只用请求级 req.agent
分流，不落库——刷新/重开页面后前端选择器从会话绑定恢复，用户选的 claude 静默
丢回 desktop-agent。修复：分支确定后调用 session_store.set_agent(uid, sid, "claude")。

claude 非流式分支已删除（steps 落库/断连兜底只在流式路径，/run 的 claude 分支
曾丢 steps 导致刷新后轨迹回放不出来），claude 只保留流式一条路。

本测试是源码级哨兵（同 test_stream_run_is_error_init.py 模式）：
断言流式 claude 分支存在 set_agent 写回调用。谁删掉写回，CI 立刻红。

运行：python -m pytest tests/test_claude_agent_persist.py -q
"""
import inspect
from pathlib import Path

from agent_core.main import app  # noqa: F401  触发 sys.path 注入
from agent_core.api.routes import agent as agent_route


def _route_source() -> str:
    return inspect.getsource(agent_route)


def test_cli_stream_branch_persists_agent():
    src = _route_source()
    # 流式分支：CLI agent（claude/codex）分流判断与写回调用必须成对出现
    assert "CLI_AGENTS" in src, "CLI agent 白名单缺失"
    assert "if cli in CLI_AGENTS:" in src, (
        "claude/codex 分流判断缺失"
    )
    assert 'session_store.set_agent(uid, session_id, req.agent)' in src, (
        "CLI 分支缺少 set_agent 写回——刷新页面后用户选择会丢回 desktop-agent"
    )


def test_run_route_has_no_cli_branch():
    """CLI agent 只保留流式一条路：/run 遇到 claude/codex 会话应明确拒绝而非跑纯文本路径。"""
    src = _route_source()
    run_fn = next(f for f in [agent_route.run_agent] if f.__name__ == "run_agent")
    body = inspect.getsource(run_fn)
    assert "CLI_AGENTS" in body, "run_agent 应显式拒绝 CLI agent 会话（否则静默走错分支）"
    assert "claude_agent.run(" not in src, "非流式 claude 调用应已删除"
    assert "codex_agent.run(" not in src, "非流式 codex 调用应已删除"


def test_set_agent_normalizes_empty():
    """set_agent 空值应归一为 desktop-agent（与 _row_to_session 的空值语义一致）。"""
    import session_store
    src = inspect.getsource(session_store.set_agent)
    assert '"desktop-agent"' in src, "set_agent 应把空 agent 归一为 desktop-agent"
