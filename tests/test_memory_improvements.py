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


# ── 3. graph 缓存按 user 分键 ───────────────────────────────

def test_graph_cache_is_user_scoped():
    """_get_graph 必须按 user 分键，且 set_user 后取到对应用户的 prompt。"""
    from agent_core.agent_run import AgentRunMixin

    a = AgentRunMixin.__new__(AgentRunMixin)
    a._graphs = {}
    a._user_id = "u1"
    created = []

    def fake_create(model_override="", provider_override="", scene=""):
        created.append((a._user_id, scene))
        return {"user": a._user_id, "scene": scene}

    a._create_graph = fake_create
    g1 = a._get_graph()
    a._user_id = "u2"
    g2 = a._get_graph()
    assert g1["user"] == "u1" and g2["user"] == "u2", "graph 必须按用户隔离"
    # 切回 u1 命中缓存，不重建
    a._user_id = "u1"
    g1b = a._get_graph()
    assert g1b is g1
    assert len(created) == 2, f"切回原用户应命中缓存，实际重建 {len(created)} 次"


