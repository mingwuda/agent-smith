"""记忆层改进回归测试"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent_core"))

from agent_core.memory.local_memory import LocalMemory  # noqa: E402
from memory.local_memory import get_memory  # noqa: E402
from tools.memory_tools import remember  # noqa: E402


def _tmp_dir(tmp_path):
    d = tmp_path / "mem"
    d.mkdir()
    return d


# ── 2. preference TTL ───────────────────────────────────────

def test_preference_entry_is_never_purged(tmp_path):
    """preference 类型记忆即使过去很久也不得被 10 天 TTL 真删。"""
    from agent_core.agent_init import AgentInitMixin

    d = _tmp_dir(tmp_path)
    mem = LocalMemory(d)
    key = "_learned_pref_persist"
    mem.set(key, {"t": "preference", "v": "用中文回复"})

    agent = AgentInitMixin.__new__(AgentInitMixin)
    agent._user_id = "test_ttl_uid"
    # _load_learned_patterns 内部是局部 import，patch 源模块
    import memory.local_memory as mlm

    orig_mem, orig_dir = mlm.get_memory, mlm.user_manager.memory_dir
    mlm.get_memory = lambda uid: mem
    mlm.user_manager.memory_dir = lambda uid: d
    # 把文件 mtime 推到 11 天前
    import os

    old = time.time() - 11 * 24 * 3600
    os.utime(d / f"{key}.json", (old, old))
    try:
        out = agent._load_learned_patterns()
        assert "用中文回复" not in out, "过期 preference 应退出注入位"
        assert mem.get(key) is not None, "preference 不应从存储中清除"
    finally:
        mlm.get_memory, mlm.user_manager.memory_dir = orig_mem, orig_dir


def test_technique_entry_still_expires(tmp_path):
    """technique 仍按原规则清理，防止回归。"""
    from agent_core.agent_init import AgentInitMixin

    d = _tmp_dir(tmp_path)
    mem = LocalMemory(d)
    key = "_learned_tech_old"
    mem.set(key, {"t": "technique", "v": "一次性技巧"})
    agent = AgentInitMixin.__new__(AgentInitMixin)
    agent._user_id = "test_ttl_uid2"
    import memory.local_memory as mlm

    orig_mem, orig_dir = mlm.get_memory, mlm.user_manager.memory_dir
    mlm.get_memory = lambda uid: mem
    mlm.user_manager.memory_dir = lambda uid: d
    import os

    old = time.time() - 11 * 24 * 3600
    os.utime(d / f"{key}.json", (old, old))
    try:
        agent._load_learned_patterns()
        assert mem.get(key) is None, "technique 超过 10 天应被清理"
    finally:
        mlm.get_memory, mlm.user_manager.memory_dir = orig_mem, orig_dir


