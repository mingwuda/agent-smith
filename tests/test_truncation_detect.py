"""回归（2026-11-23）：上游在句中停流却报 finish_reason=stop 时的兜底检测。

agnes-3.0-flash 偶发把 "shim 代码本身已经通了（签" 当完整回答返回，
finish_reason=stop 让只查 length 的逻辑识别不了 → 半截回复被当成最终答案落盘。
_looks_truncated 只认「成对标点未闭合」这类铁证，宁可漏报不误报。

运行：python -m pytest tests/test_truncation_detect.py -q
"""
from agent_core.main import app  # noqa: F401  触发 sys.path 注入
from agent_core.agent_helpers import _looks_truncated


def test_detects_unclosed_pairs():
    for text in (
        "shim 代码本身已经通了（签",   # 本次事故
        "结论：先执行（重要",
        "他说「你好",
        "文件在【目录",
    ):
        assert _looks_truncated(text), text


def test_no_false_positive_on_normal_text():
    for text in (
        "写截断了，重写完整文件。",     # 正常短回复
        "## ✅ 已完成（签名验证通过）",  # 成对括号
        "见「说明」，还有【附录】。",    # 多组成对
        "use foo() and bar(x) // C++ (needed)",  # ASCII 括号常见，不查
        "```python\nprint(1)\n```",    # 代码块成对
        "",                            # 空文本
    ):
        assert not _looks_truncated(text), text
