"""claude agent 交互（参考 ekko studio coding-agents 的 claude-code 接入）。

ponytail: 不搬 ekko 那套 ACP/stream-json 长驻进程，直接用官方 CLI 的
`claude -p` 单次调用 + `--resume` 续接多轮。本机 shim（workbuddy_gateway.py，
15721）已把 Anthropic 协议转成 WorkBuddy 上游，故只需注入两个环境变量，
claude 就能无登录可用（check-claude-shim.sh 第 4 步同款）。

多轮：claude 的 session_id 从 --output-format json 的 `session_id` 字段拿，
落在 session_store 的 agent_session_id 列（复用 ekko 同名字段语义），下次 --resume。
"""

import asyncio
import json
import os
import shutil

from logger import get_logger

logger = get_logger(__name__)

SHIM_BASE_URL = os.getenv("WB_SHIM_BASE_URL", "http://127.0.0.1:15721")
SHIM_TOKEN = os.getenv("WB_SHIM_TOKEN", "workbuddy-shim")
DEFAULT_MODEL = os.getenv("CLAUDE_AGENT_MODEL", "hy4flash-free")


def available() -> bool:
    return bool(shutil.which("claude"))


def _env(workdir: str) -> dict:
    env = os.environ.copy()
    # 本机 shell 默认开代理，国内上游穿代理只会多一个失败点（与 start-shim.sh 一致）
    for k in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env.pop(k, None)
    env["ANTHROPIC_BASE_URL"] = SHIM_BASE_URL
    env["ANTHROPIC_AUTH_TOKEN"] = SHIM_TOKEN
    env["ANTHROPIC_MODEL"] = DEFAULT_MODEL
    env["ANTHROPIC_SMALL_FAST_MODEL"] = DEFAULT_MODEL
    env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    env["CI"] = "1"
    return env


async def run(message: str, session_id: str = "", workdir: str = "", model: str = "") -> tuple:
    """跑一轮 claude，返回 (文本, 新 session_id)。异常向上抛，由调用方转 SSE error。"""
    cmd = ["claude", "-p", message, "--output-format", "json", "--model", model or DEFAULT_MODEL]
    if session_id:
        cmd += ["--resume", session_id]
    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=workdir or None, env=_env(workdir),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()
    err = stderr.decode("utf-8", "replace").strip()
    if proc.returncode != 0:
        raise RuntimeError(err or f"claude 退出码 {proc.returncode}")
    out = stdout.decode("utf-8", "replace").strip()
    # claude 可能先在 stdout 打探测日志（[claude-code:unrecognized_model] ...），
    # 真正的 JSON 是最后一个 json 对象行：从后往前找第一个能解析且带 result 的行。
    for line in reversed(out.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            data = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            continue
        if "result" in data:
            return str(data.get("result") or ""), str(data.get("session_id") or session_id)
    return out, session_id
