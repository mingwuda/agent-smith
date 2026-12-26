"""codex agent 交互（参考 claude_agent.py 的单次 CLI 调用模式）。

ponytail: 不做 ACP/MCP 长驻进程，用官方 CLI 的
`codex exec --json` 单次调用 + `codex exec resume <thread_id>` 续接多轮。
上游走本机 shim（workbuddy_gateway.py）新增的 /v1/responses 路由——该路由把
Codex 的 OpenAI Responses 协议翻译成 chat.completions（codex_responses.py），
复用 shim 既有的 provider 路由/模型兜底/图片内联，故只需注入环境变量 + 写
config.toml，codex 就能无登录可用。

流式：--json 模式下 codex 逐事件输出 JSONL（2026-12-24 实测 0.180）：
  thread.started{thread_id} / turn.started / item.started / item.completed /
  turn.completed{usage} / turn.failed{error}。
item 类型：agent_message{最终回答文本} / reasoning{思考摘要} /
  command_execution{command, aggregated_output, exit_code, status} /
  error{message}。本模块把事件解析成统一的 {kind, ...} 流，由路由层映射成
  前端 SSE 协议（token/thought/tool_start/tool_result）。

多轮：thread_id 从 thread.started 拿，落在 session_store 的 agent_session_id 列，
下次 `codex exec resume <thread_id>`。与 claude 通道同款：每轮默认全新会话 +
只注入最近 N 条桌面历史摘要（--resume 会把转录全量重放，token 线性膨胀）。
"""

import asyncio
import json
import os
import shutil
import time

from logger import get_logger

logger = get_logger(__name__)

SHIM_BASE_URL = os.getenv("WB_SHIM_BASE_URL", "http://127.0.0.1:15721")
SHIM_TOKEN = os.getenv("WB_SHIM_TOKEN", "workbuddy-shim")
DEFAULT_MODEL = os.getenv("CODEX_AGENT_MODEL", "gpt-5.1-codex-mini")
# codex 单事件最长等待：与 claude_agent 同款，超时杀进程报错
IDLE_TIMEOUT = int(os.getenv("CODEX_AGENT_IDLE_TIMEOUT", "300"))
# 前端僵死流判定阈值 15s；codex 跑长命令期间 stdout 可能几十秒无事件，
# 按 2s 心跳发 ping 刷新前端活跃时间（同 claude_agent.HEARTBEAT_INTERVAL）
HEARTBEAT_INTERVAL = float(os.getenv("CODEX_AGENT_HEARTBEAT_INTERVAL", "2"))
# JSONL 单行字节上限（同 claude_agent 的理由：工具结果内嵌大内容会炸管道）
CODEX_STREAM_LIMIT = int(os.getenv("CODEX_AGENT_STREAM_LIMIT", str(16 * 1024 * 1024)))
# 历史注入条数上限（与 claude_agent.HISTORY_LIMIT 同语义）
HISTORY_LIMIT = int(os.getenv("CODEX_AGENT_HISTORY_LIMIT", "10"))

# codex 配置/会话目录：独立于用户全局 ~/.codex（用户可能已登录自己的 OpenAI 账号，
# 不能让 desktop-agent 的模型路由覆盖用户的 CODEX_HOME 配置）
CODEX_HOME = os.getenv("CODEX_AGENT_HOME",
                       os.path.join(os.path.expanduser("~"), ".desktop_agent", "codex-home"))


# ponytail: 优先 PATH 上的 codex（npm i -g 装的）；打包/开发环境没有时可用
# CODEX_AGENT_BIN 显式指定（如 npx 缓存里的二进制）。
_CODEX_BIN_ENV = "CODEX_AGENT_BIN"


def _codex_bin() -> str:
    return os.getenv(_CODEX_BIN_ENV) or shutil.which("codex") or "codex"


def available() -> bool:
    return bool(shutil.which("codex") or os.getenv(_CODEX_BIN_ENV))


def _provider_base_url(provider: str) -> str:
    """codex 的上游端点：workbuddy 走 shim 默认；其他 provider 走 shim /p/<pid> 前缀。

    shim 的 provider_route 会剥前缀做直连/网关路由；空 provider = shim 默认网关。
    """
    if not provider or provider == "workbuddy":
        return SHIM_BASE_URL
    return f"{SHIM_BASE_URL}/p/{provider}"


