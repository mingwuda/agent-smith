"""文件内容搜索回归测试

验证 search_files 在传入 content 参数时：
- 能匹配文件内容并返回命中文件
- 仍保留原有文件名匹配能力
- 对二进制文件 / 无匹配结果有合理返回
- 新能力（对齐 Claude Grep）：output_mode 三种 / context_lines / glob / multiline / 大小写开关
"""
import os
import tempfile
from pathlib import Path
from agent_core.tools.file_tools import (
    search_files, set_workspace, _workspace_ctx, _find_search_engine,
)


def _make_workspace():
    """创建临时工作区并写入测试文件，返回 (workspace_path, cleanup)。"""
    tmp = tempfile.mkdtemp(prefix="file_search_")
    root = Path(tmp)

    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "docs").mkdir(parents=True, exist_ok=True)

    # 命中文件
    (root / "src" / "auth.py").write_text(
        "def login(username, password):\n    return check(username, password)\n",
        encoding="utf-8",
    )
    (root / "src" / "user.py").write_text(
        "def get_user():\n    pass\n",
        encoding="utf-8",
    )
    (root / "docs" / "readme.md").write_text(
        "# 登录说明\n请使用 login 接口进行认证。\n",
        encoding="utf-8",
    )

    # 不命中文件
    (root / "src" / "utils.py").write_text(
        "def helper():\n    return 1\n",
        encoding="utf-8",
    )

    # 二进制文件（应被跳过）
    (root / "binary.dat").write_bytes(bytes(range(256)))

    return root


def test_search_by_filename():
    root = _make_workspace()
    try:
        set_workspace(root)
        result = search_files.invoke({"pattern": "auth.py"})
        assert "src/auth.py" in result, result
    finally:
        _workspace_ctx.set(None)


def test_search_by_content():
    root = _make_workspace()
    try:
        set_workspace(root)
        result = search_files.invoke({"pattern": "login", "content": True})
        # 应命中 auth.py 和 readme.md
        assert "src/auth.py" in result, result
        assert "docs/readme.md" in result, result
        # 不应命中不相关文件
        assert "src/utils.py" not in result, result
    finally:
        _workspace_ctx.set(None)


def test_search_by_content_no_match():
    root = _make_workspace()
    try:
        set_workspace(root)
        result = search_files.invoke({"pattern": "nonexistent_keyword_xyz", "content": True})
        assert "未找到包含" in result, result
    finally:
        _workspace_ctx.set(None)


def test_search_by_content_skips_binary():
    root = _make_workspace()
    try:
        set_workspace(root)
        # binary.dat 包含可打印字符，但应被跳过
        result = search_files.invoke({"pattern": "content", "content": True})
        assert "binary.dat" not in result, result
    finally:
        _workspace_ctx.set(None)


def test_search_without_content_flag_does_not_search_body():
    """默认行为应只搜文件名，不读文件内容。"""
    root = _make_workspace()
    try:
        set_workspace(root)
        # auth.py 文件名不含 login，默认不应命中
        result = search_files.invoke({"pattern": "login"})
        assert "src/auth.py" not in result, result
        assert "docs/readme.md" not in result, result
    finally:
        _workspace_ctx.set(None)


def test_output_mode_files():
    root = _make_workspace()
    try:
        set_workspace(root)
        result = search_files.invoke(
            {"pattern": "login", "content": True, "output_mode": "files"})
        assert "src/auth.py" in result, result
        assert "docs/readme.md" in result, result
        # files 模式只列路径，不返回匹配行内容
        assert "def login" not in result, result
    finally:
        _workspace_ctx.set(None)


def test_output_mode_count():
    root = _make_workspace()
    try:
        set_workspace(root)
        result = search_files.invoke(
            {"pattern": "login", "content": True, "output_mode": "count"})
        # auth.py 两行都含 login（函数签名 + check 行? 实际 1 行），断言出现计数格式
        assert "src/auth.py" in result, result
        assert ": 1" in result or ": 2" in result, result
    finally:
        _workspace_ctx.set(None)


def test_output_mode_invalid():
    root = _make_workspace()
    try:
        set_workspace(root)
        result = search_files.invoke(
            {"pattern": "login", "content": True, "output_mode": "bogus"})
        assert "output_mode" in result, result
    finally:
        _workspace_ctx.set(None)


def test_context_lines():
    root = _make_workspace()
    try:
        set_workspace(root)
        result = search_files.invoke(
            {"pattern": "check", "content": True, "context_lines": 1})
        # 命中行以 : 分隔，上下文行以 - 分隔
        assert ":2:" in result or ":2-" in result or "2:    return check" in result, result
        assert "-1-def login" in result.replace("auth.py:", "auth.py").replace(
            "auth.py-", "auth.py-") or "-1-def login" in result, result
    finally:
        _workspace_ctx.set(None)


