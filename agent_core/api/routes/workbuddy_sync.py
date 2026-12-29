"""WorkBuddy token 一键同步（简化版）核心逻辑 + 路由壳。

设计目标：让设置页「同步 WorkBuddy Token」按钮能：
  1. 校验 shim 实际读取的 token 文件里的 accessToken 是否还在有效期；
  2. 确保本地 WorkBuddy shim 网关存活（没活就拉起 / 重启，让它重新读凭据）；
  3. 打一次真实 chat 请求做端到端健康检查；
  4. 返回结构化结果（成功 / token 将过期 / token 缺失或过期）。

「同步」的语义说明（YAGNI：不碰加密逆向）
  WorkBuddy 桌面端会定期刷新它自己的加密 auth 文件（workbuddy-desktop.info），
  但 shim 读的是**明文副本** ~/.workbuddy-tokens/workbuddy-cn-tokens.json，
  该副本不会自动跟上桌面端的刷新。所以 token 过期后的正确恢复路径是：
  「去 WorkBuddy 桌面端登录一次（它会重新生成明文副本）→ 再点同步」。
  本端点只做「校验 + 拉起 shim + 健康检查」，token 过期时给出明确指引，
  不尝试逆向解密加密文件（重且随客户端版本易碎）。

本模块导出纯函数（便于单测/独立调用）+ 一个 FastAPI router（供 main.py 注册）。
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request

from api.deps import _require_admin
import workbuddy_cred

# ── 路径常量：与 start-shim.sh / workbuddy_gateway.py 保持一致 ──
# shim 网关默认端口（与 start-shim.sh 的 WB_SHIM_PORT 默认值一致）
WB_SHIM_PORT = int(os.getenv("WB_SHIM_PORT", "15721"))
# shim 实际读取的凭据文件。来源与选择逻辑统一交给 workbuddy_cred：
# 优先 dsh 插件持续刷新的 vault，回退一次性导出的快照。
# （历史上这里只认快照，插件刷新后 shim 仍用旧 token → 上游 401 而本地 exp 未到。）
WB_TOKEN_FILE = workbuddy_cred.describe_source()
# 健康检查探测模型：挑一个不共享免费额度的稳定模型，避免把限流误判成鉴权问题
_PROBE_MODEL = "glm-5.3-flash"
# start-shim.sh 在项目根。__file__ = agent_core/api/routes/workbuddy_sync.py
# parents[0]=routes, [1]=api, [2]=agent_core, [3]=项目根
_PROJECT_ROOT = Path(__file__).resolve().parents[3]
WB_START_SHIM = _PROJECT_ROOT / "start-shim.sh"
# 本机若由 systemd 托管 shim（存在该单元），重启必须走 systemctl，
# 绝不能走 start-shim.sh 的 pkill 分支（会杀掉 systemd 的进程并与 Restart=always 打架）
_SYSTEMD_UNIT = "workbuddy-gateway.service"

# 健康检查用：最小化的 chat 请求（走 shim 上游 copilot.tencent.com）
_SHIM_BASE = f"http://127.0.0.1:{WB_SHIM_PORT}"
_HEALTH_URL = f"{_SHIM_BASE}/health"
_CHAT_URL = f"{_SHIM_BASE}/v1/chat/completions"

router = APIRouter(tags=["workbuddy"])


def _jwt_exp(token: str) -> int | None:
    """解析 JWT 的 exp 声明（秒）。不解密、不验签，只读 payload。失败返回 None。"""
    try:
        seg = token.split(".")[1]
        seg += "=" * (-len(seg) % 4)
        payload = json.loads(base64.urlsafe_b64decode(seg))
        return payload.get("exp")
    except Exception:
        return None


def read_token_info() -> dict[str, Any]:
    """读取 shim 实际会用的凭据，返回 {exists, uid, days_left, expired, source}。

    走 workbuddy_cred.load()，因此与 shim 的读取逻辑完全一致（vault 优先、快照回退）。
    历史教训：这里若自己按 accounts[0] 硬解析，遇到 vault 形态会误报「文件不存在」或
    「已过期」，与 shim 的真实行为对不上。
    """
    info: dict[str, Any] = {
        "exists": False, "uid": None, "days_left": None, "expired": True,
        "source": WB_TOKEN_FILE,
    }
    try:
        cred, src = workbuddy_cred.load()
    except FileNotFoundError:
        return info
    info["exists"] = True
    info["source"] = str(src)
    info["uid"] = cred.get("uid") or None
    exp = _jwt_exp(cred.get("accessToken", ""))
    if exp is None:
        info["expired"] = True
        return info
    info["days_left"] = max(0.0, round((exp - time.time()) / 86400.0, 1))
    info["expired"] = exp <= time.time()
    return info


def _shim_alive() -> bool:
    try:
        with urllib.request.urlopen(_HEALTH_URL, timeout=3) as r:
            return r.status == 200
    except Exception:
        return False


def _systemd_managed() -> bool:
    """shim 是否由 systemd 托管（单元存在且 enabled/active 任一成立）。"""
    try:
        r = subprocess.run(
            ["systemctl", "status", _SYSTEMD_UNIT],
            capture_output=True, text=True, timeout=10,
        )
        # status 对 inactive 单元返回非 0，但输出仍能区分"单元存在"与"单元不存在"
        out = (r.stdout or "") + (r.stderr or "")
        return "could not be found" not in out and "not-found" not in out
    except Exception:
        return False


def _launchd_managed() -> bool:
    """本机是否由 launchd 托管 shim（job 已加载）。

    macOS 下 launchd KeepAlive 会与 start-shim.sh 的 pkill/nohup 无限抢端口，
    托管权归一：已加载时只能走 launchctl kickstart，绝不碰 start-shim.sh。
    """
    try:
        r = subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/com.mingo.workbuddy-shim"],
            capture_output=True, text=True, timeout=10,
        )
        return r.returncode == 0
    except Exception:
        return False


def _wait_shim_alive(
    timeout: float = 8.0, interval: float = 0.3, _sleep=None, _alive=None,
) -> bool:
    """重启后 shim 需 1~2s 才监听，短暂轮询避免「刚重启就查 /health」误报未就绪。

    ponytail: 固定间隔轮询上限 8s，够覆盖本机 systemd 启动（实测 ~1-2s）；
    若有环境启动更慢，调 timeout 即可，无需引入退避算法。
    """
    alive = _alive or _shim_alive
    sleep = _sleep or time.sleep
    deadline = time.monotonic() + timeout
    while True:
        if alive():
            return True
        if time.monotonic() >= deadline:
            return False
        sleep(interval)


def _ensure_shim_running(restart: bool = False) -> tuple[bool, str]:
    """确保 shim 存活。restart=True 时强制重启（让它重读凭据）。返回 (ok, msg)。

    三条路径（按优先级）：
      - launchd 托管（macOS）：launchctl kickstart -k，绝不碰 start-shim.sh（pkill 会与 KeepAlive 抢端口）
      - systemd 托管：systemctl restart，绝不 pkill（会与 Restart=always 打架）
      - 脚本托管：start-shim.sh（内部自带 pkill 兜底，仅作用于它自己 nohup 起的进程）
    """
    try:
        if _launchd_managed():
            if not restart and _shim_alive():
                return True, "launchd: shim 已就绪"
            cmd = [
                "launchctl", "kickstart", "-k",
                f"gui/{os.getuid()}/com.mingo.workbuddy-shim",
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if proc.returncode != 0:
                return False, f"launchd 异常: {(proc.stderr or proc.stdout or '').strip()}"
            if _wait_shim_alive():
                return True, "launchd: kickstart -k 完成，/health 正常"
            return False, "launchd kickstart 已执行但 /health 未就绪"
        if _systemd_managed():
            cmd = ["systemctl", "restart", _SYSTEMD_UNIT] if restart else ["systemctl", "start", _SYSTEMD_UNIT]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if proc.returncode != 0:
                return False, f"systemctl 异常: {(proc.stderr or proc.stdout or '').strip()}"
            if _wait_shim_alive():
                return True, f"systemd: {cmd[0]} {cmd[1]} 完成，/health 正常"
            return False, "systemctl 已执行但 /health 未就绪"
        if not WB_START_SHIM.exists():
            return False, f"未找到启动脚本 {WB_START_SHIM}，且无 systemd 单元 {_SYSTEMD_UNIT}"
        if restart and _shim_alive():
            # 先停掉，再统一 start（start 在已活时会跳过，所以必须先 stop）
            subprocess.run(
                [str(WB_START_SHIM), "--stop"],
                cwd=str(_PROJECT_ROOT),
                capture_output=True, text=True, timeout=30,
            )
        proc = subprocess.run(
            [str(WB_START_SHIM)],
            cwd=str(_PROJECT_ROOT),
            capture_output=True, text=True, timeout=30,
        )
        out = (proc.stdout or proc.stderr or "").strip()
        ok = proc.returncode == 0 and _shim_alive()
        if ok:
            return True, out or "shim 已就绪"
        return False, f"shim 启动异常: {out}"
    except subprocess.TimeoutExpired:
        return False, "shim 启动超时（>30s）"


async def ensure_shim_on_boot() -> None:
    """后端启动自检：shim 没活就拉起（不阻塞启动）。

    历史故障（2026-12-30）：shim 可能是经 run_shell nohup 起的（非 systemd 托管），
    落在 desktop-agent.service 的 cgroup 里；后端重启时 systemd KillMode=control-group
    会把它一起杀掉，之后没人再拉起 → 所有走 shim 的 provider（lightvela/ark/dsh）
    报 upstream error。这里保证重启后 shim 自己回来。
    复用 _ensure_shim_running：有 systemd 单元走 systemctl start，否则回退 start-shim.sh。
    """
    import asyncio
    try:
        if _shim_alive():
            return
        ok, msg = await asyncio.to_thread(_ensure_shim_running, False)
        print(f"[shim] 启动自检: {'已拉起' if ok else '未就绪'} {msg}", flush=True)
    except Exception as e:  # 自检失败不能拖垮后端启动
        print(f"[shim] 启动自检异常: {e!r}", flush=True)


def _live_check() -> tuple[bool, str, str]:
    """打一次真实 chat 请求验证端到端链路。返回 (ok, 消息, 失败类别)。

    失败类别取值：''（通过）/ 'upstream_auth'（401）/ 'upstream_quota'（429 限流）/
    'upstream_other'（其它）。区分 401 与 429 很重要：前者要重新登录，后者只需等重置，
    两者都归成「鉴权失败」会让排障方向跑偏（本机 12-07 就踩过这个坑）。

    ponytail: 探测模型用 glm-5.3-flash 而非 hy4flash-free——后者是免费额度模型，
    极易被自身频率限制（12-07 实测 429 code=6004），会把「链路正常」误报成「上游异常」。
    只要能拿到 choices 就足以证明 token + 网关可用，不必挑最强模型。
    """
    body = json.dumps({
        "model": _PROBE_MODEL,
        "stream": False,
        "messages": [{"role": "user", "content": "ping"}],
    }).encode("utf-8")
    req = urllib.request.Request(
        _CHAT_URL,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.loads(r.read().decode("utf-8"))
            if "choices" in data:
                return True, "健康检查通过", ""
            err = data.get("error") or data.get("code") or "未知"
            return False, f"上游返回错误: {err}", "upstream_other"
    except urllib.error.HTTPError as e:
        # shim 把上游错误原样透传（状态码保留），所以这里能拿到 401 / 429
        try:
            payload = json.loads(e.read().decode("utf-8", "replace"))
        except Exception:
            payload = {}
        detail = payload.get("msg") or payload.get("message") or ""
        if e.code == 401:
            return False, f"上游 401 鉴权失败{('：' + detail) if detail else ''}", "upstream_auth"
        if e.code == 429:
            return False, f"上游 429 配额/频率限制{('：' + detail) if detail else ''}", "upstream_quota"
        return False, f"上游 HTTP {e.code}{('：' + detail) if detail else ''}", "upstream_other"
    except Exception as e:
        return False, f"健康检查失败: {e!r}", "upstream_other"


def _refresh_hint() -> str:
    return (f"凭据来自 {WB_TOKEN_FILE}（dsh 插件刷新的 vault 优先）；若该来源不可用，"
            f"请在运行 WorkBuddy 桌面端的机器上重新登录后再次点击同步。")


def sync_workbuddy_token() -> dict[str, Any]:
    """一键同步 WorkBuddy token（简化版）。返回结构化结果。

    status:
      - ok        token 有效且 shim 健康检查通过
      - stale     token 仍有效但剩余 <3 天，或 shim/健康检查未就绪（需排查）
      - expired   token 已过期 / 文件缺失 / 解析失败 → 需去 WorkBuddy 桌面端登录刷新
    附带字段：shim_running、days_left、message、detail
    """
    info = read_token_info()
    # 无论 token 状态如何，都先确保 shim 存活（重启以重读最新凭据）
    shim_ok, shim_msg = _ensure_shim_running(restart=True)
    healthy, health_msg, fail_kind = (False, "跳过（shim 未就绪）", "")
    if shim_ok:
        healthy, health_msg, fail_kind = _live_check()

    # 凭据缺失（vault 与快照都没读到可用的 accessToken）
    if not info["exists"]:
        return {
            "status": "expired",
            "shim_running": shim_ok,
            "days_left": 0.0,
            "source": info["source"],
            "message": "未找到 WorkBuddy token 文件",
            "detail": f"{_refresh_hint()}（shim: {shim_msg}）",
        }

    days = info["days_left"] or 0.0
    src = info["source"]

    # token 已过期 / 解析不出 exp
    if info["expired"]:
        return {
            "status": "expired",
            "shim_running": shim_ok,
            "days_left": 0.0,
            "source": src,
            "message": "WorkBuddy token 已过期或不可用",
            "detail": f"{_refresh_hint()}（shim: {shim_msg}；健康检查: {health_msg}）",
        }

    # token 仍有效，但剩余不多
    if days < 3:
        return {
            "status": "stale",
            "shim_running": shim_ok,
            "days_left": days,
            "source": src,
            "message": f"token 即将过期（剩余 {days} 天），建议尽快刷新",
            "detail": f"{_refresh_hint()}（shim: {shim_msg}；健康检查: {health_msg}）",
        }

    # 本地 exp 充足但链路不通：按失败类别给出不同的处理方向（401 重登 / 429 等重置）
    if not (shim_ok and healthy):
        if fail_kind == "upstream_quota":
            msg = f"token 本地有效（剩余 {days} 天），但上游配额/频率已达上限"
            detail = (f"shim: {shim_msg}；健康检查: {health_msg}。"
                      f"这不是鉴权问题，等上游额度重置后即可恢复，无需重新登录。")
        elif fail_kind == "upstream_auth":
            msg = f"token 本地有效（剩余 {days} 天），但上游 401 鉴权失败"
            detail = (f"shim: {shim_msg}；健康检查: {health_msg}。"
                      f"本地 exp 未到但上游 401，通常是该 token 已被上游吊销（在别处重新登录、"
                      f"并发会话超限或风控）。{_refresh_hint()}")
        else:
            msg = f"token 本地有效（剩余 {days} 天），但 shim 或健康检查未就绪"
            detail = f"shim: {shim_msg}；健康检查: {health_msg}。"
        return {
            "status": "stale",
            "shim_running": shim_ok,
            "days_left": days,
            "source": src,
            "message": msg,
            "detail": detail,
            "fail_kind": fail_kind,
        }

    return {
        "status": "ok",
        "shim_running": True,
        "days_left": days,
        "source": src,
        "message": f"WorkBuddy token 有效（剩余 {days} 天），shim 已重启并健康",
        "detail": health_msg,
    }


@router.post("/settings/workbuddy/sync-token")
def workbuddy_sync_token(request: Request):
    """一键同步 WorkBuddy token（仅管理员）。校验 token 有效期 + 重启 shim + 健康检查。"""
    _require_admin(request)
    return sync_workbuddy_token()
