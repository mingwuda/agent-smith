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
    monkeypatch.setenv("WB_TOKEN_FILE", _write_token_file(tmp_path, time.time() + 86400 * 10))
    info = wbs.read_token_info()
    assert info["exists"] is True
    assert info["expired"] is False
    assert 9 < info["days_left"] <= 10
    assert info["uid"] == "u1"


def test_read_token_info_expired(tmp_path, monkeypatch):
    monkeypatch.setenv("WB_TOKEN_FILE", _write_token_file(tmp_path, time.time() - 100))
    info = wbs.read_token_info()
    assert info["exists"] is True
    assert info["expired"] is True
    assert info["days_left"] == 0.0


def test_read_token_info_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("WB_TOKEN_FILE", str(tmp_path / "nope.json"))
    info = wbs.read_token_info()
    assert info["exists"] is False
    assert info["expired"] is True
    assert info["uid"] is None


def test_read_token_info_broken_json(tmp_path, monkeypatch):
    p = tmp_path / "bad.json"
    p.write_text("not-json", encoding="utf-8")
    monkeypatch.setenv("WB_TOKEN_FILE", str(p))
    info = wbs.read_token_info()
    assert info["exists"] is False  # 无可用 accessToken → 视为不存在
    assert info["expired"] is True


# ---------- 凭据来源选择（B3 回归：只认快照导致插件刷新后仍用旧 token → 上游 401） ----------
# 本机实测现状：dsh 插件持续刷新 ~/.dsh/workbuddy-vault/cn/*.json（明文），
# 而 ~/workbuddy-tokens/workbuddy-cn-tokens.json 是一次性导出、不会自动更新。
# 只认后者会让 shim 在插件已刷到新 token 后仍用旧 token，表现为：
# 本地 JWT exp 未到（"还剩 13.7 天"）但上游 401，排障方向完全跑偏。

def _write_snapshot(p: Path, exp: float, uid: str = "u1") -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps({"accounts": [{"uid": uid, "accessToken": _make_jwt(exp)}]}),
        encoding="utf-8",
    )
    return p


def _write_vault(p: Path, exp: float, uid: str = "u1", account_id: str = "acct1") -> Path:
    """vault 形态：auth.accessToken + account.uid（与快照的 accounts[0] 结构不同）。"""
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps({
            "version": 1,
            "accountId": account_id,
            "auth": {"accessToken": _make_jwt(exp), "domain": "www.workbuddy.cn"},
            "account": {"uid": uid},
        }),
        encoding="utf-8",
    )
    return p


def test_cred_normalize_snapshot_shape(tmp_path, monkeypatch):
    """快照形态能被归一成统一结构。"""
    from importlib import reload

    import workbuddy_cred as wc

    snap = _write_snapshot(tmp_path / "snap.json", time.time() + 86400 * 10)
    cred = wc._normalize(json.loads(snap.read_text(encoding="utf-8")))
    assert cred == {"accessToken": cred["accessToken"], "uid": "u1", "domain": "www.workbuddy.cn"}
    assert cred["accessToken"]


def test_cred_normalize_vault_shape(tmp_path):
    """vault 形态（auth/account 嵌套）能被归一成统一结构。"""
    import workbuddy_cred as wc

    v = _write_vault(tmp_path / "v.json", time.time() + 86400 * 10, account_id="acct9")
    cred = wc._normalize(json.loads(v.read_text(encoding="utf-8")))
    assert cred["uid"] == "u1"
    assert cred["accessToken"]


def test_cred_normalize_rejects_unusable():
    """没有 accessToken 的形态一律返回 None（而不是抛错）。"""
    import workbuddy_cred as wc

    assert wc._normalize({}) is None
    assert wc._normalize({"accounts": []}) is None
    assert wc._normalize({"auth": {"accessToken": ""}}) is None


def test_cred_prefers_vault_over_snapshot(tmp_path, monkeypatch):
    """核心回归：vault 与快照同时存在时，必须选 vault（它是持续刷新的那份）。"""
    import workbuddy_cred as wc

    vault_dir = tmp_path / "vault"
    v = _write_vault(vault_dir / "acct1.json", time.time() + 86400 * 28)
    snap = _write_snapshot(tmp_path / "snap.json", time.time() + 86400 * 13)
    monkeypatch.setattr(wc, "_VAULT_DIR", vault_dir)
    monkeypatch.setattr(wc, "_SNAPSHOT_CANDIDATES", (snap,))
    monkeypatch.delenv("WB_TOKEN_FILE", raising=False)

    cred, src = wc.load()
    assert src == v
    assert cred["uid"] == "u1"


