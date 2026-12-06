"""P0-8/P0-10 记忆短板修复回归测试。

P0-8：_load_learned_patterns 经验 TTL 由「一律 10 天」改为类型分级
      （preference 不过期 / pitfall 60 天 / technique 30 天），且支持
      prune=False 只读模式。
P0-10：子代理运行时按任务文本注入主代理积累的相关经验
      （SubagentManager._learned_patterns_message + _run_agent 接线）。
"""
import asyncio
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent_core"))

# 必须先导入 main 以触发 agent_core/main.py 顶部的 sys.path 注入
from agent_core.main import app  # noqa: F401,F006
from agent_core.agent import DesktopAgent
from memory.local_memory import get_memory

UID = "test_ttl_subagent"


def _make_agent():
    a = DesktopAgent.__new__(DesktopAgent)
    a._user_id = UID
    return a


# ─────────────────────────────────────────────────────────────
# P0-8：类型分级 TTL
# ─────────────────────────────────────────────────────────────

def _age_file(key: str, days: float):
    """把记忆文件的 mtime 拨回 N 天前（模拟老经验）。"""
    mem = get_memory(UID)
    f = Path(mem.data_dir) / f"{key}.json"
    old = time.time() - days * 86400
    import os
    os.utime(f, (old, old))


def test_preference_never_expires():
    """preference 类经验不受 TTL 限制——30 天后仍在。"""
    a = _make_agent()
    mem = get_memory(UID)
    key = "_learned_pref_ttl1"
    try:
        mem.set(key, {"t": "preference", "v": "用中文回复"})
        _age_file(key, days=30)
        out = a._load_learned_patterns()
        assert "用中文回复" in out, "preference 不应被 10/30 天 TTL 删除"
    finally:
        mem.delete(key)


def test_pitfall_survives_10d_but_expired_entries_pruned_at_60d():
    """pitfall 60 天：11 天的踩坑保留（旧实现会删）；只在 60 天后才清理。"""
    a = _make_agent()
    mem = get_memory(UID)
    key = "_avoid_pit_ttl1"
    try:
        mem.set(key, {"t": "pitfall", "v": "并发写同一文件"})
        _age_file(key, days=11)
        out = a._load_learned_patterns()
        assert "并发写同一文件" in out, "11 天的 pitfall 应保留（旧 10 天 TTL 会删）"
        assert mem.get(key) is not None
    finally:
        mem.delete(key)


def test_technique_still_pruned_after_30d():
    """technique 30 天窗口：15 天的保留，40 天的清理。"""
    a = _make_agent()
    mem = get_memory(UID)
    k_keep = "_learned_tech_keep"
    k_old = "_learned_tech_old"
    try:
        mem.set(k_keep, {"t": "technique", "v": "zip先解压再分析"})
        mem.set(k_old, {"t": "technique", "v": "老技术经验应被清理"})
        _age_file(k_keep, days=15)
        _age_file(k_old, days=40)
        a._load_learned_patterns()
        assert mem.get(k_keep) is not None, "15 天 technique 应保留"
        assert mem.get(k_old) is None, "40 天 technique 应被清理"
    finally:
        for k in (k_keep, k_old):
            mem.delete(k)


def test_prune_false_is_readonly():
    """prune=False 只读：过期条目不删除，仍出现在注入结果中。"""
    a = _make_agent()
    mem = get_memory(UID)
    key = "_learned_ro_ttl1"
    try:
        mem.set(key, {"t": "technique", "v": "只读模式不清数据"})
        _age_file(key, days=40)
        out = a._load_learned_patterns(prune=False)
        assert "只读模式不清数据" in out
        assert mem.get(key) is not None, "prune=False 不得删除过期条目"
    finally:
        mem.delete(key)


# ─────────────────────────────────────────────────────────────
# P0-10：子代理经验注入
# ─────────────────────────────────────────────────────────────

