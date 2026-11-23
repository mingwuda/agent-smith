"""versioned_html：给 index.html 的 <script src> 追加内容哈希版本号。

根治"长驻标签页跑旧 JS"：静态 JS 是无版本号固定路径，内容一变 URL 必须变，
浏览器才会重新拉取。函数独立放在 agent_core/ui_versioning.py，main.py 只调用，
以守住 main.py 的行数守护线（tests/test_refactoring_imports.py::test_main_slimmed）。
"""
import hashlib
import re
from pathlib import Path

from agent_core.ui_versioning import versioned_html


def _run(html, files):
    """在临时目录里造出 files（相对路径->内容），对 html 跑版本化。"""
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        base = Path(d)
        for rel, content in files.items():
            p = base / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        return versioned_html(html, base)


def test_script_src_gets_content_hash():
    html = '<script src="/static/js/features/workspace.js"></script>'
    content = "var x=1;"
    out = _run(html, {"js/features/workspace.js": content})
    expected = hashlib.sha256(content.encode()).hexdigest()[:8]
    assert f'src="/static/js/features/workspace.js?v={expected}"' in out


def test_same_content_same_version_idempotent_url():
    """内容不变 → 哈希不变 → URL 稳定（不会每次刷新都换）。"""
    html = '<script src="/static/js/main.js"></script>'
    content = "console.log('hi')"
    out1 = _run(html, {"js/main.js": content})
    out2 = _run(html, {"js/main.js": content})
    assert out1 == out2
    assert out1.count("?v=") == 1


def test_changed_content_changes_version():
    """内容变了 → 哈希变 → URL 变（浏览器会重新拉取）。"""
    html = '<script src="/static/js/main.js"></script>'
    out_a = _run(html, {"js/main.js": "v1"})
    out_b = _run(html, {"js/main.js": "v2"})
    assert out_a != out_b
    va = re.search(r"v=([0-9a-f]{8})", out_a).group(1)
    vb = re.search(r"v=([0-9a-f]{8})", out_b).group(1)
    assert va != vb


def test_missing_file_marks_missing_not_crash():
    html = '<script src="/static/js/gone.js"></script>'
    out = _run(html, {})  # 没有对应文件
    assert 'src="/static/js/gone.js?v=missing"' in out


def test_multiple_scripts_all_versioned():
    html = (
        '<script src="/static/js/core/i18n.js"></script>\n'
        '<script src="/static/js/features/streaming.js"></script>\n'
        '<script src="/static/libs/katex.min.js"></script>\n'
        '<script src="/static/styles/base.css"></script>\n'
    )
    files = {
        "js/core/i18n.js": "a",
        "js/features/streaming.js": "b",
        "libs/katex.min.js": "c",
        "styles/base.css": "d",
    }
    out = _run(html, files)
    assert out.count("?v=") == 4
    # 每个文件的哈希彼此独立
    for rel in files:
        frag = f"src=\"/static/{rel}?v="
        assert frag in out


def test_non_script_src_untouched():
    """只处理 <script src>；其它属性（如 link 的 href）不动。"""
    html = '<script src="/static/js/a.js"></script>\n<link href="/static/styles/b.css">'
    files = {"js/a.js": "x", "styles/b.css": "y"}
    out = _run(html, files)
    assert 'src="/static/js/a.js?v=' in out
    assert 'href="/static/styles/b.css"' in out  # link 的 href 不加版本
