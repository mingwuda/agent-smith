"""回归：会话自动标题不再出现 JSON 花括号（2026-12-21 用户截图事故）。

根因：带附件的用户消息落库为 JSON 信封 {"text": ..., "images": [...]}，
_save_assistant_result 直接 user_message[:30] 截断 → 标题栏变成 {"text": "刚才...
修复：_title_from_message 先解包信封的 text 字段再截断。
"""
from agent_core.main import app  # noqa: F401  # 触发 sys.path 注入

from agent_core.services.agent_service import _title_from_message


def test_json_envelope_unwraps_text_field():
    env = '{"text": "刚才还是出现了执行过程中一瞬间，执行轨迹和正在执行的卡片全丢失", "images": ["/a.png"]}'
    title = _title_from_message(env)
    assert title.startswith("刚才还是出现了执行过程中一瞬间")
    assert "{" not in title and "images" not in title
    assert title.endswith("...")


def test_short_envelope_unwraps():
    assert _title_from_message('{"text": "这一题答案是什么", "images": ["/a.png"]}') == "这一题答案是什么"


def test_plain_message_unchanged():
    assert _title_from_message("你好世界") == "你好世界"


def test_user_json_without_text_field_kept_verbatim():
    # 用户真的发了一段 JSON 文本（无 text 字段）→ 原样，不误剥
    assert _title_from_message('{"foo": 1}') == '{"foo": 1}'


def test_broken_json_kept_verbatim():
    assert _title_from_message("{broken") == "{broken"


def test_newlines_collapsed():
    assert _title_from_message("第一行\n\n第二行") == "第一行 第二行"