def test_cred_prefers_fresher_snapshot_over_stale_vault(tmp_path, monkeypatch):
    """核心回归（2026-12-18）：vault 陈旧（exp 更早）时必须让更新鲜的快照顶上。

    实际故障：宿主换 keyId 重新登录只更新了加密 auth 文件，vault 停在旧 token——
    旧 token 上游 401 而本地 exp 未到；旧 load() 命中 vault 第一个文件即返回，
    陈旧 vault 永远压住新快照。
    """
    import workbuddy_cred as wc

    vault_dir = tmp_path / "vault"
    _write_vault(vault_dir / "stale.json", time.time() + 86400 * 5)
    snap = _write_snapshot(tmp_path / "snap.json", time.time() + 86400 * 30)
    monkeypatch.setattr(wc, "_VAULT_DIR", vault_dir)
    monkeypatch.setattr(wc, "_SNAPSHOT_CANDIDATES", (snap,))
    monkeypatch.delenv("WB_TOKEN_FILE", raising=False)

    cred, src = wc.load()
    assert src == snap


def test_cred_falls_back_to_snapshot(tmp_path, monkeypatch):
    """vault 不存在时回退快照（老机器/未装插件的场景）。"""
    import workbuddy_cred as wc

    snap = _write_snapshot(tmp_path / "snap.json", time.time() + 86400 * 13)
    monkeypatch.setattr(wc, "_VAULT_DIR", tmp_path / "no-vault")
    monkeypatch.setattr(wc, "_SNAPSHOT_CANDIDATES", (snap,))
    monkeypatch.delenv("WB_TOKEN_FILE", raising=False)

    cred, src = wc.load()
    assert src == snap


def test_cred_picks_newest_vault_when_multiple(tmp_path, monkeypatch):
    """多账号时取 mtime 最新的 vault（插件最近刷新的那个）。"""
    import os

    import workbuddy_cred as wc

    vault_dir = tmp_path / "vault"
    old = _write_vault(vault_dir / "old.json", time.time() + 86400 * 5, account_id="old")
    new = _write_vault(vault_dir / "new.json", time.time() + 86400 * 20, account_id="new")
    os.utime(old, (time.time() - 3600, time.time() - 3600))
    monkeypatch.setattr(wc, "_VAULT_DIR", vault_dir)
    monkeypatch.delenv("WB_TOKEN_FILE", raising=False)

    cred, src = wc.load()
    assert src == new


def test_cred_env_override_wins(tmp_path, monkeypatch):
    """WB_TOKEN_FILE 显式指定时不参与探测。"""
    import workbuddy_cred as wc

    p = _write_vault(tmp_path / "x.json", time.time() + 86400 * 3)
    monkeypatch.setenv("WB_TOKEN_FILE", str(p))
    cred, src = wc.load()
    assert src == p


def test_cred_missing_all_raises_with_paths(tmp_path, monkeypatch):
    """全都不存在时报错要带上尝试过的路径，便于定位。"""
    import workbuddy_cred as wc

    monkeypatch.setattr(wc, "_VAULT_DIR", tmp_path / "no-vault")
    monkeypatch.setattr(wc, "_SNAPSHOT_CANDIDATES", (tmp_path / "no-snap.json",))
    monkeypatch.delenv("WB_TOKEN_FILE", raising=False)
    with pytest.raises(FileNotFoundError, match="no-snap.json"):
        wc.load()


# ---------- shim 绑定（B2 回归：macOS 上写死 docker0 地址导致 Errno 49） ----------

def test_shim_default_binds_are_platform_aware(monkeypatch):
    """macOS 没有 docker0：默认绑定不得含 172.17.0.1，否则 shim 直接 OSError [Errno 49] 起不来。

    实测踩到的坑：从 Linux 搬来的默认值 "127.0.0.1,172.17.0.1" 在 macOS 上 bind 失败，
    start-shim.sh 报「shim 进程已退出」，同步按钮显示「shim 链路未就绪」。
    """
    import importlib

    gw = importlib.import_module("workbuddy_gateway")
    monkeypatch.setattr(gw.sys, "platform", "darwin")
    assert gw.default_binds() == "127.0.0.1"
    monkeypatch.setattr(gw.sys, "platform", "linux")
    assert "172.17.0.1" in gw.default_binds()


# ---------- _ensure_shim_running：systemd 路径 ----------

def test_ensure_shim_running_systemd_restart(monkeypatch):
    """systemd 托管时必须走 systemctl restart，绝不碰 start-shim.sh（pkill 会打架）。"""
    calls = []
    monkeypatch.setattr(wbs, "_launchd_managed", lambda: False)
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
    monkeypatch.setattr(wbs, "_launchd_managed", lambda: False)
    monkeypatch.setattr(wbs, "_systemd_managed", lambda: True)
    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "unit failed"),
    )
    ok, msg = wbs._ensure_shim_running(restart=True)
    assert ok is False
    assert "systemctl 异常" in msg


# ---------- _ensure_shim_running：launchd 路径 ----------

