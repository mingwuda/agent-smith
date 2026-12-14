"""P0-1 回归：system prompt 字节稳定化（提示词缓存拆分）。

背景：日期块 + 学习经验/踩坑/Case 原先固化在 system prompt，且图缓存键带
(today, mem_version) —— 每写一条记忆或跨天就整图重建，provider prefix cache
（system prompt + 历史消息前缀）全部失效。

拆分后：静态提示建图时求值一次（字节稳定，缓存锚点）；易变块（日期+经验）
由 prompt callable 在每次 LLM 调用边界现算，作为第二个 SystemMessage 注入
（Anthropic 路径相邻 SystemMessage 会被 langchain 合并，静态块在前不影响前缀命中）。

均不依赖网络/真实 LLM。
"""
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent_core"))

from agent_core.main import app  # noqa: F401  触发 agent_core 的 sys.path 注入
from agent_core.agent import DesktopAgent
from agent_core.agent_init import AgentInitMixin, _make_volatile_prompt
from agent_core.config import AgentConfig
from langchain_core.messages import SystemMessage


def _make_agent() -> AgentInitMixin:
    """ponytail: 避开重型 __init__（建图/连 LLM），只装配提示组装所需属性。"""
    a = AgentInitMixin.__new__(AgentInitMixin)
    a._user_id = "default"
    a._current_workspace = ""
    a._agents_md_cache = ""
    a._agents_md_mtime = 0.0
    a._agents_md_path = ""
    a.config = AgentConfig()
    a.registry = type("R", (), {"generate_prompt_block": lambda self: ""})()
    return a


def test_static_prompt_is_byte_stable_and_date_free():
    """静态提示两次求值字节一致，且不含具体日期值（日期属易变块）。"""
    a = _make_agent()
    sp1 = a._build_system_prompt()
    time.sleep(1.1)  # 跨过秒级粒度，若夹带时间必变
    sp2 = a._build_system_prompt()
    assert sp1 == sp2, "静态提示必须字节稳定（provider prefix cache 的锚点）"
    import re
    assert not re.search(r"\d{4}-\d{2}-\d{2}", sp1), "静态提示不得内嵌具体日期"
    assert "## 当前日期与时间" not in sp1


def test_volatile_block_carries_date_and_patterns():
    """易变块每次现算：含当前日期；经验从长期记忆读取。"""
    a = _make_agent()
    vb = a._volatile_prompt_block(datetime.now().astimezone())
    import re
    assert re.search(r"\d{4}-\d{2}-\d{2}", vb), "易变块必须携带当前日期"
    assert "## 当前日期与时间" in vb


def test_prompt_callable_orders_static_then_volatile():
    """prompt callable 返回 [静态, 易变, ...state]；静态在前保证缓存前缀可命中。"""
    a = _make_agent()
    a._static_prompt = a._build_system_prompt()
    fn = _make_volatile_prompt(a)
    msgs = fn({"messages": []})
    assert len(msgs) == 2
    assert all(isinstance(m, SystemMessage) for m in msgs)
    assert msgs[0].content == a._static_prompt, "静态块必须在最前"
    import re
    assert re.search(r"\d{4}-\d{2}-\d{2}", msgs[1].content), "易变块必须紧随其后"


def test_graph_cache_survives_memory_write_and_purges_legacy_keys():
    """图缓存键退回 (user_id, scene)：重复取图不重建（模拟记忆写入/跨天）；

    旧版四元组键残留要被清掉（其他用户的图不动）。"""
    a = DesktopAgent.__new__(DesktopAgent)
    a._user_id = "default"
    a._graphs = {}
    builds = {"n": 0}

    def _fake_create(model_override="", provider_override="", scene=""):
        builds["n"] += 1
        return object()

    a._create_graph = _fake_create

    g1 = a._get_graph(scene="")
    assert a._get_graph(scene="") is g1 and builds["n"] == 1, "同键必须复用（记忆写入/跨天不再重建）"
    assert a._get_graph(scene="coding") is not g1 and builds["n"] == 2, "不同场景各自建图"

    # 旧版四元组键（热升级残留）应被清理；其他用户的不受影响
    a._graphs[("default", "", "2026-12-13", 42)] = object()
    a._graphs[("someone", "", "2026-12-13", 1)] = object()
    a._get_graph(scene="")
    assert ("default", "", "2026-12-13", 42) not in a._graphs, "同用户旧键必须清除"
    assert ("someone", "", "2026-12-13", 1) in a._graphs, "其他用户的图不得误删"
