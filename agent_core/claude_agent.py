"""claude agent 交互（参考 ekko studio coding-agents 的 claude-code 接入）。

ponytail: 不搬 ekko 那套 ACP 长驻进程，用官方 CLI 的
`claude -p --output-format stream-json --verbose` 单次调用 + `--resume` 续接多轮。
本机 shim（workbuddy_gateway.py，15721）已把 Anthropic 协议转成 WorkBuddy 上游，
故只需注入环境变量，claude 就能无登录可用（check-claude-shim.sh 第 4 步同款）。

流式：stream-json 模式下 claude 逐事件输出（assistant 消息里的 text/thinking/
tool_use 块、user 消息里的 tool_result 块），本模块把事件解析成统一的
{kind, ...} 流，由路由层映射成前端 SSE 协议（token/thought/tool_start/tool_result）。
批处理模式（--output-format json）会吞掉全部中间过程——2026-12-06 实测用户反馈
「看不到执行轨迹、有时没结果」即此因：工具权限被拒时批处理空转数分钟无任何输出。

多轮：claude 的 session_id 从 stream-json 的 init 事件拿，
落在 session_store 的 agent_session_id 列，下次 --resume。
"""

import asyncio
import json
import os
import shutil

from logger import get_logger

logger = get_logger(__name__)

SHIM_BASE_URL = os.getenv("WB_SHIM_BASE_URL", "http://127.0.0.1:15721")
SHIM_TOKEN = os.getenv("WB_SHIM_TOKEN", "workbuddy-shim")
DEFAULT_MODEL = os.getenv("CLAUDE_AGENT_MODEL", "hy4-flash-free")
# claude 单事件最长等待：批处理下权限被拒会反复重试空转，超过即杀进程报错，
# 避免「有时候没结果」——用户侧至少能看到明确的超时错误而不是无限转圈。
IDLE_TIMEOUT = int(os.getenv("CLAUDE_AGENT_IDLE_TIMEOUT", "300"))
# stream-json 单行（一个 JSON 事件）的字节上限。asyncio 子进程管道默认 64KB，
# 超长行（如工具结果里内嵌大文件/图片 base64 的 tool_use 参数）会触发
# 「Separator is found, but chunk is longer than limit」ValueError 直接炸掉整轮对话。
# ponytail: 16MB 上限对 CLI 事件足够；再大的产物应走文件路径而非塞进 JSON 事件。
CLAUDE_STREAM_LIMIT = int(os.getenv("CLAUDE_AGENT_STREAM_LIMIT", str(16 * 1024 * 1024)))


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
    # Claude Code 对内置白名单外的模型名会发 unrecognized_model 警告并可能被上游
    # 判「模型不存在」(实测 400 code=1211)。按 ekko studio launch.sh 同款注入
    # CUSTOM_MODEL_OPTION + 三档位映射，让 CLI 认识该自定义模型（参考 ekko 的
    # custom_workbuddy/claude-code/runs/*/launch.sh）。
    env["ANTHROPIC_API_KEY"] = SHIM_TOKEN
    env["ANTHROPIC_CUSTOM_MODEL_OPTION"] = DEFAULT_MODEL
    env["ANTHROPIC_CUSTOM_MODEL_OPTION_NAME"] = "WorkBuddy Flash"
    env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] = DEFAULT_MODEL
    env["ANTHROPIC_DEFAULT_SONNET_MODEL"] = DEFAULT_MODEL
    env["ANTHROPIC_DEFAULT_OPUS_MODEL"] = DEFAULT_MODEL
    env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    env["CI"] = "1"
    # 服务以 root 运行时 claude 拒绝 --dangerously-skip-permissions（安全检查）。
    # IS_SANDBOX=1 是 CLI 为容器/沙箱场景提供的豁免开关（实测 2.1.337 生效）；
    # ekko 不需要它是因为容器内以非 root 跑。批处理模式下权限被拒会空转数分钟
    # （2026-12-06 用户实测「没结果」的根因之一），服务端无人值守必须自动放行。
    env["IS_SANDBOX"] = "1"
    return env