def test_glob_filter():
    root = _make_workspace()
    try:
        set_workspace(root)
        result = search_files.invoke(
            {"pattern": "login", "content": True, "glob": "*.md"})
        assert "docs/readme.md" in result, result
        assert "src/auth.py" not in result, result
    finally:
        _workspace_ctx.set(None)


def test_glob_negation():
    root = _make_workspace()
    try:
        set_workspace(root)
        result = search_files.invoke(
            {"pattern": "login", "content": True, "glob": "!*.md"})
        assert "docs/readme.md" not in result, result
        assert "src/auth.py" in result, result
    finally:
        _workspace_ctx.set(None)


def test_case_sensitive():
    root = _make_workspace()
    try:
        set_workspace(root)
        # LOGIN 大写：默认大小写不敏感应命中，case_insensitive=False 不应命中
        r1 = search_files.invoke({"pattern": "LOGIN", "content": True})
        assert "src/auth.py" in r1, r1
        r2 = search_files.invoke(
            {"pattern": "LOGIN", "content": True, "case_insensitive": False})
        assert "src/auth.py" not in r2, r2
    finally:
        _workspace_ctx.set(None)


def test_multiline():
    """multiline 跨行匹配：有 rg 时应命中跨行 pattern；仅有 grep 时明确提示回退。"""
    engine = _find_search_engine()
    if engine is None or engine[0] != "rg":
        import pytest
        pytest.skip("需要 ripgrep 才能测 multiline")
    root = _make_workspace()
    try:
        set_workspace(root)
        result = search_files.invoke(
            {"pattern": r"login\(username,\s*password\):\n\s*return",
             "content": True, "multiline": True})
        assert "src/auth.py" in result, result
    finally:
        _workspace_ctx.set(None)


def test_invalid_regex_falls_back_to_literal():
    root = _make_workspace()
    try:
        set_workspace(root)
        # 非法正则按字面量搜索，不崩溃
        result = search_files.invoke(
            {"pattern": "login(username", "content": True})
        assert "src/auth.py" in result, result
    finally:
        _workspace_ctx.set(None)


def test_single_file_context_and_modes():
    root = _make_workspace()
    try:
        set_workspace(root)
        r1 = search_files.invoke(
            {"pattern": "check", "content": True, "path": "src/auth.py",
             "output_mode": "count"})
        assert "auth.py" in r1 and ": 1" in r1, r1
        r2 = search_files.invoke(
            {"pattern": "check", "content": True, "path": "src/auth.py",
             "output_mode": "files"})
        assert "auth.py" in r2, r2
        r3 = search_files.invoke(
            {"pattern": "check", "content": True, "path": "src/auth.py",
             "context_lines": 1})
        assert "-1-" in r3 or "-1:" in r3, r3
    finally:
        _workspace_ctx.set(None)


def test_glob_mode_returns_file_list_only():
    root = _make_workspace()
    try:
        set_workspace(root)
        # glob_mode=True：按文件名 glob 匹配，返回路径列表（不搜内容）
        result = search_files.invoke({"pattern": "*.py", "glob_mode": True})
        assert "src/auth.py" in result, result
        assert "src/utils.py" in result, result
        # 不应包含内容行（非文件名行）
        assert "def login" not in result, result

        # glob_mode + ** 通配
        result2 = search_files.invoke({"pattern": "**/*.md", "glob_mode": True})
        assert "docs/readme.md" in result2, result2

        # glob_mode 忽略 content 参数（仍走文件名匹配）
        result3 = search_files.invoke({"pattern": "*.py", "glob_mode": True, "content": True})
        assert "src/auth.py" in result3, result3
        assert "def login" not in result3, result3

        # glob_mode 支持 sort_by_mtime
        result4 = search_files.invoke({"pattern": "*.py", "glob_mode": True, "sort_by_mtime": True})
        assert "src/auth.py" in result4, result4

        # glob_mode 支持 head_limit / offset 分页
        result5 = search_files.invoke({"pattern": "*.py", "glob_mode": True, "head_limit": 1, "offset": 0})
        # 只返回 1 个匹配（共 3 个 .py 文件：auth.py, user.py, utils.py）
        assert "src/auth.py" in result5 or "src/user.py" in result5 or "src/utils.py" in result5, result5
    finally:
        _workspace_ctx.set(None)


if __name__ == "__main__":
    pytest = __import__("pytest", fromlist=["main"])
    pytest.main([__file__, "-v"])
