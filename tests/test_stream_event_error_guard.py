"""`_stream_event_error` 不能被空字符串静默丢弃（源码级守卫）。

线上故障（2026-12-07）：内层空闲超时抛的是**无参** `asyncio.TimeoutError()`，
`str()` 结果是 `''`；生产端原样塞进 `{"_stream_event_error": ''}`，消费端用
`if event.get("_stream_event_error"):` 判真 → 空串判假 → 整条错误落到「未知事件，跳过」
分支被丢掉 → 本轮既没报错也没正文，前端在 [DONE] 处兜底显示
「任务已结束，但后端没有返回最终回答。」（日志实证：keys=['_stream_event_error'] +
final_len=0，且没有出现「模型事件流超时中断」）。

修法：生产端空消息回退异常类型名；消费端判「键是否存在」而不是真假。
"""
import asyncio
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "agent_core" / "agent_run.py").read_text(encoding="utf-8")


def test_producer_keeps_type_name_when_message_empty():
    # 空消息必须以类型名兜底，否则下游无法区分「超时」与「其他异常」
    assert "str(exc) or type(exc).__name__" in SRC


def test_consumer_tests_key_presence_not_truthiness():
    assert 'if "_stream_event_error" in event:' in SRC
    assert 'if event.get("_stream_event_error"):' not in SRC


def test_empty_timeout_message_would_have_been_dropped():
    """把故障机理固化成断言：空串在这里是唯一的触发条件。"""
    exc = asyncio.TimeoutError()
    assert str(exc) == ""                      # 空消息 → 旧写法判假
    assert not bool({"_stream_event_error": str(exc)}.get("_stream_event_error"))
    msg = str(exc) or type(exc).__name__       # 修好后的消息
    assert msg == "TimeoutError"
    # 消费端据此能识别为超时，给出可读提示
    assert ("TimeoutError" in msg) or ("timed out" in msg.lower())
