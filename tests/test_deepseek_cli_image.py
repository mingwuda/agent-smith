"""DeepSeek(dsh) CLI 通道读图回归：图片不能只注入路径（dsh read 只接受 UTF-8 文本，
图片会报 binary file；read_image 又要求模型声明 image 输入），必须由视觉模型转成文字描述。

运行：python -m pytest tests/test_deepseek_cli_image.py -q
"""
import asyncio
import base64
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent_core"))

from api.routes.agent import _cli_prepare_message, _deepseek_image_notes  # noqa: E402

PNG = base64.b64encode(bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000a49444154789c6300010000050001"
)).decode()


class Att:
    def __init__(self, name, mime, data_url):
        self.name, self.mime_type, self.data_url = name, mime, data_url


@pytest.fixture
def fake_vision(monkeypatch):
    import tools.vision_router as vr
    monkeypatch.setattr(vr, "describe_image_file", lambda p: f"视觉描述:{Path(p).name}")


def test_deepseek_notes_describe_images(fake_vision):
    out = _deepseek_image_notes(["/a/x.png", "/b/y.png"])
    assert "视觉描述:x.png" in out and "视觉描述:y.png" in out
    assert "[图片 1 描述]" in out and "[图片 2 描述]" in out


def test_deepseek_notes_fallback_when_no_vision(fake_vision, monkeypatch):
    import tools.vision_router as vr
    monkeypatch.setattr(vr, "describe_image_file", lambda p: None)
    assert vr._NO_VISION_TEXT in _deepseek_image_notes(["/a/x.png"])


def test_deepseek_prepare_uses_description_not_read_hint(fake_vision):
    att = Att("a.png", "image/png", "data:image/png;base64," + PNG)
    cli_msg, display = asyncio.run(_cli_prepare_message("admin", "deepseek", "看看图", [att]))
    assert "视觉描述:" in cli_msg
    assert "请用 Read 工具" not in cli_msg
    assert '"images"' in display


def test_claude_prepare_keeps_read_hint(fake_vision):
    att = Att("a.png", "image/png", "data:image/png;base64," + PNG)
    cli_msg, _ = asyncio.run(_cli_prepare_message("admin", "claude", "看看图", [att]))
    assert "请用 Read 工具" in cli_msg and "视觉描述:" not in cli_msg