def test_ensure_shim_running_launchd_restart(monkeypatch):
    """launchd 托管时必须走 launchctl kickstart -k，绝不碰 start-shim.sh（pkill 会与 KeepAlive 抢端口）。"""
    calls = []
    monkeypatch.setattr(wbs, "_launchd_managed", lambda: True)
    monkeypatch.setattr(wbs, "_shim_alive", lambda: True)
    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, **kw: calls.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""),
    )
    ok, msg = wbs._ensure_shim_running(restart=True)
    assert ok is True
    assert len(calls) == 1
    assert calls[0][:2] == ["launchctl", "kickstart"]
    assert calls[0][-1] == f"gui/{__import__('os').getuid()}/com.mingo.workbuddy-shim"
    assert "launchd" in msg


def test_ensure_shim_running_launchd_no_restart_when_alive(monkeypatch):
    monkeypatch.setattr(wbs, "_launchd_managed", lambda: True)
    monkeypatch.setattr(wbs, "_shim_alive", lambda: True)
    monkeypatch.setattr("subprocess.run", lambda cmd, **kw: pytest.fail("不应调用 subprocess"))
    ok, msg = wbs._ensure_shim_running(restart=False)
    assert ok is True and "已就绪" in msg


def test_ensure_shim_running_launchd_failure(monkeypatch):
    monkeypatch.setattr(wbs, "_launchd_managed", lambda: True)
    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "Could not find service"),
    )
    ok, msg = wbs._ensure_shim_running(restart=True)
    assert ok is False and "launchd 异常" in msg


def test_launchd_managed_detection(monkeypatch):
    def fake_run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr("subprocess.run", fake_run)
    assert wbs._launchd_managed() is True

    def fail_run(cmd, **kw):
        raise FileNotFoundError("launchctl")

    monkeypatch.setattr("subprocess.run", fail_run)
    assert wbs._launchd_managed() is False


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
    monkeypatch.setattr(wbs, "_launchd_managed", lambda: False)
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
    monkeypatch.setattr(wbs, "_launchd_managed", lambda: False)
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


# ---------- _live_check 失败分类 ----------
# 真故障（2026-12-07）：token 本地 exp 还有 28 天，但上游 401；同步页却只报「上游鉴权失败」，
# 把 429 限流也归到一起，导致排障方向跑偏（其实那一刻是免费模型配额被限，等重置即可）。
# 下面三条锁死「401 要重登 / 429 只需等」这条区分。

def _http_error(code: int, body: bytes):
    import io
    from urllib.error import HTTPError
    return HTTPError("http://x", code, "err", {}, io.BytesIO(body))


def test_live_check_reports_401_as_upstream_auth(monkeypatch):
    def fake_urlopen(req, timeout=0):
        raise _http_error(401, b'{"msg": "token revoked"}')

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    ok, msg, kind = wbs._live_check()
    assert ok is False
    assert kind == "upstream_auth"
    assert "401" in msg and "token revoked" in msg


def test_live_check_reports_429_as_upstream_quota(monkeypatch):
    """429 是配额/频率限制，必须与鉴权失败区分开（不该引导用户去重新登录）。"""
    def fake_urlopen(req, timeout=0):
        raise _http_error(429, '{"code": 6004, "msg": "使用量已超出频率限制"}'.encode())

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    ok, msg, kind = wbs._live_check()
    assert ok is False
    assert kind == "upstream_quota"
    assert "429" in msg and "频率限制" in msg


def test_live_check_probe_model_not_quota_shared(monkeypatch):
    """探测模型不能是免费额度模型（实测会被自身限流误报）。"""
    import json as _json
    captured = {}

    class FakeResp:
        status = 200
        def read(self):
            return _json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode()
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=0):
        captured["body"] = _json.loads(req.data.decode())
        return FakeResp()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    ok, _, kind = wbs._live_check()
    assert ok is True and kind == ""
    assert captured["body"]["model"] == wbs._PROBE_MODEL
    assert "free" not in wbs._PROBE_MODEL


# ---------- 启动自检 ensure_shim_on_boot ----------

def test_ensure_shim_on_boot_skips_when_alive(monkeypatch):
    """shim 活着时不再系统性拉起（避免每次重启后端都 restart 一遍 shim）。"""
    called = []
    monkeypatch.setattr(wbs, "_shim_alive", lambda: True)
    monkeypatch.setattr(wbs, "_ensure_shim_running",
                        lambda restart=False: called.append(restart) or (True, "x"))
    import asyncio
    asyncio.run(wbs.ensure_shim_on_boot())
    assert called == []


def test_ensure_shim_on_boot_starts_when_dead(monkeypatch):
    """回归（2026-12-30）：后端重启按 cgroup 杀掉 nohup 的 shim，启动时须自己拉起。"""
    calls = []
    monkeypatch.setattr(wbs, "_shim_alive", lambda: False)
    monkeypatch.setattr(wbs, "_ensure_shim_running",
                        lambda restart=False: calls.append(restart) or (True, "started"))
    import asyncio
    asyncio.run(wbs.ensure_shim_on_boot())
    assert calls == [False]
