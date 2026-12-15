"""P0/P1 回归测试：条数硬上限必须真正压缩，不能再出现「71 -> 71」空转。

背景（2026-12-14 实测）：agent_run 在 len(messages) > 50 时调用 compact_messages_report，
但后者入口只按 token 判阈值，未超阈值就原样返回 → 日志「压缩 71 -> 71 messages」，
上下文永远停在高位并逐轮叠加，最终单轮输出暴涨、耗时从 81s 恶化到 310s。

本测试锁定契约：token 远低于阈值但条数超硬上限时，压缩必须真的减少条数。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from agent_core.main import app  # noqa: F401  触发 sys.path 注入
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from agent_core.context_manager import (
    HARD_MESSAGE_LIMIT,
    compact_messages_report,
    estimate_messages_tokens,
    should_compact,
)

MODEL = "deepseek-chat"


def _short_turns(n_turns: int) -> list:
    """构造 n 轮超短消息：token 很小，但条数超硬上限。"""
    msgs = [SystemMessage(content="sys")]
    for i in range(n_turns):
        msgs.append(HumanMessage(content=f"q{i}"))
        msgs.append(AIMessage(content=f"a{i}"))
    return msgs


def test_hard_limit_actually_compacts():
    """条数超硬上限 + token 未超阈值 → 必须真压缩（回归 71 -> 71 空转）。"""
    msgs = _short_turns(40)
    assert len(msgs) > HARD_MESSAGE_LIMIT
    # 前提校验：token 确实远低于压缩阈值，这不是靠 token 触发的
    assert not should_compact(msgs, MODEL, 0), "构造的用例 token 必须低于阈值"

    out, report = compact_messages_report(msgs, MODEL, 0)

    assert len(out) < len(msgs), f"压缩空转：{len(msgs)} -> {len(out)} messages"
    assert len(out) <= HARD_MESSAGE_LIMIT + 5, f"压缩后仍超硬上限：{len(out)}"
    assert report is not None, "真压缩必须产出报告（调用方据此发 SSE）"
    assert report.before_count == len(msgs)
    assert report.after_count == len(out)
    assert report.shadowed_count > 0, "必须真的合并了消息进摘要"


def test_below_hard_limit_still_skips():
    """未超硬上限且 token 未超阈值 → 仍然不压缩（不能把短对话也压掉）。"""
    msgs = _short_turns(5)  # 11 条，远低于 50
    out, report = compact_messages_report(msgs, MODEL, 0)
    assert out is msgs or out == msgs, "短对话不应被压缩"
    assert report is None


def test_system_message_preserved_after_hard_limit_compaction():
    """硬上限压缩同样必须保住 system 消息（P0 不变量）。"""
    msgs = _short_turns(40)
    out, _ = compact_messages_report(msgs, MODEL, 0)
    assert any(isinstance(m, SystemMessage) for m in out), "system 消息被压缩掉了"


def test_hard_limit_compaction_is_reentrant():
    """连续多次压缩必须单调收敛，不能反弹回超限状态。"""
    msgs = _short_turns(40)
    sizes = []
    cur = msgs
    for _ in range(3):
        cur, _ = compact_messages_report(cur, MODEL, 0)
        sizes.append(len(cur))
    assert sizes[-1] <= HARD_MESSAGE_LIMIT, f"多次压缩后仍超硬上限：{sizes}"
    assert sizes == sorted(sizes, reverse=True), f"条数未单调下降：{sizes}"


if __name__ == "__main__":
    test_hard_limit_actually_compacts()
    test_below_hard_limit_still_skips()
    test_system_message_preserved_after_hard_limit_compaction()
    test_hard_limit_compaction_is_reentrant()
    print("✅ 全部断言通过")