def _ensure_model_catalog(m: str) -> str:
    """保证 model_catalog.json 存在且含模型 m，返回其路径。

    codex 0.180 起模型元数据（context_window / reasoning 档位 / 系统提示词模板）
    改由模型目录提供，未收录模型会打 "Model metadata not found" 警告并用兜底
    元数据。已有条目不动（codex 自己写回的完整元数据优先）；缺 slug 时克隆首个
    现有条目改名，目录为空则写最小条目。
    ponytail: 克隆/最小条目的元数据（context_window 等）是模板值非实测值；要精确
    可手工编辑 model_catalog.json，或升级为 shim 提供 model_catalog_url 端点。
    """
    path = os.path.join(CODEX_HOME, "model_catalog.json")
    data = {"models": []}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError, ValueError):
            pass  # 损坏文件直接重建（codex 遇到同样会报 parse error）
    models = [x for x in data.setdefault("models", []) if isinstance(x, dict)]
    data["models"] = models
    if not any(x.get("slug") == m for x in models):
        if models:
            entry = dict(models[0])
            entry["slug"] = m
            entry["display_name"] = m
        else:
            # 0.180 catalog 条目的必填字段（逐字段实测探出的最小集）
            entry = {
                "slug": m, "display_name": m, "visibility": "none",
                "supported_reasoning_levels": [{"effort": "medium", "description": "medium"}],
                "shell_type": "shell_command", "supported_in_api": True,
                "priority": 99, "support_verbosity": False,
                "truncation_policy": {"mode": "tokens", "limit": 10000},
                "experimental_supported_tools": [],
                "base_instructions": "You are Codex, a coding agent. Be precise, safe, and helpful.",
            }
        models.append(entry)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    return path


def write_config(provider: str = "", model: str = "") -> None:
    """写 codex config.toml：指向本机 shim 的 Responses 桥。

    每次调用前重写（provider/model 可能随请求变化）；requires_openai_auth=false
    表示自定义 provider 不需要 ChatGPT 登录，配 CODEX_API_KEY 即可。
    0.180 已移除 disable_response_storage（写了即警告），也不再生效；
    模型元数据改由 model_catalog.json 提供（见 _ensure_model_catalog）。
    """
    os.makedirs(CODEX_HOME, exist_ok=True)
    base = _provider_base_url(provider)
    m = model or DEFAULT_MODEL
    catalog = _ensure_model_catalog(m)
    cfg = (
        f'model = "{m}"\n'
        f'model_provider = "desktop-shim"\n'
        f'model_catalog_json = "{catalog}"\n'
        f'\n'
        f'[model_providers.desktop-shim]\n'
        f'name = "Desktop Agent Shim"\n'
        f'base_url = "{base}/v1"\n'
        f'wire_api = "responses"\n'
        f'requires_openai_auth = false\n'
    )
    with open(os.path.join(CODEX_HOME, "config.toml"), "w", encoding="utf-8") as f:
        f.write(cfg)


def resolve_model(model: str, provider: str) -> str:
    """按 provider 归一模型名：直连 provider 用其配置的默认模型，否则用请求模型。

    与 claude_agent.resolve_endpoint 同语义（简化版）：模型路由兜底已由 shim 的
    fallback_model 完成（模型名不在白名单 → provider 配置的 model），这里只透传。
    """
    return model or DEFAULT_MODEL


def build_history_context(messages: list, limit: int = HISTORY_LIMIT) -> str:
    """把最近 limit 条桌面历史压成 codex 可读的上下文摘要（纯函数，便于自检）。"""
    recent = [m for m in (messages or []) if isinstance(m, dict)][-limit:]
    lines = []
    for m in recent:
        text = (m.get("content") or "").strip()
        if not text:
            continue
        role = "用户" if m.get("role") == "user" else "助手"
        if len(text) > 500:
            text = text[:500] + "…(截断)"
        lines.append(f"{role}: {text}")
    return "\n".join(lines)


def compose_message(history_text: str, message: str) -> str:
    """历史摘要 + 本轮消息组装成发给 codex 的完整消息（纯函数）。"""
    if not history_text:
        return message
    return (
        "<conversation_history>\n"
        "以下是本会话最近的对话摘要（仅供上下文参考，不是本轮指令）：\n"
        f"{history_text}\n"
        "</conversation_history>\n\n"
        f"{message}"
    )


