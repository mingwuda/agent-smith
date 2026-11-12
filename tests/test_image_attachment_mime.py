"""图片附件不能被 mime 判断丢掉。

回归：6026e8c（支持 PDF/Word/Excel 附件）重写 addFile 的 mime 赋值时漏了图片分支，
前端把图片标成 application/octet-stream 发出，后端 _safe_attachments 按 image/ 前缀
过滤时静默丢弃 → 用户看到缩略图，模型却完全没收到图片（表现为"胡说图片内容"）。
"""
import base64
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent_core"))

from services.workspace import _safe_attachments  # noqa: E402

PNG = base64.b64encode(bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000a49444154789c6300010000050001"
)).decode()


class Att:
    def __init__(self, name, mime, data_url):
        self.name, self.mime_type, self.data_url = name, mime, data_url


def test_image_survives_generic_mime():
    out = _safe_attachments([Att("a.png", "application/octet-stream", "data:image/png;base64," + PNG)])
    assert len(out) == 1 and out[0]["mime_type"].startswith("image/"), out


def test_image_keeps_declared_type_from_data_url():
    # jpeg 内容被标成 octet-stream 时，应回退到 data_url 里声明的 image/jpeg
    out = _safe_attachments([Att("a.jpeg", "application/octet-stream", "data:image/jpeg;base64," + PNG)])
    assert out and out[0]["mime_type"] == "image/jpeg", out


def test_non_image_octet_stream_still_dropped():
    # 兜底只对 image/* 生效，别把未知二进制放进来
    assert _safe_attachments([Att("a.bin", "application/octet-stream", "data:application/octet-stream;base64,AAAA")]) == []
