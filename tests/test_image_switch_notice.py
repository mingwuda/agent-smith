"""回归：图片视觉模型切换提示。

事故（2026-12-05）：旧逻辑只要 model_override 非空（用户在发送框选了模型就非空）
就弹「本轮图片输入已自动切换到支持的模型：hy4flash-free」，纯文本请求误触发，
且模型名显示的是用户选的模型而非真正标记了视觉的模型。

只测纯函数 _image_switch_notice，注入 vision_resolver 避免依赖全局 agent config。
"""
from agent_core.main import app  # noqa: F401  触发 agent_core 的 sys.path 注入
from services.agent_service import _image_switch_notice

_VISION = ("key", "http://base", "agnes-2.5-flash-视觉")


def _resolver(_triple=_VISION):
    return lambda: _triple


def test_no_image_no_notice():
    """纯文本请求（哪怕选了模型）不提示。"""
    assert _image_switch_notice([], model_override="hy4flash-free", vision_resolver=_resolver()) == ""
    assert _image_switch_notice([{"mime_type": "application/pdf"}], model_override="hy4flash-free",
                                vision_resolver=_resolver()) == ""


def test_image_no_vision_configured_no_notice():
    """带图但没配视觉模型 → 没有切换发生，不提示。"""
    assert _image_switch_notice([{"mime_type": "image/png"}], model_override="hy4flash-free",
                                vision_resolver=_resolver(None)) == ""


def test_image_returns_real_vision_model_name():
    """带图 + 非视觉模型 → 提示真正会用的视觉模型名（不是用户选的模型）。"""
    got = _image_switch_notice(
        [{"mime_type": "image/jpeg"}],
        model_override="hy4flash-free",
        vision_resolver=_resolver(),
    )
    assert got == "agnes-2.5-flash-视觉", got


def test_resolver_exception_no_notice():
    """视觉路由异常时静默，不打断请求。"""
    def boom():
        raise RuntimeError("config not ready")
    assert _image_switch_notice([{"mime_type": "image/png"}], vision_resolver=boom) == ""
