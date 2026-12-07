"""回归测试：claude 会话的工作目录解析（_resolve_workdir）。

背景（2026-12-07）：claude 分支此前用
  sess.get("workspace", "") or ""
取工作目录——会话没设 workspace 且没绑项目时返回空串，claude 子进程
cwd= 继承服务端 cwd（/opt/desktop-agent 安装目录），而不是用户的
默认工作区；且完全没走 desktop-agent 分支的「项目目录优先」解析。

修复后优先级与 desktop-agent 分支（_apply_session_workspace / 方案B）一致：
  1. 前端实时传入的 project_id 对应项目目录
  2. 会话关联项目的 directory_path
  3. 会话自身 workspace 兜底
  4. 都没有 → 用户默认工作区（WORKSPACE_BASE/<uid>），绝不返回空串

运行：python -m pytest tests/test_claude_workdir.py -q
"""
import pytest

from agent_core.main import app  # noqa: F401  触发 sys.path 注入 + 测试 HOME 隔离
from agent_core.api.routes import agent as agent_route
from agent_core import session_store


@pytest.fixture()
def uid(tmp_path, monkeypatch):
    """隔离的用户：临时 HOME 已由 conftest 重定向，直接造一个测试用户。"""
    from agent_core import user_manager
    name = "wdtest_user"
    ws = user_manager.user_workspace(name)  # 确保 WORKSPACE_BASE/<name> 存在
    monkeypatch.setattr(user_manager, "user_workspace", lambda u: str(ws))
    return name


def test_defaults_to_user_workspace_not_empty(uid):
    """无项目、无会话 workspace → 用户默认工作区，绝不返回空串（空串会让
    claude 子进程继承服务端安装目录 cwd）。"""
    session_store.create_session(uid, session_id="s_plain")
    got = agent_route._resolve_workdir(uid, "s_plain")
    assert got and got != ""
    assert got.endswith("/wdtest_user"), got


def test_session_workspace_fallback(uid):
    """会话级 workspace 生效（无项目时）。"""
    session_store.create_session(uid, session_id="s_ws")
    ws_dir = str(uid + "-ws-dir")
    assert session_store.set_session_workspace(uid, "s_ws", ws_dir)
    assert agent_route._resolve_workdir(uid, "s_ws") == ws_dir


def test_project_directory_beats_session_workspace(uid):
    """绑定了项目（带 directory_path）→ 项目目录优先于会话级 workspace（方案B）。"""
    proj = session_store.create_project(uid, "wd-proj", "/tmp/wdtest-proj-dir")
    session_store.create_session(uid, session_id="s_proj")
    session_store.set_session_project(uid, "s_proj", proj["id"])
    session_store.set_session_workspace(uid, "s_proj", "/tmp/should-lose")
    assert agent_route._resolve_workdir(uid, "s_proj") == "/tmp/wdtest-proj-dir"


def test_request_project_id_wins_immediately(uid):
    """前端实时传 project_id → 立即生效，不等会话表同步（与 desktop-agent
    分支 _apply_session_workspace 第 1 优先级对齐）。"""
    proj = session_store.create_project(uid, "wd-live", "/tmp/wdtest-live-dir")
    session_store.create_session(uid, session_id="s_live")
    # 会话还没绑项目、也没设 workspace
    assert agent_route._resolve_workdir(uid, "s_live", project_id=proj["id"]) \
        == "/tmp/wdtest-live-dir"


def test_route_passes_project_id_to_resolve():
    """源码哨兵：流式 claude 分支必须把 req.project_id 传给 _resolve_workdir，
    谁删掉前端实时项目目录，CI 立刻红。"""
    import inspect
    src = inspect.getsource(agent_route)
    assert "_resolve_workdir(uid, session_id, req.project_id)" in src
