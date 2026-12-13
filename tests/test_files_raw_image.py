"""图片预览端点 /files/raw 单测：MIME 白名单、权限、大小限制"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "agent_core"
sys.path.insert(0, str(ROOT))


# ponytail: 直接测 /files/raw 路由，避免拉起整个 FastAPI app（与 test_files_paginated_read 同模式）
@pytest.fixture
def client(tmp_path, monkeypatch):
    # 1x1 PNG（最小合法 PNG 字节）
    png_bytes = bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
        "0000000d4944415478da63fcffff3f030005fe02fea72d3f530000000049454e44ae426082"
    )
    png = tmp_path / "tiny.png"
    png.write_bytes(png_bytes)
    (tmp_path / "pic.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"></svg>', encoding="utf-8")
    (tmp_path / "evil.exe").write_bytes(b"MZ...")
    (tmp_path / "big.png").write_bytes(b"\x89PNG" + b"0" * (2 * 1024 * 1024 + 1))

    import services.workspace as _ws
    monkeypatch.setattr(_ws, "_workspace_for_user", lambda uid: tmp_path)

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.routes.files import router

    app = FastAPI()
    app.include_router(router)

    @app.middleware("http")
    async def add_user_id(request, call_next):
        request.state.user_id = "test-user"
        return await call_next(request)

    return TestClient(app), {
        "png": str(png),
        "svg": str(tmp_path / "pic.svg"),
        "exe": str(tmp_path / "evil.exe"),
        "big": str(tmp_path / "big.png"),
        "missing": str(tmp_path / "nope.png"),
    }


def test_raw_png(client):
    c, paths = client
    r = c.get("/files/raw", params={"path": paths["png"]})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/png")
    assert r.content.startswith(b"\x89PNG")


def test_raw_svg(client):
    c, paths = client
    r = c.get("/files/raw", params={"path": paths["svg"]})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/svg+xml")


def test_raw_rejects_non_image(client):
    c, paths = client
    r = c.get("/files/raw", params={"path": paths["exe"]})
    assert r.status_code == 400


def test_raw_rejects_oversize(client):
    c, paths = client
    r = c.get("/files/raw", params={"path": paths["big"]})
    assert r.status_code == 413


def test_raw_missing_404(client):
    c, paths = client
    r = c.get("/files/raw", params={"path": paths["missing"]})
    assert r.status_code == 404


def test_raw_out_of_scope_403(client, tmp_path, monkeypatch):
    # workspace 指向 tmp_path，但请求 tmp_path 外的文件 → 403
    import services.workspace as _ws
    monkeypatch.setattr(_ws, "_workspace_for_user", lambda uid: tmp_path)
    c, _ = client
    r = c.get("/files/raw", params={"path": "/etc/hostname"})
    assert r.status_code == 403
