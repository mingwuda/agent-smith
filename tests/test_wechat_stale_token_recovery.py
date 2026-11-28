"""回归测试（2026-11-25 事故）：prepare failed 是 token 失效，不是限流。

事故链（10:14→13:05）：用户 10:11 发消息，agent 处理 9 分钟（31 步），
10:23 最终回复时 token 已失效 + 下行配额耗尽 → prepare failed。旧代码把
ret=-2 一律当限流：把冷却推到 900s，最终回复用旧 token 重试 15 次跨 2.5h
全部失败，13:05 放弃，用户永久收不到回复。

修复：
1. _classify_send_failure 按 errmsg 区分 session（token 失效）/ rate（限流）；
2. token 失效不刷新限流冷却窗口（避免所有消息静默）；
3. 用户下次发消息带来新 token 时，补发该用户积压的失败回复。
"""
import sys
import asyncio
from collections import deque
from pathlib import Path
from unittest.mock import AsyncMock, Mock

_HERE = Path(__file__).resolve().parent.parent
_AGENT_CORE = _HERE / "agent_core"
for _p in (str(_AGENT_CORE), str(_HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import agent_core.wechat_bot as wb
import agent_core.wechat_send as ws
from agent_core.wechat_bot import WeChatBot
from agent_core.wechat_send import _classify_send_failure


def _stale_resp():
    return {"ret": -1, "detail": {"ret": -2, "message_id": "",
                                  "detail": {"ret": -2, "errmsg": "prepare failed"}}}


def test_classify_prepare_failed_is_session_not_rate():
    """prepare failed / session timeout → session；frequency limit exceeded → rate。"""
    assert _classify_send_failure({"ret": -2, "detail": {"errmsg": "prepare failed"}}) == "session"
    assert _classify_send_failure({"ret": -2, "detail": {"errmsg": "session timeout"}}) == "session"
    assert _classify_send_failure({"ret": -2, "detail": {"errmsg": "unknown error"}}) == "session"
    assert _classify_send_failure({"ret": -2, "detail": {"errmsg": "frequency limit exceeded"}}) == "rate"
    # 真限流措辞大小写不敏感
    assert _classify_send_failure({"ret": -2, "detail": {"errmsg": "Rate Limited"}}) == "rate"
    # 非 -2 错误不误判
    assert _classify_send_failure({"ret": -1, "detail": {"errmsg": "prepare failed"}}) == "other"


def test_send_message_stale_token_does_not_escalate_cooldown(monkeypatch):
    """token 失效不刷新限流冷却窗口（旧代码在这里把窗口推到 900s，导致全局静默）。"""
    from types import SimpleNamespace

    clock_t = [1000.0]
    monkeypatch.setattr(ws.time, "time", lambda: clock_t[0])

    bot = object.__new__(WeChatBot)
    bot.bot_base_url = "http://fake"
    bot._auth_headers = lambda: {}
    bot._rate_limited_until = 0.0
    bot._rate_limit_strikes = 0
    bot._parse_sendmessage_response = Mock(return_value={
        "ret": -2, "message_id": "", "detail": {"errmsg": "prepare failed"}})

    fake_client = AsyncMock()
    fake_client.post.return_value = SimpleNamespace(status_code=200, text="{}")
    fake_client.__aenter__.return_value = fake_client
    fake_client.__aexit__.return_value = False
    monkeypatch.setattr(ws.httpx, "AsyncClient", Mock(return_value=fake_client))

    for _ in range(5):
        resp = asyncio.run(bot.send_message("u1", "tok", "hi", max_retries=0))
        assert resp.get("ret") == -1

    # 关键断言：token 失效不进入限流冷却，step 消息不会被连带静默
    assert bot._rate_limit_strikes == 0
    assert bot._rate_limited_until == 0.0


def test_flush_retry_on_new_token_delivers_backlog(monkeypatch):
    """用户新 token 到达时，用它补发积压的失败回复（10:23 那条能送达）。"""
    clock_t = [1000.0]
    monkeypatch.setattr(ws.time, "time", lambda: clock_t[0])

    bot = object.__new__(WeChatBot)
    bot.user_id = "test"
    bot._retry_queue = None  # 用 deque 覆盖
    from collections import deque
    bot._retry_queue = deque([
        {"to": "u1", "token": "OLD_TOKEN", "text": "10:23 的最终回复", "attempts": 5, "next": 0.0},
        {"to": "other", "token": "t2", "text": "别人的回复", "attempts": 0, "next": 0.0},
    ])
    bot._persist_retry_queue = Mock()
    bot._throttle_send = AsyncMock()
    bot._rate_limit_send = AsyncMock()

    sent = []

    async def fake_send(to, token, text, max_retries=0):
        sent.append((to, token, text))
        return {"ret": 0, "message_id": "m-new"}

    bot.send_message = fake_send

    asyncio.run(bot._flush_retry_on_new_token("u1", "NEW_TOKEN"))

    # 用新 token 补发积压回复
    assert len(sent) == 1
    assert sent[0] == ("u1", "NEW_TOKEN", "10:23 的最终回复")
    # 该用户队列项清空，其他用户不受影响
    assert len(bot._retry_queue) == 1
    assert bot._retry_queue[0]["to"] == "other"
    bot._persist_retry_queue.assert_called()


def test_flush_retry_batched_oldest_first(monkeypatch):
    """积压多条：每次入站只补发最旧的 2 条，其余留在队列等下次入站（防 burst 雪球）。

    2026-11-27 修复：原实现一次性全量补发，与"新消息自身的 step + 最终回复"
    叠加成 burst → 触发真限流 → 新回复也入队 → 积压越滚越大。
    """
    clock_t = [1000.0]
    monkeypatch.setattr(ws.time, "time", lambda: clock_t[0])

    bot = object.__new__(WeChatBot)
    bot.user_id = "test"
    items = [
        {"to": "u1", "token": "OLD", "text": f"积压回复{i}", "attempts": 1, "next": 1000.0 + i}
        for i in range(5)
    ]
    bot._retry_queue = deque(items)
    bot._persist_retry_queue = Mock()
    bot._throttle_send = AsyncMock()
    bot._rate_limit_send = AsyncMock()
    sent = []

    async def fake_send(to, token, text, max_retries=0):
        sent.append(text)
        return {"ret": 0, "message_id": "m"}

    bot.send_message = fake_send

    asyncio.run(bot._flush_retry_on_new_token("u1", "NEW"))

    # 只补发一批（2 条），且是最旧的两条（next 最小）
    assert len(sent) == 2
    assert sent == ["积压回复0", "积压回复1"]
    # 剩余 3 条留在队列，等下次入站消息
    assert len(bot._retry_queue) == 3
    assert [i["text"] for i in bot._retry_queue] == ["积压回复2", "积压回复3", "积压回复4"]


def test_flush_retry_uses_rate_limit_discipline(monkeypatch):
    """补发必须走完整发送纪律（节流 + 滑动窗口限速），与正常发送同速。"""
    clock_t = [1000.0]
    monkeypatch.setattr(ws.time, "time", lambda: clock_t[0])

    bot = object.__new__(WeChatBot)
    bot.user_id = "test"
    bot._retry_queue = deque([
        {"to": "u1", "token": "OLD", "text": "回复", "attempts": 0, "next": 0.0},
    ])
    bot._persist_retry_queue = Mock()
    bot._throttle_send = AsyncMock()
    bot._rate_limit_send = AsyncMock()
    bot.send_message = AsyncMock(return_value={"ret": 0, "message_id": "m"})

    asyncio.run(bot._flush_retry_on_new_token("u1", "NEW"))

    bot._throttle_send.assert_awaited()
    bot._rate_limit_send.assert_awaited()


def test_flush_retry_on_new_token_keeps_item_on_stale_failure(monkeypatch):
    """换新 token 仍失败：放回队列、重置 attempts，等待下一次新 token 机会。"""
    clock_t = [1000.0]
    monkeypatch.setattr(ws.time, "time", lambda: clock_t[0])

    from collections import deque
    bot = object.__new__(WeChatBot)
    bot.user_id = "test"
    bot._retry_queue = deque([
        {"to": "u1", "token": "OLD", "text": "回复", "attempts": 14, "next": 0.0},
    ])
    bot._persist_retry_queue = Mock()
    bot._throttle_send = AsyncMock()
    bot.send_message = AsyncMock(return_value=_stale_resp())

    asyncio.run(bot._flush_retry_on_new_token("u1", "NEW"))

    assert len(bot._retry_queue) == 1
    item = bot._retry_queue[0]
    assert item["token"] == "NEW"       # token 更新为最新
    assert item["attempts"] == 0        # 计数重置，不再 15 轮放弃
    assert item["next"] == 1030.0       # 低频兜底
def test_handed_off_item_not_written_back_by_retry_loop(monkeypatch):
    """并发边界：新 token 接管期间，_retry_loop 的旧快照写回不得复活该项。"""
    clock = _FakeClockForTest(1000.0)
    monkeypatch.setattr(ws.time, "time", clock.now)

    async def fake_sleep(delay):
        clock.advance(delay)

    monkeypatch.setattr(wb.asyncio, "sleep", fake_sleep)

    from collections import deque
    bot = object.__new__(WeChatBot)
    bot.user_id = "test"
    item = {"to": "u1", "token": "OLD", "text": "积压回复", "attempts": 3, "next": 0.0}
    bot._retry_queue = deque([item])
    bot._retry_task = None
    bot._rate_limited_until = 0.0
    bot._throttle_send = AsyncMock()
    bot._persist_retry_queue = Mock()

    # 模拟 _retry_loop 已遍历快照并正在 await send_message 时，
    # 新 token 路径把该项接管走（打上 _handed_off 并移出队列）
    async def fake_send(to, token, text, max_retries=0):
        item["_handed_off"] = True
        bot._retry_queue.clear()
        return _stale_resp()  # _retry_loop 拿到失败，原本会把 item 塞回 still

    bot.send_message = fake_send
    asyncio.run(bot._retry_loop())

    # 关键：被接管的项不应被 _retry_loop 写回队列（否则重复补发）
    assert len(bot._retry_queue) == 0


class _FakeClockForTest:
    def __init__(self, t):
        self.t = t

    def now(self):
        return self.t

    def advance(self, dt):
        self.t += dt
