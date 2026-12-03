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


# ── 1. FTS 跨实例新鲜度 ─────────────────────────────────────

def test_fts_sees_other_instance_writes(tmp_path):
    d = _tmp_dir(tmp_path)
    m1 = LocalMemory(d)
    m2 = LocalMemory(d)
    m2.set("k2", "postgres 索引优化")
    assert "k2:" in m1.search("postgres")


def test_fts_sees_external_file_writes(tmp_path):
    d = _tmp_dir(tmp_path)
    m = LocalMemory(d)
    m.search("warmup")  # 触发建索引
    import json

    (d / "k3.json").write_text(
        json.dumps({"__value__": "webpack 缓存失效", "__created_at__": time.time(),
                    "__updated_at__": time.time(), "__expires_at__": None}),
        encoding="utf-8",
    )
    assert "k3:" in m.search("webpack")