# 运行时 settings 文件：覆盖用户全局 ~/.claude/settings.json 里的 env。
# 实测坑：用户全局 settings.json 可能已设 ANTHROPIC_BASE_URL（如指向智谱），
# Claude Code 会用它覆盖进程环境变量 → 注入的 shim env 全部失效（请求打到智谱，
# 自定义模型 400「模型不存在」，shim 日志无记录即是此症）。--settings 的
# setting-sources 优先级高于用户全局，故把 shim env 也写进 settings 文件双保险。
_RUNTIME_SETTINGS = {
    "env": {
        "ANTHROPIC_BASE_URL": SHIM_BASE_URL,
        "ANTHROPIC_AUTH_TOKEN": SHIM_TOKEN,
        "ANTHROPIC_API_KEY": SHIM_TOKEN,
        "ANTHROPIC_MODEL": DEFAULT_MODEL,
        "ANTHROPIC_SMALL_FAST_MODEL": DEFAULT_MODEL,
        "ANTHROPIC_CUSTOM_MODEL_OPTION": DEFAULT_MODEL,
        "ANTHROPIC_CUSTOM_MODEL_OPTION_NAME": "WorkBuddy Flash",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": DEFAULT_MODEL,
        "ANTHROPIC_DEFAULT_SONNET_MODEL": DEFAULT_MODEL,
        "ANTHROPIC_DEFAULT_OPUS_MODEL": DEFAULT_MODEL,
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "API_TIMEOUT_MS": "600000",
    }
}
_SETTINGS_PATH = os.path.join(
    os.path.expanduser("~"), ".desktop_agent", "claude-agent-settings.json")


