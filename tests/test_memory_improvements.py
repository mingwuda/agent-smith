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


# ── 4. remember 敏感词过滤 ──────────────────────────────────

def test_remember_blocked_variants(monkeypatch):
    """access_key / Bearer / 口令 等变体必须被拦截。"""
    from tools import memory_tools

    class FakeMem:
        def set(self, *a, **k):
            raise AssertionError("不应写入被拦截的凭据")

    monkeypatch.setattr(memory_tools, "get_memory", lambda: FakeMem())
    for key, value in [
        ("deploy.access_key", "AKIA...xxx"),
        ("auth", "Bearer abc.def.ghi"),
        ("login", "口令是 hunter2"),
    ]:
        out = remember.invoke({"key": key, "value": value})
        assert "不会写入" in out, f"{key} 应被拦截，实际: {out}"


def test_remember_allows_skill_whitelisted_key(monkeypatch):
    """技能约定的 key 必须放行（agnes-image-generator 依赖此约定）。"""
    from tools import memory_tools

    written = {}

    class FakeMem:
        def set(self, k, v, ttl=None):
            written["k"] = k
            written["v"] = v
            return "ok"

    monkeypatch.setattr(memory_tools, "get_memory", lambda: FakeMem())
    out = remember.invoke({"key": "agnes-image-api-key", "value": "sk-xxx"})
    assert written["k"] == "agnes-image-api-key", f"技能 key 应放行，实际: {out}"
