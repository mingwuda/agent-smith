"""场景化工具过滤回归测试。

验证 agent_helpers.filter_tools_for_scene 的白名单行为，以及
stream_run / run 都在取图前检测场景并传入 _get_graph(scene=...)（主路径生效）。
"""
import ast
import inspect
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent_core"))

from agent_helpers import filter_tools_for_scene


class _Tool:
    def __init__(self, name):
        self.name = name


def test_no_scene_keeps_all():
    tools = [_Tool("browser_navigate"), _Tool("read_file")]
    assert filter_tools_for_scene(tools, "") is tools


def test_unknown_scene_keeps_all():
    tools = [_Tool("browser_navigate"), _Tool("read_file")]
    assert filter_tools_for_scene(tools, "unknown") is tools


def test_coding_scene_hides_browser_tools_but_keeps_core():
    tools = [_Tool("browser_navigate"), _Tool("browser_captcha_recognize"), _Tool("read_file")]
    kept = [t.name for t in filter_tools_for_scene(tools, "coding")]
    assert kept == ["read_file"]


def test_browser_scene_keeps_browser_tools():
    tools = [_Tool("browser_navigate"), _Tool("browser_captcha_recognize"), _Tool("read_file")]
    kept = [t.name for t in filter_tools_for_scene(tools, "browser")]
    assert kept == ["browser_navigate", "browser_captcha_recognize", "read_file"]


def test_stream_run_and_run_pass_scene_to_get_graph():
    """静态检查：stream_run / run 都检测场景并把 scene 传给 _get_graph。

    这是 2026-11-29 的真实缺口：stream_run 原先取图不传 scene，导致主路径
    （微信/Web 流式对话）的场景过滤完全失效。
    """
    src = Path(__file__).resolve().parents[1] / "agent_core" / "agent_run.py"
    tree = ast.parse(src.read_text(encoding="utf-8"))
    checked = set()
    for cls in ast.walk(tree):
        if not isinstance(cls, ast.ClassDef):
            continue
        for fn in cls.body:
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if fn.name not in ("run", "stream_run"):
                continue
            checked.add(fn.name)
            has_detect = any(
                isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                and n.func.id == "_detect_scene"
                for n in ast.walk(fn)
            )
            graph_calls = [
                n for n in ast.walk(fn)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and n.func.attr == "_get_graph"
            ]
            assert has_detect, f"{fn.name}: 未检测场景"
            assert graph_calls, f"{fn.name}: 未调用 _get_graph"
            assert all(any(kw.arg == "scene" for kw in c.keywords) for c in graph_calls), (
                f"{fn.name}: 存在未传 scene 的 _get_graph 调用"
            )
    assert checked == {"run", "stream_run"}
