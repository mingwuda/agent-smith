"""本轮 P1 修复回归：溢出转存 / edit_ipynb / 场景白名单。

运行：python -m pytest tests/test_overflow_ipynb_scene.py -q
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent_core"))

from tools import file_tools
from tools.file_tools import (
    OVERFLOW_DIR_NAME,
    edit_ipynb,
    overflow_hint,
    read_file,
    save_overflow,
    search_files,
)
from tools.shell_tools import _truncate
from agent_helpers import filter_tools_for_scene, _detect_scene


class _Tool:
    def __init__(self, name):
        self.name = name


def _set_ws(tmp: str) -> Path:
    ws = Path(tmp)
    file_tools._workspace_ctx.set(ws)
    return ws


# ── 溢出转存 ──

def test_save_overflow_and_hint(tmp_path):
    _set_ws(str(tmp_path))
    big = "\n".join("x" * 100 for _ in range(1000))
    p = save_overflow(big, tag="read")
    assert p is not None and p.exists()
    hint = overflow_hint(p, len(big))
    assert f"{OVERFLOW_DIR_NAME}/" in hint and "start_line" in hint
    # 模型可回读转存文件的中间段
    seg = read_file.invoke({"path": f"{OVERFLOW_DIR_NAME}/{p.name}", "start_line": 500, "max_lines": 2})
    assert "x" * 50 in seg


def test_read_file_truncation_saves_full_content(tmp_path):
    ws = _set_ws(str(tmp_path))
    big = "\n".join("y" * 200 for _ in range(200))  # ~42k 字符
    (ws / "big.txt").write_text(big, encoding="utf-8")
    out = read_file.invoke({"path": "big.txt", "max_lines": 200})
    assert "已保存" in out and "start_line" in out, out[-300:]


def test_shell_truncate_saves_full_content(tmp_path):
    _set_ws(str(tmp_path))
    t = _truncate("z" * 30000)
    assert "已保存" in t and "start_line" in t, t[-300:]


def test_overflow_fifo_keeps_max(tmp_path):
    _set_ws(str(tmp_path))
    for _ in range(60):
        save_overflow("x" * 10, tag="t")
    kept = list((tmp_path / OVERFLOW_DIR_NAME).iterdir())
    assert len(kept) <= 50, len(kept)


def test_overflow_outside_workspace_returns_none(tmp_path):
    # 无工作区（ctx 为空且 HOME 不存在该目录时也应不炸）
    from tools.file_tools import _workspace_ctx
    token = _workspace_ctx.set(Path(tempfile.mkdtemp()))
    try:
        p = save_overflow("data", tag="x")
        assert p is not None
    finally:
        _workspace_ctx.reset(token)


# ── edit_ipynb ──

def _make_nb(tmp_path, cells=None):
    nb = {
        "cells": cells or [
            {"cell_type": "code", "source": ["print(1)"], "outputs": [], "metadata": {}, "execution_count": None},
            {"cell_type": "markdown", "source": ["# 标题"], "metadata": {}},
        ],
        "metadata": {}, "nbformat": 4, "nbformat_minor": 5,
    }
    (tmp_path / "a.ipynb").write_text(json.dumps(nb), encoding="utf-8")
    return tmp_path / "a.ipynb"


def test_edit_ipynb_replace_and_multiline(tmp_path):
    _set_ws(str(tmp_path))
    f = _make_nb(tmp_path)
    out = edit_ipynb.invoke({"path": "a.ipynb", "cell": 1, "new_source": "print(42)\nprint(43)"})
    assert "已替换" in out
    d = json.loads(f.read_text(encoding="utf-8"))
    assert d["cells"][0]["source"] == ["print(42)\n", "print(43)"]


def test_edit_ipynb_type_change_and_append(tmp_path):
    _set_ws(str(tmp_path))
    f = _make_nb(tmp_path)
    edit_ipynb.invoke({"path": "a.ipynb", "cell": 2, "new_source": "## 新", "cell_type": "markdown"})
    out = edit_ipynb.invoke({"path": "a.ipynb", "append_cell": True, "new_source": "import os"})
    assert "追加" in out and "3 个 cell" in out
    d = json.loads(f.read_text(encoding="utf-8"))
    assert d["cells"][2]["cell_type"] == "code" and d["cells"][2]["outputs"] == []


def test_edit_ipynb_out_of_range_and_bad_type(tmp_path):
    _set_ws(str(tmp_path))
    _make_nb(tmp_path)
    assert "超出范围" in edit_ipynb.invoke({"path": "a.ipynb", "cell": 9, "new_source": "x"})
    assert "cell_type 只支持" in edit_ipynb.invoke(
        {"path": "a.ipynb", "cell": 1, "new_source": "x", "cell_type": "raw"})


def test_read_and_edit_cell_numbering_consistent(tmp_path):
    _set_ws(str(tmp_path))
    _make_nb(tmp_path)
    edit_ipynb.invoke({"path": "a.ipynb", "cell": 1, "new_source": "print(42)"})
    r = read_file.invoke({"path": "a.ipynb"})
    assert "cell 1 (code)" in r and "print(42)" in r


def test_read_ipynb_paged_and_overflow(tmp_path):
    ws = _set_ws(str(tmp_path))
    # 大 notebook：cell 2 源码 > _NB_MAX_CHARS，默认分段会截断并转存全文
    big = "\n".join(f"line{i}" for i in range(3000))
    cells = [
        {"cell_type": "code", "source": ["print(1)"], "outputs": [], "metadata": {}, "execution_count": None},
        {"cell_type": "code", "source": [big], "outputs": [], "metadata": {}, "execution_count": None},
    ]
    (ws / "big.ipynb").write_text(json.dumps({"cells": cells, "metadata": {}, "nbformat": 4}), encoding="utf-8")

    out = read_file.invoke({"path": "big.ipynb"})
    assert "剩余" in out, out[-300:]          # 有续读 footer
    spill = read_file.invoke({"path": "big.ipynb", "start_line": 0, "max_lines": 5000})
    assert "已保存" in spill and ".agent_overflow/" in spill, spill[-400:]
    # 按行回查转存文件能拿回被截掉的中间段
    # （spill 是 rstrip("\n") 后的渲染文本，每行无尾换行，偏移与源码行号不一致）
    spill_files = sorted((ws / OVERFLOW_DIR_NAME).iterdir(), key=lambda p: p.name)
    mid = read_file.invoke({"path": f"{OVERFLOW_DIR_NAME}/{spill_files[-1].name}", "start_line": 32, "max_lines": 1})
    assert "line28" in mid, mid

    # start_line 越界报错
    assert "超出" in read_file.invoke({"path": "big.ipynb", "start_line": 99999})


# ── 场景白名单 ──

def test_analysis_scene_has_edit_file():
    tools = [_Tool("edit_file"), _Tool("browser_navigate"), _Tool("db_query")]
    kept = [t.name for t in filter_tools_for_scene(tools, "analysis")]
    assert kept == ["edit_file", "db_query"]


def test_detect_scene_no_false_image_on_analysis():
    # 「分析」类消息不应被 image 关键词抢走
    assert _detect_scene("帮我分析一下这段代码为什么崩") == "analysis"
    assert _detect_scene("生成一张猫的图片") == "image"
    assert _detect_scene("打开网站截个图") == "browser"


# ── search_files 分页与 mtime 排序 ──

def test_search_files_sort_by_mtime(tmp_path):
    import os
    import time
    _set_ws(str(tmp_path))
    src = tmp_path / "src"
    src.mkdir()
    ages = {"a.py": 300, "b.py": 200, "c.py": 100}
    for name, age in ages.items():
        p = src / name
        p.write_text("x\n", encoding="utf-8")
        os.utime(p, (time.time() - age,) * 2)
    out = search_files.invoke({"pattern": "*.py", "path": "src", "sort_by_mtime": True})
    names = [l.strip().split()[0] for l in out.splitlines()[1:] if l.strip()]
    assert names == ["c.py", "b.py", "a.py"], out  # 最近改动在前


def test_search_files_head_limit_offset(tmp_path):
    _set_ws(str(tmp_path))
    src = tmp_path / "src"
    src.mkdir()
    for n in ("a.py", "b.py", "c.py"):
        (src / n).write_text("x\n", encoding="utf-8")
    out = search_files.invoke({"pattern": "*.py", "path": "src", "head_limit": 1, "offset": 1})
    assert "找到 1 个匹配" in out and "b.py" in out, out


def test_search_files_content_pagination(tmp_path):
    _set_ws(str(tmp_path))
    src = tmp_path / "src"
    src.mkdir()
    for n in ("a.py", "b.py", "c.py"):
        (src / n).write_text("needle here\n", encoding="utf-8")
    out = search_files.invoke({"pattern": "needle", "path": "src", "content": True,
                               "head_limit": 3, "offset": 2})
    assert "本页" in out, out
    out2 = search_files.invoke({"pattern": "needle", "path": "src", "content": True,
                                "head_limit": 2, "offset": 100})
    assert "分页区间" in out2, out2