def _settings_file() -> str:
    os.makedirs(os.path.dirname(_SETTINGS_PATH), exist_ok=True)
    # 环境变量可能改（WB_SHIM_PORT/BASE_URL），每次调用前重写保持与 _env 一致
    with open(_SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump(_RUNTIME_SETTINGS, f, ensure_ascii=False, indent=2)
    return _SETTINGS_PATH


# ---------- stream-json 事件解析（纯函数，便于自检） ----------

def _block_events(blocks: list, step_counter: list) -> list:
    """把一个 assistant message 的 content 块数组解析成统一事件流。

    step_counter 是单元素列表（模拟可变计数器），跨块递增保证 tool_start/tool_result
    的 step 编号与前端 tool-card 对齐。
    """
    events = []
    for blk in blocks or []:
        btype = blk.get("type")
        if btype == "text":
            txt = (blk.get("text") or "").strip()
            if txt:
                events.append({"kind": "text", "text": txt})
        elif btype == "thinking":
            txt = (blk.get("thinking") or "").strip()
            if txt:
                events.append({"kind": "thought", "text": txt})
        elif btype == "tool_use":
            step = step_counter[0]
            step_counter[0] += 1
            events.append({
                "kind": "tool_start", "step": step,
                "tool": blk.get("name") or "unknown",
                "args": blk.get("input") if isinstance(blk.get("input"), dict) else {},
                "tool_use_id": blk.get("id") or "",
            })
        else:
            pass  # 未知块类型忽略（如 server_tool_use）
    return events


def _tool_result_events(content: list, step_counter: list, tool_names: dict) -> list:
    """把 user message 里的 tool_result 块解析成 tool_result 事件。

    tool_result.content 可能是 str 或块数组（[{type:text,text:...}]），统一取文本。
    step 用 tool_use_id 反查 tool_start 时登记的编号（前端卡片配对的关键）；
    反查不到时用计数器兜底递增（异常流不丢事件）。
    """
    events = []
    for blk in content or []:
        if blk.get("type") != "tool_result":
            continue
        rc = blk.get("content")
        if isinstance(rc, list):
            rc = "\n".join(
                b.get("text", "") for b in rc if isinstance(b, dict) and b.get("type") == "text")
        elif not isinstance(rc, str):
            rc = str(rc or "")
        tid = blk.get("tool_use_id", "")
        hit = tool_names.get(tid)
        step = hit[0] if hit else step_counter[0]
        if not hit:
            step_counter[0] += 1
        events.append({
            "kind": "tool_result", "step": step,
            "tool": hit[1] if hit else (tid or "unknown"),
            "tool_use_id": tid,
            "result": rc[:4000],  # ponytail: 截断防止单个结果撑爆 SSE/落盘
            "error": blk.get("is_error", False),
        })
    return events


def _parse_stream_line(line: str, step_counter: list, tool_names: dict) -> list:
    """解析 stream-json 的一行，返回统一事件列表。tool_names 记录 tool_use_id→工具名。"""
    line = line.strip()
    if not line.startswith("{"):
        return []
    try:
        data = json.loads(line)
    except (json.JSONDecodeError, TypeError):
        return []
    etype = data.get("type")
    if etype == "system" and data.get("subtype") == "init":
        sid = data.get("session_id") or ""
        return [{"kind": "init", "session_id": sid}] if sid else []
    if etype == "assistant":
        msg = data.get("message") or {}
        events = _block_events(msg.get("content") or [], step_counter)
        for ev in events:
            if ev["kind"] == "tool_start" and ev.get("tool_use_id"):
                tool_names[ev["tool_use_id"]] = (ev["step"], ev["tool"])
        return events
    if etype == "user":
        msg = data.get("message") or {}
        return _tool_result_events(msg.get("content") or [], step_counter, tool_names)
    if etype == "result":
        # 终态：is_error 标记失败；result 是最终文本
        return [{
            "kind": "result", "text": str(data.get("result") or ""),
            "is_error": bool(data.get("is_error", False)),
            "session_id": data.get("session_id") or "",
        }]
    return []  # stream_events / 其他控制事件忽略


def _mcp_flags(workdir: str) -> list:
    """把 desktop-agent 的 MCP 配置翻译成 claude 的 --mcp-config 参数。

    复用 tools.mcp_tools.build_effective_config（全局 config.mcp_servers + 项目
    .mcp.json 合并），与 desktop-agent 分支同一份工具来源；claude 侧用
    --strict-mcp-config 只认这里给的 server，不加载用户全局 ~/.claude.json 的，
    保证服务端行为确定。任何失败都降级为不挂载（聊天不因 MCP 配置问题中断）。
    """
    try:
        # ponytail: 惰性导入——langchain_core 较重，纯解析/自检场景不付这笔开销
        from tools.mcp_tools import build_effective_config
        servers = build_effective_config(workdir or "")
        mcp_servers = {}
        for s in servers or []:
            name = s.get("name", "")
            transport = (s.get("transport") or "stdio").lower()
            if not name:
                continue
            if transport in ("http", "https", "streamable",
                             "streamable_http", "streamable-http"):
                # HTTP 型（如 WeKnora MCP Server）：claude CLI 原生支持
                if not s.get("url"):
                    continue
                mcp_servers[name] = {
                    "type": "http", "url": s["url"],
                    "headers": {str(k): str(v)
                                for k, v in (s.get("headers") or {}).items()},
                }
            elif transport == "sse":
                if not s.get("url"):
                    continue
                mcp_servers[name] = {
                    "type": "sse", "url": s["url"],
                    "headers": {str(k): str(v)
                                for k, v in (s.get("headers") or {}).items()},
                }
            else:
                command = s.get("command", "")
                if not command:
                    continue
                mcp_servers[name] = {
                    "type": "stdio", "command": command,
                    "args": [str(a) for a in (s.get("args") or [])],
                    "env": {str(k): str(v) for k, v in (s.get("env") or {}).items()},
                }
        if not mcp_servers:
            return []
        logger.info("[claude] 挂载 %d 个 MCP server: %s",
                    len(mcp_servers), ", ".join(mcp_servers))
        return ["--strict-mcp-config", "--mcp-config",
                json.dumps({"mcpServers": mcp_servers}, ensure_ascii=False)]
    except Exception as exc:
        logger.warning("[claude] MCP 配置加载失败，本次不挂载: %s", exc)
        return []


def _build_cmd(message: str, session_id: str, model: str, workdir: str = "") -> list:
    """构造 claude CLI 命令。stream-json 必须配 --verbose（CLI 硬性要求）。

    --resume 必须保持在最后（check_claude_stream_parse 断言 cmd[-2:]）。
    """
    cmd = ["claude", "-p", message,
           "--output-format", "stream-json", "--verbose",
           "--dangerously-skip-permissions",
           "--settings", _settings_file(),
           "--model", model or DEFAULT_MODEL]
    cmd += _mcp_flags(workdir)
    if session_id:
        cmd += ["--resume", session_id]
    return cmd


async def run_stream(message: str, session_id: str = "", workdir: str = "",
                     model: str = ""):
    """跑一轮 claude，逐事件 yield 统一事件 dict；最后 yield {"kind": "result", ...}。

    异常向上抛，由调用方转 SSE error。空闲超时（IDLE_TIMEOUT 秒无任何 stdout 行）
    时杀进程并抛 RuntimeError，避免批处理式空转导致「没结果」。
    """
    cmd = _build_cmd(message, session_id, model, workdir)
    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=workdir or None, env=_env(workdir),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        limit=CLAUDE_STREAM_LIMIT,
    )
    step_counter = [0]
    tool_names = {}  # tool_use_id -> 工具名（tool_result 事件反查用）
    native_id = session_id

    async def _read_stderr():
        # ponytail: stderr 只做排障日志，不解析；并发读避免管道缓冲塞死
        raw = await proc.stderr.read()
        if raw:
            logger.warning("[claude] stderr: %s", raw.decode("utf-8", "replace")[:2000])

    stderr_task = asyncio.create_task(_read_stderr())
    try:
        while True:
            line_task = asyncio.ensure_future(proc.stdout.readline())
            done, _ = await asyncio.wait({line_task}, timeout=IDLE_TIMEOUT)
            if not done:
                line_task.cancel()
                proc.kill()
                raise RuntimeError(
                    f"claude 超过 {IDLE_TIMEOUT}s 无输出（可能权限/网络卡住），已终止")
            try:
                raw = await line_task
            except ValueError:
                # 单行超过 CLAUDE_STREAM_LIMIT（如工具结果内嵌超大 base64）。
                # asyncio 在「已找到换行符但超限」时会把该行整体从缓冲区丢弃，
                # 这里跳过该事件继续读，保住整轮对话而不是直接报错中断。
                logger.warning("[claude] 单行事件超过 %d 字节，已跳过", CLAUDE_STREAM_LIMIT)
                continue
            if not raw:  # EOF
                break
            line = raw.decode("utf-8", "replace")
            for ev in _parse_stream_line(line, step_counter, tool_names):
                if ev["kind"] == "init":
                    native_id = ev["session_id"]
                yield ev
        await proc.wait()
        rc = proc.returncode
        if rc != 0:
            raise RuntimeError(f"claude 退出码 {rc}")
    finally:
        stderr_task.cancel()


async def run(message: str, session_id: str = "", workdir: str = "", model: str = "") -> tuple:
    """兼容旧接口：跑一轮 claude，返回 (文本, 新 session_id)。内部走 run_stream。"""
    text = ""
    new_sid = session_id
    async for ev in run_stream(message, session_id, workdir, model):
        if ev["kind"] == "init":
            new_sid = ev["session_id"] or new_sid
        elif ev["kind"] == "result":
            text = ev["text"]
            new_sid = ev["session_id"] or new_sid
    return text, new_sid
