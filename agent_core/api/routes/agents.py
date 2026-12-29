"""Agent 状态查询接口。

参考 ekko studio 的 coding-agents registry/definitions 模式：
表驱动定义 + `command --version` 检测。claude/codex/deepseek 为正式集成（聊天区可选 +
一键安装），hermes 走同一套通用检测（命令在 PATH 上即可显示版本）。
"""
import asyncio
import os
import re
import shutil
import signal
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
    {"id": "deepseek", "name": "DeepSeek", "provider": "DeepSeek AI", "icon": "🐋", "command": "dsh", "status": "cli", "tags": ["DeepSeek", "CLI"]},
    {"id": "hermes", "name": "Hermes", "provider": "Nous Research", "icon": "👤", "command": "hermes", "status": "cli", "tags": ["CLI"]},
]

# 与 ekko studio extractVersion 同款：抓 x.y.z，退化取首个 token。
_VERSION_RE = re.compile(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?")


def _detect_cli(command: str) -> dict[str, Any]:
    """检测单个 CLI：which 定位 + `--version` 读版本（ekko studio getCodingAgentStatus 同款）。"""
    path = shutil.which(command)
    if not path:
        return {"installed": False, "version": "", "path": "", "error": ""}
    env = None
    if command == "dsh":
        # dsh 是 Node 应用，系统 node 可能还是 18（parseEnv 缺失 → 启动即 SyntaxError）。
        # 用 deepseek_agent 的 node 探测把兼容 node 前置到 PATH，检测走同一环境。
        try:
            import deepseek_agent
            env = deepseek_agent.runtime_env(os.environ)
        except Exception:
            env = None
    try:
        out = subprocess.run(
            [path, "--version"], capture_output=True, text=True, timeout=8, check=False, env=env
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


def _npm_latest_version(pkg: str, force: bool = False) -> str:
    cache = _pkg_latest_cache.setdefault(pkg, {"v": "", "at": 0.0})
    now = time.time()
    if not force and cache["v"] and now - cache["at"] < _LATEST_TTL:
        return cache["v"]
    try:
        r = requests.get(f"{_NPM_REGISTRY}/{pkg}/latest", timeout=8)
        v = str(r.json().get("version", "")) if r.status_code == 200 else ""
    except Exception as e:  # noqa: BLE001 - 查不到最新版不算故障，只是不提示更新
        logger.warning("npm latest %s failed: %s", pkg, e)
        v = ""
    if v:
        cache.update(v=v, at=now)
    else:
        # 查询失败不写缓存（否则一次网络抖动会让卡片 10 分钟都看不到更新）。
        # ponytail: 失败后每次请求都会重试，代价是一次 8s 超时；用户主动点「检查更新」时这反而是期望行为。
        cache["at"] = 0.0
    return v


def _attach_update(d: dict[str, Any], detected: dict[str, Any], force: bool = False) -> None:
    """有更新时给卡片加 updateTo 字段；查不到 latest 则不加（宁可不提示）。"""
    pkg = _NPM_PACKAGES.get(d["id"])
    if not pkg or not detected.get("installed"):
        return
    # scoped 包（@scope/name@latest）必须 rsplit，split("@")[0] 会把开头的 @ 切掉变空串。
    latest = _npm_latest_version(pkg.rsplit("@", 1)[0], force)
    if latest:
        d["latestVersion"] = latest
    cur = detected.get("version", "")
    if latest and cur and _ver_key(latest) > _ver_key(cur):
        d["updateTo"] = latest


@router.get("/agents/status")
def agents_status():
    """返回 Agent 卡片数据：内置 Desktop Agent + CLI 检测（claude/codex/deepseek/hermes）。"""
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


@router.post("/agents/check-updates")
def agents_check_updates():
    """主动检查各 agent 最新版本（绕过 10 分钟缓存），返回与 /agents/status 同结构 + updateTo。"""
    agents: list[dict[str, Any]] = []
    for d in AGENT_DEFINITIONS:
        item = dict(d)
        if d["status"] == "builtin":
            item.update({"installed": True, "version": "", "path": "", "error": ""})
        else:
            detected = _detect_cli(d["command"])
            item.update(detected)
            _attach_update(item, detected, force=True)
        agents.append(item)
    return {"agents": agents}


# ---------- CLI 安装 / 更新（npm 分发的 CLI，参考 ekko studio 的安装方式） ----------
# 安装与更新是同一条命令：npm 对未安装是装、对已安装是升到 latest，语义一致。
_NPM_PACKAGES = {
    "claude": "@anthropic-ai/claude-code@latest",
    "codex": "@openai/codex@latest",
    "deepseek": "@deepseek-ai/dsh@latest",
}


class AgentActionRequest(BaseModel):
    agent: str
    action: str = ""  # install | update；旧客户端不传时按 install 处理


# ---------- 安装进度（后台任务 + 轮询） ----------
# npm 没有真正的百分比进度，这里用 `--loglevel=silly` 的阶段行
# （idealTree → fetch → tarball → ADD/CHANGE → exit）映射成粗粒度阶段百分比。
# ponytail: 阶段只前进不回退；并发/交错下载时阶段标签可能滞后于最后一个包，
# 但进度条不倒退。要精确到按包计数时再解析 tarball/placeDep 行做加权。
# 任务按 agent 存一个，结束后保留 _NPM_JOB_TTL 秒供前端轮询收尾。
_NPM_TIMEOUT = 300
_NPM_JOB_TTL = 600
_npm_jobs: dict[str, dict[str, Any]] = {}
_npm_tasks: set[asyncio.Task] = set()
_STAGE_PROGRESS = {"prepare": 2, "resolve": 10, "fetch": 20, "download": 45, "extract": 80, "done": 100}


def _job_snapshot(job: dict[str, Any]) -> dict[str, Any]:
    now = time.time()
    end = job["finished_at"] or now
    return {
        "agent": job["agent"], "action": job["action"], "state": job["state"],
        "stage": job["stage"], "detail": job["detail"], "progress": job["progress"],
        "elapsed": round(end - job["started_at"], 1),
        "idle": round(now - job["last_line_at"], 1) if job["state"] == "running" else 0,
        "started_at": job["started_at"],
        "lines": job["lines"][-5:], "error": job["error"],
    }


def _advance_stage(job: dict[str, Any], stage: str, detail: str = "") -> None:
    # 阶段/进度/detail 只前进不回退；并发下载时 npm 输出会交错（先 download 后 fetch）。
    if _STAGE_PROGRESS[stage] >= _STAGE_PROGRESS[job["stage"]]:
        job["stage"] = stage
        job["progress"] = max(job["progress"], _STAGE_PROGRESS[stage])
        if detail:
            job["detail"] = detail


def _parse_npm_line(job: dict[str, Any], line: str) -> None:
    """从 npm --loglevel=silly 一行输出里提取当前阶段；日志尾部保留最近几行给前端。"""
    s = line.strip()
    if not s:
        return
    job["last_line_at"] = time.time()
    job["lines"].append(s[:200])
    del job["lines"][:-8]
    if "silly idealTree" in s:
        _advance_stage(job, "resolve")
    elif "fetch manifest " in s:
        _advance_stage(job, "resolve", s.split("fetch manifest ", 1)[1].strip())
    elif "placeDep ROOT " in s:
        _advance_stage(job, "resolve", s.split("placeDep ROOT ", 1)[1].split(" ", 1)[0])
    elif "http fetch GET " in s:
        m = re.search(r"http fetch GET \d+ (\S+)", s)
        if m:
            name = m.group(1).rstrip("/").rsplit("/", 1)[-1]
            _advance_stage(job, "download" if ".tgz" in name else "fetch", name)
    elif "silly tarball" in s:
        name = s.split(" for ", 1)[1].split("@http", 1)[0] if " for " in s else ""
        _advance_stage(job, "download", name)
    elif "silly ADD " in s or "silly CHANGE " in s:
        _advance_stage(job, "extract")
    elif "verbose exit 0" in s or "info ok" in s:
        _advance_stage(job, "done")


async def _kill_npm(proc: asyncio.subprocess.Process | None) -> None:
    """整组终止 npm 及子进程（POSIX 用 killpg；失败回退单进程 terminate/kill），并回收子进程。"""
    if proc is None or proc.returncode is not None:
        return

    def _signal(sig: int) -> None:
        try:
            if os.name != "nt":
                os.killpg(os.getpgid(proc.pid), sig)
            elif sig == signal.SIGKILL:
                proc.kill()
            else:
                proc.terminate()
        except (ProcessLookupError, PermissionError, OSError):
            pass

    _signal(signal.SIGTERM)
    try:
        await asyncio.wait_for(proc.wait(), timeout=3)
        return
    except asyncio.TimeoutError:
        _signal(signal.SIGKILL)
    try:
        await asyncio.wait_for(proc.wait(), timeout=3)
    except (asyncio.TimeoutError, OSError):
        logger.warning("npm install %s process did not exit after SIGKILL", proc.pid)


async def _run_npm_job(job: dict[str, Any], cmd: list[str]) -> None:
    """跑 npm 并逐行更新 job；退出码/超时写入最终状态。"""
    proc: asyncio.subprocess.Process | None = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            **({} if os.name == "nt" else {"start_new_session": True}),
        )

        async def _pump() -> None:
            # 分块读再拆行：npm silly 行可能超过 StreamReader.readline 的 64KB 上限。
            buf = b""
            while True:
                chunk = await proc.stdout.read(4096)
                if not chunk:
                    break
                buf += chunk
                *lines, buf = buf.split(b"\n")
                for ln in lines:
                    _parse_npm_line(job, ln.decode("utf-8", "replace"))
            if buf:
                _parse_npm_line(job, buf.decode("utf-8", "replace"))

        await asyncio.wait_for(_pump(), timeout=_NPM_TIMEOUT)
        rc = await proc.wait()
    except asyncio.TimeoutError:
        await _kill_npm(proc)
        job.update(state="error", error=f"npm install 超过 {_NPM_TIMEOUT} 秒，已终止进程", finished_at=time.time())
        return
    except asyncio.CancelledError:
        await _kill_npm(proc)
        raise
    except Exception as e:  # noqa: BLE001 - 安装失败要把原因回传前端
        await _kill_npm(proc)
        logger.warning("npm install %s failed: %s", job["agent"], e)
        job.update(state="error", error=str(e), finished_at=time.time())
        return

    if rc == 0:
        _advance_stage(job, "done")
        job.update(state="done", finished_at=time.time())
    else:
        tail = "\n".join(job["lines"][-5:])
        job.update(state="error", error=tail or f"npm exit {rc}", finished_at=time.time())


def _prune_jobs() -> None:
    now = time.time()
    for k in [k for k, j in _npm_jobs.items() if j["finished_at"] and now - j["finished_at"] > _NPM_JOB_TTL]:
        _npm_jobs.pop(k, None)


@router.post("/agents/install")
@router.post("/agents/update")
async def agent_install_or_update(req: AgentActionRequest):
    """启动安装/更新后台任务并立即返回；前端轮询 /agents/install/progress 取进度。

    安全：agent 白名单 + 固定命令数组，无 shell 注入面。
    """
    if req.agent not in _NPM_PACKAGES:
        raise HTTPException(status_code=400, detail=f"当前仅支持安装/更新 {'、'.join(_NPM_PACKAGES)}")
    _prune_jobs()
    cur = _npm_jobs.get(req.agent)
    if cur and cur["state"] == "running":
        return {"ok": True, "running": True, "progress": _job_snapshot(cur)}
    npm = shutil.which("npm")
    if not npm:
        return {"ok": False, "error": "npm 不在 PATH 上，无法安装 CLI"}
    action = "update" if req.action == "update" else "install"
    cmd = [npm, "install", "-g", _NPM_PACKAGES[req.agent], "--loglevel=silly", "--color=false", "--no-audit", "--no-fund"]
    now = time.time()
    job: dict[str, Any] = {
        "agent": req.agent, "action": action, "state": "running",
        "stage": "prepare", "detail": _NPM_PACKAGES[req.agent], "progress": _STAGE_PROGRESS["prepare"],
        "lines": [], "error": "", "started_at": now, "finished_at": 0.0, "last_line_at": now,
    }
    _npm_jobs[req.agent] = job
    task = asyncio.create_task(_run_npm_job(job, cmd))
    _npm_tasks.add(task)
    task.add_done_callback(_npm_tasks.discard)
    logger.info("agent %s (%s) started: %s", req.agent, action, " ".join(cmd))
    return {"ok": True, "running": True, "progress": _job_snapshot(job)}


@router.get("/agents/install/progress")
def agent_install_progress(agent: str):
    """轮询安装/更新进度；无任务时返回 state=idle，结束后结果保留一段时间。"""
    _prune_jobs()
    job = _npm_jobs.get(agent)
    if not job:
        return {"state": "idle"}
    return _job_snapshot(job)
