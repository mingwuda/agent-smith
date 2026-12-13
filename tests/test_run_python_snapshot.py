"""run_python 快照换用 shell_tools._snapshot_meta（mtime+size）后的行为回归。

背景：旧实现每次调用前后各做一次「全工作区 read_text 内容快照」（200 文件 × <2MB
全读入内存），与 shell_tools 的元数据快照两套并存、贵的漂在 python 侧。现统一走
meta 方案：仅 stat 不读内容，靠 mtime+size 筛出变更文件再生成 diff。

保证的契约：
1. 快照返回 {相对路径: (mtime, size)}，跳过点文件/依赖目录（与 run_shell 一致）；
2. 脚本新建文件 → run_python 返回值携带 __DIFF__ 且 added 正确；
3. 未写任何文件 → 不产生 diff（不误报）。

运行：python -m pytest tests/test_run_python_snapshot.py -q
"""
import asyncio
import json
from pathlib import Path

from agent_core.main import app  # noqa: F401  触发 sys.path 注入
from agent_core.tools.code_tools import _snapshot_files, run_python
from tools.file_tools import set_workspace  # ponytail: 生产代码读的是裸 tools.* 的 ContextVar；
# agent_core.tools.* 与它是两个模块实例（sys.path 同时含项目根与 agent_core），
# set 错对象 run_python 会 fallback 到 ~/agent_workspace 并 FileNotFoundError。


def test_snapshot_returns_meta_tuples_and_skips_hidden(tmp_path):
    set_workspace(tmp_path)
    (tmp_path / "a.txt").write_text("hello")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "dep.js").write_text("x")
    (tmp_path / ".hidden").write_text("x")

    snap = _snapshot_files(tmp_path)
    assert set(snap) == {"a.txt"}, snap
    (mtime, size) = snap["a.txt"]
    assert isinstance(mtime, float) and size == len("hello")


def test_run_python_reports_new_file_diff(tmp_path):
    set_workspace(tmp_path)
    result = asyncio.run(
        run_python.ainvoke({"code": "from pathlib import Path\n"
                                    "Path('new.txt').write_text('l1\\nl2\\n')\nprint('ok')"})
    )
    assert "ok" in result
    assert "__DIFF__:" in result, f"新建文件应产生 diff: {result}"
    payload = json.loads(result[result.index("__DIFF__:") + len("__DIFF__:"):])
    assert payload["added"] == 2 and payload["removed"] == 0, payload


def test_run_python_no_diff_when_no_writes(tmp_path):
    set_workspace(tmp_path)
    (tmp_path / "exist.txt").write_text("stable")
    result = asyncio.run(run_python.ainvoke({"code": "print('nothing written')"}))
    assert "nothing written" in result, f"执行应成功: {result}"
    assert "__DIFF__" not in result, f"未写文件不应有 diff: {result}"
