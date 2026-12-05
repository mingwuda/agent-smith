"""WorkBuddy token 同步端点单测：token 解析 + shim 重启的 systemd/脚本双路径。

背景（2026-12-05 P0 修复）：本机 shim 由 systemd 托管（Restart=always），
旧版 _ensure_shim_running 一律走 start-shim.sh 的 pkill 分支，会杀掉 systemd
进程并与 Restart 策略打架；token 路径也统一为 ~/.workbuddy-tokens/。
"""
import json
import subprocess  # noqa: F401  (monkeypatch 用字符串目标 "subprocess.run")
import sys
import time
from pathlib import Path
from urllib.error import URLError

import pytest

ROOT = Path(__file__).resolve().parents[1] / "agent_core"
sys.path.insert(0, str(ROOT))

from api.routes import workbuddy_sync as wbs


def _make_jwt(exp: float) -> str:
    """构造仅用于解析 exp 的假 JWT（不验签，与 _jwt_exp 的解析约定一致）。"""
    import base64

    def seg(d: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()

    return f"{seg({'alg': 'none'})}.{seg({'exp': exp})}.sig"


def _write_token_file(tmp_path: Path, exp: float) -> str:
    p = tmp_path / "workbuddy-cn-tokens.json"
    p.write_text(
        json.dumps({"accounts": [{"uid": "u1", "accessToken": _make_jwt(exp)}]}),
        encoding="utf-8",
    )
    return str(p)


# ---------- read_token_info ----------

def test_read_token_info_valid(tmp_path, monkeypatch):
    monkeypatch.setattr(wbs, "WB_TOKEN_FILE", _write_token_file(tmp_path, time.time() + 86400 * 10))
    info = wbs.read_token_info()
    assert info["exists"] is True
    assert info["expired"] is False
    assert 9 < info["days_left"] <= 10
    assert info["uid"] == "u1"


def test_read_token_info_expired(tmp_path, monkeypatch):
    monkeypatch.setattr(wbs, "WB_TOKEN_FILE", _write_token_file(tmp_path, time.time() - 100))
    info = wbs.read_token_info()
    assert info["exists"] is True
    assert info["expired"] is True
    assert info["days_left"] == 0.0


def test_read_token_info_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(wbs, "WB_TOKEN_FILE", str(tmp_path / "nope.json"))
    info = wbs.read_token_info()
    assert info == {"exists": False, "uid": None, "days_left": None, "expired": True}


def test_read_token_info_broken_json(tmp_path, monkeypatch):
    p = tmp_path / "bad.json"
    p.write_text("not-json", encoding="utf-8")
    monkeypatch.setattr(wbs, "WB_TOKEN_FILE", str(p))
    info = wbs.read_token_info()
    assert info["exists"] is True
    assert info["expired"] is True  # 解析失败视为不可用


# ---------- _ensure_shim_running：systemd 路径 ----------

def test_ensure_shim_running_systemd_restart(monkeypatch):
    """systemd 托管时必须走 systemctl restart，绝不碰 start-shim.sh（pkill 会打架）。"""
    calls = []
    monkeypatch.setattr(wbs, "_systemd_managed", lambda: True)
    monkeypatch.setattr(wbs, "_shim_alive", lambda: True)
    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, **kw: calls.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""),
    )
    ok, msg = wbs._ensure_shim_running(restart=True)
    assert ok is True
    assert calls == [["systemctl", "restart", wbs._SYSTEMD_UNIT]]
    assert "systemd" in msg


def test_ensure_shim_running_systemd_failure(monkeypatch):
    monkeypatch.setattr(wbs, "_systemd_managed", lambda: True)
    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "unit failed"),
    )
    ok, msg = wbs._ensure_shim_running(restart=True)
    assert ok is False
    assert "systemctl 异常" in msg


def test_wait_shim_alive_retries_until_ready():
    """systemd restart 后 /health 可能延迟 1~2s 才通，轮询必须等到就绪（旧版只查一次会误报）。"""
    results = iter([False, False, True])
    assert wbs._wait_shim_alive(
        timeout=8, interval=0.01,
        _sleep=lambda _: None, _alive=lambda: next(results),
    ) is True


def test_wait_shim_alive_timeout():
    assert wbs._wait_shim_alive(
        timeout=0.05, interval=0.01,
        _alive=lambda: False,
    ) is False


# ---------- _ensure_shim_running：脚本路径 ----------

def test_ensure_shim_running_script_path(monkeypatch):
    """无 systemd 时回落 start-shim.sh（仓库里该脚本真实存在）。"""
    calls = []
    monkeypatch.setattr(wbs, "_systemd_managed", lambda: False)
    monkeypatch.setattr(wbs, "_shim_alive", lambda: True)
    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, **kw: calls.append(cmd) or subprocess.CompletedProcess(cmd, 0, "ok", ""),
    )
    ok, msg = wbs._ensure_shim_running(restart=True)
    assert ok is True
    # restart=True 且已存活：先 --stop 再 start，两次都指向 start-shim.sh
    assert len(calls) == 2
    assert all(str(wbs.WB_START_SHIM) in c for c in calls)
    assert calls[0][-1] == "--stop"


def test_ensure_shim_running_no_script_no_systemd(monkeypatch):
    monkeypatch.setattr(wbs, "_systemd_managed", lambda: False)
    monkeypatch.setattr(wbs, "WB_START_SHIM", Path("/nonexistent/start-shim.sh"))
    ok, msg = wbs._ensure_shim_running(restart=False)
    assert ok is False
    assert "未找到启动脚本" in msg and wbs._SYSTEMD_UNIT in msg


# ---------- _systemd_managed 判定 ----------

def test_systemd_managed_missing_unit(monkeypatch):
    """单元不存在时必须返回 False（回落脚本路径）。"""
    def fake_run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, "", f"Unit {wbs._SYSTEMD_UNIT} could not be found.")

    monkeypatch.setattr("subprocess.run", fake_run)
    assert wbs._systemd_managed() is False


def test_systemd_managed_active_unit(monkeypatch):
    def fake_run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, f"● {wbs._SYSTEMD_UNIT} - loaded active running", "")

    monkeypatch.setattr("subprocess.run", fake_run)
    assert wbs._systemd_managed() is True


def test_systemd_managed_systemctl_missing(monkeypatch):
    """systemctl 命令本身不可用（如容器内）→ False，回落脚本路径。"""
    def fake_run(cmd, **kw):
        raise FileNotFoundError("systemctl")

    monkeypatch.setattr("subprocess.run", fake_run)
    assert wbs._systemd_managed() is False