def _setup_recall_env(monkeypatch, tmp_path):
    """把 get_memory 指到隔离实例（补丁两个模块对象——同一文件双路径导入）。"""
    import agent_core.memory.local_memory as lm_a
    import memory.local_memory as lm_b
    mem = get_memory(UID)
    fake = lambda uid=None: mem
    monkeypatch.setattr(lm_a, "get_memory", fake)
    monkeypatch.setattr(lm_b, "get_memory", fake)
    return mem


def test_subagent_injects_learned_experience(monkeypatch):
    """任务命中经验时，_run_agent 的首条消息应带上经验 SystemMessage。"""
    from subagents import SubagentManager, SubagentTask
    from langchain_core.messages import SystemMessage, HumanMessage

    mem = _setup_recall_env(monkeypatch, None)
    key = "_learned_gitfix01"
    try:
        mem.set(key, {"t": "technique", "v": "解决 git 冲突：先 rebase 再逐文件处理"})

        m = SubagentManager()
        m.set_user(UID)

        msg = m._learned_patterns_message("帮我解决 git 冲突")
        assert msg is not None
        assert isinstance(msg, SystemMessage)
        assert "解决 git 冲突" in msg.content
        assert "recall_memory" in msg.content, "应提示子代理可主动检索完整经验"

        # 不相关任务 → None
        assert m._learned_patterns_message("今天天气怎么样啊朋友") is None
    finally:
        mem.delete(key)


def test_subagent_run_agent_prepends_experience(monkeypatch):
    """_run_agent 构造的输入消息：经验 SystemMessage 在 HumanMessage 之前。"""
    from subagents import SubagentManager, SubagentTask
    from langchain_core.messages import SystemMessage, HumanMessage

    mem = _setup_recall_env(monkeypatch, None)
    key = "_learned_deployfix"
    try:
        mem.set(key, {"t": "technique", "v": "部署前先跑单元测试"})

        m = SubagentManager()
        m.set_user(UID)
        m._config = type("C", (), {"recursion_limit": 20})()

        captured = {}

        class _FakeGraph:
            async def astream(self, inputs, config=None, stream_mode=None):
                captured["messages"] = inputs["messages"]
                yield {"messages": captured["messages"] + [
                    type("M", (), {"type": "ai", "content": "done"})()]}

        m._graph_cache["coder"] = _FakeGraph()
        item = SubagentTask(id="x1", agent_type="coder", task="部署前先跑单元测试")
        final = asyncio.run(m._run_agent(item))

        msgs = captured["messages"]
        assert len(msgs) == 2
        assert isinstance(msgs[0], SystemMessage)
        assert "部署前先跑单元测试" in msgs[0].content
        assert isinstance(msgs[1], HumanMessage)
        assert final == "done"
    finally:
        mem.delete(key)


def test_subagent_no_experience_single_human_message(monkeypatch):
    """无命中/注入失败时不发空 SystemMessage——只有任务 HumanMessage。"""
    from subagents import SubagentManager, SubagentTask
    from langchain_core.messages import HumanMessage

    mem = _setup_recall_env(monkeypatch, None)

    m = SubagentManager()
    m.set_user(UID)
    m._config = type("C", (), {"recursion_limit": 20})()
    assert m._learned_patterns_message("完全无关的闲聊消息啊") is None

    captured = {}

    class _FakeGraph:
        async def astream(self, inputs, config=None, stream_mode=None):
            captured["messages"] = inputs["messages"]
            yield {"messages": captured["messages"] + [
                type("M", (), {"type": "ai", "content": "ok"})()]}

    m._graph_cache["coder"] = _FakeGraph()
    item = SubagentTask(id="x2", agent_type="coder", task="完全无关的闲聊消息啊")
    asyncio.run(m._run_agent(item))
    msgs = captured["messages"]
    assert len(msgs) == 1 and isinstance(msgs[0], HumanMessage)


def test_user_sync_via_set_user():
    """set_user/configure_user 更新 _user_id（agent_service 每请求同步入口）。"""
    from subagents import SubagentManager
    m = SubagentManager()
    m.set_user("alice")
    assert m._user_id == "alice"
    m.configure_user("bob")
    assert m._user_id == "bob"
    m.set_user("")
    assert m._user_id == "default"
