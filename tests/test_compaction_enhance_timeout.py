# -*- coding: utf-8 -*-
"""压缩摘要增强（_llm_enhance_summary）硬超时的回归测试。

背景（线上实测）：该函数直接 `await llm.ainvoke(...)`，而 `_build_llm` 带
`timeout=api_timeout_seconds(120)` + `max_retries=api_max_retries(3)`，即 openai SDK
自身会串行重试 4 次 → 单次调用最坏挂 480s。远程 4 次「模型响应超时（390 秒内无响应）」
（实测 480.7 / 483.3 / 483.4 / 483.6s）全部是这条路：480s 内图零事件、外层看门狗看不见
（它跑在消费端，心跳协程拿不到执行机会），结束时旧账瞬间把整轮判死（final_len=0）。

修复后：`asyncio.wait_for(_COMPACTION_ENHANCE_TIMEOUT)` 取消整个 ainvoke（含 SDK
内部重试），超时即回退规则摘要——压缩主流程照常跑完，不再拖死整轮。
"""
import asyncio
import time
from types import SimpleNamespace

import pytest

from agent_core.main import app  # noqa: F401  (sys.path 注入，与其他测试一致)

from agent_core import agent_run
from agent_core.agent_run import AgentRunMixin, _COMPACTION_ENHANCE_TIMEOUT


class _Agent(AgentRunMixin):
    """只替换 _build_llm 的最小可用实例：本测试只触及 _llm_enhance_summary。"""

    def __init__(self, llm, calls=None):
        self._llm = llm
        self._calls = calls if calls is not None else []

    def _build_llm(self, model_override: str = "", provider_override: str = "", reasoning_effort: str = ""):
        self._calls.append((model_override, provider_override, reasoning_effort))
        return self._llm


def test_timeout_constant_below_outer_watchdog():
    """硬超时必须显著小于外层空闲看门狗阈值，否则压缩一结束就仍会被旧账判死。"""
    from agent_core.agent_helpers import resolve_outer_idle_timeout

    outer = resolve_outer_idle_timeout(
        SimpleNamespace(llm_timeout_seconds=0.0, llm_idle_timeout_seconds=120.0, llm_idle_max_retries=2)
    )
    assert 0 < _COMPACTION_ENHANCE_TIMEOUT <= 120
    assert _COMPACTION_ENHANCE_TIMEOUT * 2 < outer, (
        f"增强上限 {_COMPACTION_ENHANCE_TIMEOUT}s 相对外层阈值 {outer}s 余量不足"
    )
    # 也必须小于前端空闲接管阈值（120s），否则前端会先断开
    assert _COMPACTION_ENHANCE_TIMEOUT < 120


def test_hung_enhance_falls_back_within_timeout(monkeypatch):
    """模型永不返回 → 在超时附近返回空串（回退规则摘要），不阻塞几百秒。"""
    monkeypatch.setattr(agent_run, "_COMPACTION_ENHANCE_TIMEOUT", 0.3)

    class _HangingLLM:
        async def ainvoke(self, messages, **kwargs):
            await asyncio.sleep(3600)  # 模拟 SDK 内部 4×120s 串行重试

    started = time.time()
    out = asyncio.run(_Agent(_HangingLLM())._llm_enhance_summary("规则摘要"))
    elapsed = time.time() - started

    assert out == ""
    assert elapsed < 0.3 + 2, f"应在超时附近放弃，实际 {elapsed:.1f}s"
    assert elapsed >= 0.3 * 0.8


def test_fast_enhance_passes_through():
    """正常快速返回的增强结果不能被超时机制误伤。"""

    class _FastLLM:
        async def ainvoke(self, messages, **kwargs):
            return SimpleNamespace(content="## 主要请求与意图\n- 保持原样")

    out = asyncio.run(_Agent(_FastLLM())._llm_enhance_summary("规则摘要"))
    assert out == "## 主要请求与意图\n- 保持原样"


def test_empty_summary_skips_llm():
    """空摘要不应发起任何调用（省掉一次必然失败的请求）。"""

    class _ExplodingLLM:
        async def ainvoke(self, messages, **kwargs):
            raise AssertionError("空摘要不应调用模型")

    assert asyncio.run(_Agent(_ExplodingLLM())._llm_enhance_summary("   ")) == ""


def test_effort_passes_to_summary_llm():
    """请求级思考档位也必须覆盖压缩摘要这次模型调用。"""
    class _FastLLM:
        async def ainvoke(self, messages, **kwargs):
            return SimpleNamespace(content="ok")

    calls = []
    asyncio.run(_Agent(_FastLLM(), calls)._llm_enhance_summary("规则摘要", "m", "p", "high"))
    assert calls == [("m", "p", "high")]
