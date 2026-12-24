"""Agent 状态查询接口。

参考 ekko studio 的 coding-agents registry/definitions 模式：
表驱动定义 + `command --version` 检测。claude/codex 为正式集成（聊天区可选 +
一键安装），hermes 走同一套通用检测（命令在 PATH 上即可显示版本）。
"""
import asyncio
import re
import shutil
import subprocess
import time
from typing import Any

import requests
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from logger import get_logger
from updater import _ver_key

logger = get_logger(__name__)
router = APIRouter(tags=["agents"])

# definition 表：与 ekko studio CLAUDE_CODE_DEFINITION / CODEX_DEFINITION 对齐。
# status: builtin | cli；installed 由检测决定。
AGENT_DEFINITIONS: list[dict[str, Any]] = [
    {"id": "desktop-agent", "name": "Desktop Agent", "provider": "Desktop Agent", "icon": "🤖", "command": "", "status": "builtin", "tags": ["builtin"]},
    {"id": "claude", "name": "Claude", "provider": "Anthropic", "icon": "🟠", "command": "claude", "status": "cli", "tags": ["Anthropic", "CLI"]},
    {"id": "codex", "name": "Codex", "provider": "OpenAI", "icon": "🔷", "command": "codex", "status": "cli", "tags": ["OpenAI", "CLI"]},
    {"id": "hermes", "name": "Hermes", "provider": "Nous Research", "icon": "👤", "command": "hermes", "status": "cli", "tags": ["CLI"]},
]

# 与 ekko studio extractVersion 同款：抓 x.y.z，退化取首个 token。
_VERSION_RE = re.compile(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?")


def _detect_cli(command: str) -> dict[str, Any]:
    """检测单个 CLI：which 定位 + `--version` 读版本（ekko studio getCodingAgentStatus 同款）。"""
    path = shutil.which(command)
    if not path:
        return {"installed": False, "version": "", "path": "", "error": ""}
    try:
        out = subprocess.run(
            [path, "--version"], capture_output=True, text=True, timeout=8, check=False
        )
        raw = ((out.stdout or "") + "\n" + (out.stderr or "")).strip()
        version = _VERSION_RE.search(raw)
        return {
            "installed": True,
            "version": version.group(0) if version else (raw.split()[0] if raw else ""),
            "path": path,
            "error": "" if out.returncode == 0 else f"exit {out.returncode}",
        }
    except Exception as e:  # noqa: BLE001 - 检测失败不应让整页崩掉，ekko studio 同样兜底
        logger.warning("detect agent %s failed: %s", command, e)
        return {"installed": True, "version": "", "path": path, "error": str(e)}


# 更新检查：npm registry 查 latest（registry.npmmirror.com，国内可达），
# 已装版本小于 latest 时卡片显示「更新到 x.y.z」。10 分钟缓存，进页面不每次打网络。
# ponytail: 覆盖 _NPM_PACKAGES 里的 npm 分发 CLI；非 npm 源的 agent 接入各自源后照抄。
_NPM_REGISTRY = "https://registry.npmmirror.com"
_LATEST_TTL = 600

# npm 包名 → registry latest 查询缓存（每个包独立缓存）
_pkg_latest_cache: dict[str, dict[str, Any]] = {}


def _npm_latest_version(pkg: str) -> str:
    cache = _pkg_latest_cache.setdefault(pkg, {"v": "", "at": 0.0})
    now = time.time()
    if cache["v"] and now - cache["at"] < _LATEST_TTL:
        return cache["v"]
    try:
        r = requests.get(f"{_NPM_REGISTRY}/{pkg}/latest", timeout=8)
        v = str(r.json().get("version", "")) if r.status_code == 200 else ""
    except Exception as e:  # noqa: BLE001 - 查不到最新版不算故障，只是不提示更新
        logger.warning("npm latest %s failed: %s", pkg, e)
        v = ""
    cache.update(v=v, at=now)
    return v


def _attach_update(d: dict[str, Any], detected: dict[str, Any]) -> None:
    """有更新时给卡片加 updateTo 字段；查不到 latest 则不加（宁可不提示）。"""
    pkg = _NPM_PACKAGES.get(d["id"])
    if not pkg or not detected.get("installed"):
        return
    latest = _npm_latest_version(pkg.split("@")[0])
    cur = detected.get("version", "")
    if latest and cur and _ver_key(latest) > _ver_key(cur):
        d["updateTo"] = latest


@router.get("/agents/status")
def agents_status():
    """返回 Agent 卡片数据：内置 Desktop Agent + CLI 检测（claude/codex/hermes）。"""
    agents: list[dict[str, Any]] = []
    for d in AGENT_DEFINITIONS:
        item = dict(d)
        if d["status"] == "builtin":
            item.update({"installed": True, "version": "", "path": "", "error": ""})
        else:
            detected = _detect_cli(d["command"])
            item.update(detected)
            _attach_update(item, detected)
        agents.append(item)
    return {"agents": agents}


# ---------- CLI 安装 / 更新（npm 分发的 CLI，参考 ekko studio 的安装方式） ----------
# 安装与更新是同一条命令：npm 对未安装是装、对已安装是升到 latest，语义一致。
_NPM_PACKAGES = {
    "claude": "@anthropic-ai/claude-code@latest",
    "codex": "@openai/codex@latest",
}


class AgentActionRequest(BaseModel):
    agent: str


async def _npm_install(agent_id: str) -> dict[str, Any]:
    """在线程池里跑 npm install -g，避免阻塞事件循环；固定命令数组无 shell 注入面。"""
    npm = shutil.which("npm")
    if not npm:
        return {"ok": False, "error": "npm 不在 PATH 上，无法安装 CLI"}
    pkg = _NPM_PACKAGES[agent_id]
    cmd = [npm, "install", "-g", pkg]
    logger.info("agent install: %s", " ".join(cmd))
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=300)
        out = ((stdout or b"") + b"\n" + (stderr or b"")).decode("utf-8", "replace").strip()
        if proc.returncode == 0:
            return {"ok": True, "output": out[-600:]}
        return {"ok": False, "error": (out or f"npm exit {proc.returncode}")[-600:]}
    except asyncio.TimeoutError:
        return {"ok": False, "error": "npm install 超过 300 秒，已停止等待"}
    except Exception as e:  # noqa: BLE001 - 安装失败要把原因回传前端
        logger.warning("npm install %s failed: %s", agent_id, e)
        return {"ok": False, "error": str(e)}


@router.post("/agents/install")
@router.post("/agents/update")
async def agent_install_or_update(req: AgentActionRequest):
    """安装/更新 CLI agent。安全：agent 白名单 + 固定命令，禁止任意命令执行。"""
    if req.agent not in _NPM_PACKAGES:
        raise HTTPException(status_code=400, detail=f"当前仅支持安装/更新 {'、'.join(_NPM_PACKAGES)}，hermes 敬请期待")
    return await _npm_install(req.agent)
