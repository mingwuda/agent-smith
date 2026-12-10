"""回归测试：同会话并发护栏（busy-guard）——一个会话同时只允许一个 run。

背景（线上事故 2026-12-08，会话 b237d636）：任务①跑 OCR+LLM 重试时，任务②「继续」
并发打到同一会话，两个 provider 混跑、history 交错、tool 工作区互相踩踏，最终任务①
超时中断。修复：/run 与 /run/stream 在开新 run 前检查 _live_run_tasks，忙时把消息
转入 inbox turn 桶并返回 409；当前回合结束后由 driver finally claim，消息不丢。

守护三点：
1. 会话空闲 → 正常放行（不写桶、不 409）；
2. 会话有活跃 run → 409 + turn 桶收到消息 + 用户消息未落库；
3. run 已结束（task.done()）→ 放行。
"""
import asyncio
import os
import sys
import time
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "agent_core"))

from inbox import get_inbox_manager  # noqa: E402


def _fake_request():
    return SimpleNamespace(headers={}, client=SimpleNamespace(host="127.0.0.1"))


@pytest.fixture()
def guard_env(monkeypatch):
    """导入路由模块并替换会话/用户解析，隔离 _live_run_tasks。"""
    from api.routes import agent as agent_routes

    monkeypatch.setattr(agent_routes, "_resolve_user", lambda request: "u1")
    monkeypatch.setattr(
        agent_routes.session_store,
        "get_session",
        lambda uid, sid: {"id": sid, "uid": uid},
    )
    saved = dict(agent_routes._live_run_tasks)
    yield agent_routes
    agent_routes._live_run_tasks.clear()
    agent_routes._live_run_tasks.update(saved)


def _busy_task(loop):
    async def _body():
        await asyncio.sleep(60)
    return loop.create_task(_body())


def _req():
    return SimpleNamespace(message="继续", thread_id="s1", agent="", attachments=[],
                           project_id="", provider="", model="")


def _drain(uid, sid):
    inbox = get_inbox_manager().get(uid, sid)
    return inbox.claim_next_step(), inbox.claim_next_turn()


def test_passes_when_idle(guard_env):
    agent_routes = guard_env
    get_inbox_manager().mark_run_active("u1", "s1", False)
    # 空闲：不抛 409 即通过（后续 add_message 等在真实路由里继续，这里只测护栏）
    assert agent_routes._reject_if_session_busy("u1", "s1", "继续") is None
    _, turn = _drain("u1", "s1")
    assert turn == [], "空闲时不得写入 turn 桶"


def test_rejects_with_409_and_queues_when_busy(guard_env):
    agent_routes = guard_env
    loop = asyncio.new_event_loop()
    try:
        task = _busy_task(loop)
        agent_routes._live_run_tasks["u1:s1"] = task
        with pytest.raises(Exception) as ei:
            loop.run_until_complete(
                asyncio.ensure_future(agent_routes._reject_if_session_busy("u1", "s1", "继续")))
        assert getattr(ei.value, "status_code", None) == 409, "忙时应返回 409"
        _, turn = _drain("u1", "s1")
        assert [m["content"] for m in turn] == ["继续"], "消息必须转入 turn 桶（不丢）"
    finally:
        task.cancel()
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.close()


def test_passes_when_previous_run_done(guard_env):
    agent_routes = guard_env

    async def _main():
        task = asyncio.create_task(asyncio.sleep(0))
        await task  # task.done() 变为 True
        agent_routes._live_run_tasks["u1:s1"] = task
        # 护栏是同步函数（不抛 409 即返回 None）
        assert agent_routes._reject_if_session_busy("u1", "s1", "继续") is None

    asyncio.run(_main())
    _, turn = _drain("u1", "s1")
    assert turn == [], "上一 run 已结束时应放行"