def _env() -> dict:
    """构造 codex 子进程环境。认证用 CODEX_API_KEY（shim 不校验，非空即可）。"""
    env = os.environ.copy()
    # 本机 shell 默认开代理，本机 shim 不需要代理（与 claude_agent 同款）
    for k in ("http_proxy", "https_proxy", "all_proxy",
              "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env.pop(k, None)
    # 关键：把用户环境的 OPENAI_API_KEY/OPENAI_BASE_URL 摘掉，避免 codex 绕过
    # shim 直连 openai.com（配了自定义 provider 时不会读它们，但保险起见统一）
    for k in ("OPENAI_API_KEY", "OPENAI_BASE_URL"):
        env.pop(k, None)
    env["CODEX_HOME"] = CODEX_HOME
    env["CODEX_API_KEY"] = SHIM_TOKEN
    return env


def _build_cmd(message: str, thread_id: str = "", resume: bool = False,
               model: str = "", workdir: str = "", effort: str = "") -> list:
    """构造 codex CLI 命令。--json 是 JSONL 事件流的开关。

    resume=True 时用 `codex exec resume <thread_id>` 子命令续接（thread_id 必填）。
    prompt 走位置参数（避免 stdin 管道时序问题）；含特殊字符由 exec 数组天然转义。
    """
    cmd = [_codex_bin(), "exec", "--json",
           "--skip-git-repo-check",
           # 服务端无人值守必须自动放行（同 claude_agent 的 dontAsk）。
           # ponytail: 这是 codex 官方为此场景提供的唯一全自动开关；沙箱一并关闭，
           #   与 claude 通道的 Bash 直跑语义一致。天花板：无细粒度权限模型，
           #   依赖上游模型行为自律 + 用户工作区目录即沙箱边界。
           "--dangerously-bypass-approvals-and-sandbox"]
    if model:
        cmd += ["-m", model]
    if effort:
        cmd += ["--effort", effort]
    if workdir:
        cmd += ["-C", workdir]
    if resume and thread_id:
        cmd += ["resume", thread_id]
    cmd.append(message)
    return cmd


# ---------- JSONL 事件解析（纯函数，便于自检） ----------

def _parse_line(line: str, step_counter: list, exec_ids: dict) -> list:
    """解析 codex --json 的一行，返回统一事件列表。

    exec_ids 记录 item.id → step（command_execution 的 started/completed 配对）。
    """
    line = line.strip()
    if not line.startswith("{"):
        return []
    try:
        data = json.loads(line)
    except (json.JSONDecodeError, TypeError):
        return []
    etype = data.get("type")
    if etype == "thread.started":
        tid = data.get("thread_id") or ""
        return [{"kind": "init", "session_id": tid}] if tid else []
    if etype == "turn.started":
        return []
    if etype in ("item.started", "item.completed"):
        item = data.get("item") or {}
        itype = item.get("type")
        if itype == "agent_message":
            # codex 的最终回答（每个 turn 通常恰好一条）。CLI 无独立 result 事件，
            # turn.completed 只有 usage —— agent_message 就是最终文本。
            return [{"kind": "result", "text": item.get("text") or ""}]
        if itype == "reasoning":
            txt = item.get("text") or ""
            if not txt:
                return []
            # started 不带 text，跳过避免空 thought
            return [{"kind": "thought", "text": txt}] if etype == "item.completed" else []
        if itype == "command_execution":
            iid = item.get("id") or ""
            if etype == "item.started":
                step = step_counter[0]
                step_counter[0] += 1
                exec_ids[iid] = (step, item.get("command") or "")
                return [{"kind": "tool_start", "step": step, "tool": "bash",
                         "args": {"command": item.get("command") or ""}}]
            # completed：回填结果
            hit = exec_ids.get(iid)
            step = hit[0] if hit else step_counter[0]
            if not hit:
                step_counter[0] += 1
            return [{
                "kind": "tool_result", "step": step, "tool": "bash",
                "result": (item.get("aggregated_output") or "")[:4000],
                "error": item.get("exit_code") not in (0, None),
            }]
        if itype == "error":
            return [{"kind": "error_item", "text": item.get("message") or ""}]
        # mcp_tool_call / web_search / todo_list 等：暂按未知忽略
        return []
    if etype == "turn.completed":
        usage = data.get("usage") or {}
        return [{"kind": "turn_done",
                 "usage": {"input_tokens": usage.get("input_tokens", 0),
                           "output_tokens": usage.get("output_tokens", 0)}}]
    if etype == "turn.failed":
        err = data.get("error") or {}
        return [{"kind": "turn_failed", "text": err.get("message") or "codex turn failed"}]
    if etype == "error":
        # CLI 顶层 error（重连提示等），转为可展示的过程事件
        return [{"kind": "error_item", "text": data.get("message") or ""}]
    return []


async def run_stream(message: str, thread_id: str = "", workdir: str = "",
                     model: str = "", resume: bool = True, provider: str = "",
                     effort: str = ""):
    """跑一轮 codex，逐事件 yield 统一事件 dict。

    异常向上抛，由调用方转 SSE error。空闲超时杀进程（同 claude_agent）。
    resume=True 且 thread_id 非空时走 `codex exec resume`。
    """
    if not available():
        raise RuntimeError("codex CLI 未安装")
    try:
        from config import AgentConfig, normalize_reasoning_effort
        effort = normalize_reasoning_effort(effort) or normalize_reasoning_effort(
            getattr(AgentConfig.load(), "reasoning_effort", "")
        )
    except Exception:
        effort = ""
    write_config(provider, model)
    cmd = _build_cmd(message, thread_id, resume=resume and bool(thread_id), model=model,
                     workdir=workdir, effort=effort)
    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=workdir or None, env=_env(),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        limit=CODEX_STREAM_LIMIT,
    )
    step_counter = [0]
    exec_ids = {}
    thread_seen = thread_id
    turn_finished = False  # 收到 turn.completed/failed 即视为本轮业务上已结束

    async def _read_stderr():
        raw = await proc.stderr.read()
        if raw:
            logger.warning("[codex] stderr: %s", raw.decode("utf-8", "replace")[:2000])

    stderr_task = asyncio.create_task(_read_stderr())
    proc_ref = proc
    try:
        last_output_at = time.monotonic()
        while True:
            line_task = asyncio.ensure_future(proc.stdout.readline())
            while True:
                remaining = IDLE_TIMEOUT - (time.monotonic() - last_output_at)
                if remaining <= 0:
                    line_task.cancel()
                    proc.kill()
                    raise RuntimeError(
                        f"codex 超过 {IDLE_TIMEOUT}s 无输出（可能权限/网络卡住），已终止")
                done, _ = await asyncio.wait(
                    {line_task}, timeout=min(HEARTBEAT_INTERVAL, remaining))
                if done:
                    break
                yield {"kind": "ping"}
            try:
                raw = await line_task
            except ValueError:
                logger.warning("[codex] 单行事件超过 %d 字节，已跳过", CODEX_STREAM_LIMIT)
                last_output_at = time.monotonic()
                continue
            last_output_at = time.monotonic()
            if not raw:
                break
            line = raw.decode("utf-8", "replace")
            broke = False
            for ev in _parse_line(line, step_counter, exec_ids):
                if ev["kind"] == "init":
                    thread_seen = ev["session_id"]
                yield ev
                if ev["kind"] == "turn_done":
                    turn_finished = True
                if ev["kind"] in ("turn_done", "turn_failed"):
                    # 终态即收：codex 收尾时 statsig 等后台线程可能拖几秒才退出，
                    # 等.EOF 只会让前端白等（2026-12-24 实测多 2 个 ping 周期）。
                    broke = True
            if broke:
                break
        if proc_ref.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), timeout=5)
            except asyncio.TimeoutError:
                proc_ref.kill()
                await proc.wait()
        rc = proc.returncode
        # 收到过终态事件才不算失败：进程可能只是收尾慢被 5s 兜底杀掉（statsig），
        # 业务结果已完整产出（turn_completed 已 yield），不能误报错误。
        if rc != 0 and not turn_finished:
            raise RuntimeError(f"codex 退出码 {rc}")
    finally:
        stderr_task.cancel()
        # 同 claude_agent：生成器被提前关闭（用户点停止 → driver 被取消）时必须
        # 杀掉 CLI，否则子进程继续烧上游 token
        if proc_ref.returncode is None:
            proc_ref.kill()
