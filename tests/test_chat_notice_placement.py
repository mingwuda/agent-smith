"""状态/操作提示必须走 toast，不能写进聊天区。

背景：`addMessage()` 只是往消息容器 append 一个 div（不落库），所以用它播报
「已请求停止」「新会话已创建」「征询提交失败」这类瞬时反馈，结果是**既污染会话流、
刷新后又什么都不剩**。这些统一走 `_uiToast`（core/util.js），只有「本轮没有产出回复」
这类需要留在屏幕上的失败提示（超时 / 连接中断 / error 事件）才回消息区。

校验方式：源码级扫描——这几个 i18n key 不允许再出现在 addMessage(...) 调用里。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS_DIR = ROOT / "desktop" / "js"

# 瞬时反馈：属于「操作结果 / 状态变化」，必须 toast
_TOAST_ONLY = [
    "'runStopRequested'",
    "'newSessionReady'",
    "'deleteMessageSuccess'",
    "'deleteMessageFailed'",
    "'askUserFailed'",
    "'modelSwitched'",
    "'imageTooLarge'",
    "'docTooLarge'",
    "'imageLimit'",
]


def _sources() -> list[Path]:
    return sorted(JS_DIR.rglob("*.js"))


def test_transient_notices_not_in_chat_area():
    offenders = []
    for path in _sources():
        for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "addMessage(" not in line:
                continue
            # toast 不可用时的兜底分支（`else addMessage(...)`）是允许的：
            # 宁可写进消息区，也不能让「图片被忽略」这类反馈彻底消失。
            if "else addMessage(" in line:
                continue
            for key in _TOAST_ONLY:
                if key in line:
                    offenders.append(f"{path.name}:{line_no} → {line.strip()}")
    assert not offenders, "这些提示应改走 _uiToast：\n" + "\n".join(offenders)


def test_ui_toast_defined_once_in_core_util():
    """_uiToast 被 streaming / sessions / workspace / auth / messaging 共用，
    必须定义在最先加载的 core/util.js 里，否则依赖 index.html 的脚本顺序（易碎）。"""
    hits = [p for p in _sources() if "function _uiToast" in p.read_text(encoding="utf-8")]
    assert len(hits) == 1, hits
    assert hits[0].parent.name == "core" and hits[0].name == "util.js", hits[0]
