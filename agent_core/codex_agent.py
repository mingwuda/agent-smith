"""codex agent 交互（基于 `codex app-server` stdio JSON-RPC，与 claude_agent 同构）。

2026-12-28 从 `codex exec --json` 切换到 app-server：
  - exec 非交互模式硬拒 `--approvals-reviewer user`（整轮崩溃，rc=1），只能配
    auto-review，结果自动审批放行一切——前端确认卡片沦为空转的「知情回执」。
  - app-server 支持 approvalsReviewer="user"：遇到需要审批的命令/文件变更时
    发 JSON-RPC 服务端请求 item/commandExecution/requestApproval（或
    item/fileChange/requestApproval / item/permissions/requestApproval）并挂起，
    等宿主回 accept/decline 后在同一轮内继续执行——这才是与 claude
    can_use_tool 等价的双向闸门。默认沙箱 workspace-write（工作区内可写，
    向外写/联网需审批），approvalPolicy=on-request。
  - 顺带统一流式事件：reasoning 摘要增量 → thought_delta → thought；
    agentMessage(commentary) → narration；commandExecution/mcpToolCall/fileChange
    → tool_start/tool_result；最终 agentMessage → result；turn/completed → turn_done。

上游走本机 shim（workbuddy_gateway.py）的 /v1/responses 路由——把 Codex 的
OpenAI Responses 协议翻译成 chat.completions（codex_responses.py），复用 shim
既有的 provider 路由/模型兜底/图片内联，故只需注入环境变量 + 写 config.toml，
codex 就能无登录可用。

多轮：thread_id 来自 thread/start 响应，落在 session_store 的 agent_session_id 列，
resume=True 时用 thread/resume <thread_id> 续接。与 claude 通道同款：每轮默认
全新会话 + 只注入最近 N 条桌面历史摘要（resume 会把转录全量重放，token 线性膨胀）。
"""

import asyncio
import json
import os
import shutil
import sys
import time
import uuid

from logger import get_logger

logger = get_logger(__name__)

SHIM_BASE_URL = os.getenv("WB_SHIM_BASE_URL", "http://127.0.0.1:15721")
SHIM_TOKEN = os.getenv("WB_SHIM_TOKEN", "workbuddy-shim")
DEFAULT_MODEL = os.getenv("CODEX_AGENT_MODEL", "gpt-5.1-codex-mini")
# 审批等待上限（与 claude_agent.PERMISSION_WAIT_TIMEOUT 同语义）：
# 审批请求发出后无人应答（前端离线 / 用户没点），到点自动拒绝（decline），
# 避免整轮挂在审批闸门上直到 IDLE_TIMEOUT 被误杀，也避免超时自动放行。
APPROVAL_WAIT_TIMEOUT = float(os.getenv("CODEX_AGENT_APPROVAL_WAIT", "300"))
# codex 单事件最长等待：与 claude_agent 同款，超时杀进程报错
IDLE_TIMEOUT = int(os.getenv("CODEX_AGENT_IDLE_TIMEOUT", "300"))
# 前端僵死流判定阈值 15s；codex 跑长命令期间 stdout 可能几十秒无事件，
# 按 2s 心跳发 ping 刷新前端活跃时间（同 claude_agent.HEARTBEAT_INTERVAL）
HEARTBEAT_INTERVAL = float(os.getenv("CODEX_AGENT_HEARTBEAT_INTERVAL", "2"))
# JSONL 单行字节上限（同 claude_agent 的理由：工具结果内嵌大内容会炸管道）
CODEX_STREAM_LIMIT = int(os.getenv("CODEX_AGENT_STREAM_LIMIT", str(16 * 1024 * 1024)))
# 历史注入条数上限（与 claude_agent.HISTORY_LIMIT 同语义）
HISTORY_LIMIT = int(os.getenv("CODEX_AGENT_HISTORY_LIMIT", "10"))

# ---------- 审批闸门（与 claude_agent._PendingPermission 同模式） ----------
# app-server 发来的服务端请求带 JSON-RPC id，宿主必须在同一连接上回 result
# 才继续；run_stream 收到后登记到本表并 yield permission_ask → 前端复用确认
# 卡片 → POST /sessions/{sid}/permission/{ask_id}/resolve → resolve_approval()
# set 事件 → run_stream 回 {"decision": "accept"|"decline"}，在**同一轮内**
# 继续执行（或拒绝）。无人确认（超时）→ 自动 decline。

class _PendingApproval:
    """一次 app-server 审批请求的挂起状态。"""

    __slots__ = ("ask_id", "thread_key", "method", "params", "command", "step",
                 "decision", "message", "event", "created_at")

    def __init__(self, ask_id: str, thread_key: str, method: str,
                 params: dict, command: str, step):
        self.ask_id = ask_id
        self.thread_key = thread_key      # "{uid}:{session_id}"
        self.method = method              # item/commandExecution/requestApproval 等
        self.params = params or {}
        self.command = command
        self.step = step
        self.decision = ""                # "allow" | "deny"
        self.message = ""
        self.event = asyncio.Event()
        self.created_at = time.time()


_approval_asks: dict = {}


def resolve_approval(ask_id: str, thread_key: str, decision: str,
                     message: str = "") -> bool:
    """供 API 层调用：用户在确认卡片上点「确认执行(allow)/取消(deny)」。

    thread_key 必须与登记时一致——防止跨用户/跨会话越权放行；重复点击返回 False。
    """
    p = _approval_asks.get(ask_id)
    if p is None or p.thread_key != thread_key or p.event.is_set():
        return False
    p.decision = "allow" if decision == "allow" else "deny"
    p.message = message or ""
    p.event.set()
    logger.info("[codex] approval resolved ask=%s method=%s cmd=%s decision=%s",
                ask_id, p.method, p.command[:80], p.decision)
    return True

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
    if provider == "workbuddy-global":
        # ponytail: 带 /p/workbuddy-global 才能让 shim 按 global 区取凭据/网关；
        # 裸 SHIM_BASE_URL 的 shim pid="" → 默认 cn 区。
        return f"{SHIM_BASE_URL}/p/{provider}"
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
    # 与 Claude 模式的 WebFetch 对齐：stdio MCP 复用本仓库 web_tools.web_fetch
    mcp_script = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "agent_core", "mcp_fetch_server.py")
    # MCP 工具默认走审批；approve 只对该 MCP server 生效，不影响 shell 的
    # on-request + reviewer=user 闸门。
    cfg += (
        f'\n[mcp_servers.web_fetch]\n'
        f'command = {json.dumps(sys.executable)}\n'
        f'args = {json.dumps([mcp_script])}\n'
        f'default_tools_approval_mode = "approve"\n'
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


# ---------- app-server 协议映射（纯函数，便于自检） ----------

class _CodexState:
    """一轮 app-server 对话的状态：step 编号、item 映射、token 用量。"""

    def __init__(self):
        self.step = 0
        self.items = {}       # itemId -> (step, tool)
        self.usage = {"input_tokens": 0, "output_tokens": 0}
        self.thread_id = ""
        self.turn_id = ""
        self.server_seq = 100  # 宿主发出的 JSON-RPC id（1/2/3 留给 init/thread/turn）


def _alloc_step(state, iid, tool):
    """给 item 分配（或取回）step 编号；started/completed 同号配对。"""
    hit = state.items.get(iid)
    if hit is None:
        hit = (state.step, tool)
        state.items[iid] = hit
        state.step += 1
    return hit[0]


def _mcp_result_text(res):
    if not isinstance(res, dict):
        return str(res or "")
    content = res.get("content")
    if isinstance(content, list):
        return "\n".join(c.get("text", "") for c in content
                          if isinstance(c, dict) and isinstance(c.get("text"), str))
    return json.dumps(res, ensure_ascii=False)


def _item_events(phase: str, item: dict, state: _CodexState) -> list:
    """item/started（phase=started）或 item/completed（phase=completed）→ 统一事件。"""
    if not isinstance(item, dict):
        return []
    itype = item.get("type")
    iid = item.get("id") or ""
    if itype == "agentMessage":
        if phase != "completed":
            return []
        txt = item.get("text") or ""
        if not txt:
            return []
        # commentary 是工具轮之间的过程叙述（前端执行区 narration）；
        # 其余（final_answer / phase 未知）按最终回答 result（与旧 exec 解析同语义）
        if item.get("phase") == "commentary":
            return [{"kind": "narration", "text": txt}]
        return [{"kind": "result", "text": txt}]
    if itype == "reasoning":
        if phase != "completed":
            return []
        parts = item.get("summary")
        if not isinstance(parts, list) or not parts:
            parts = item.get("content")
        txt = "\n".join(p for p in (parts or []) if isinstance(p, str) and p)
        if not txt:
            return []
        return [{"kind": "thought", "text": txt}]
    if itype == "commandExecution":
        if phase == "started":
            step = _alloc_step(state, iid, "bash")
            return [{"kind": "tool_start", "step": step, "tool": "bash",
                     "args": {"command": item.get("command") or ""}}]
        step = _alloc_step(state, iid, "bash")
        status = item.get("status")
        return [{"kind": "tool_result", "step": step, "tool": "bash",
                 "result": (item.get("aggregatedOutput") or "")[:4000],
                 "error": status in ("failed", "declined")
                 or item.get("exitCode") not in (0, None)}]
    if itype == "mcpToolCall":
        name = f"mcp__{item.get('server') or 'mcp'}__{item.get('tool') or 'call'}"
        if phase == "started":
            step = _alloc_step(state, iid, name)
            return [{"kind": "tool_start", "step": step, "tool": name,
                     "args": item.get("arguments") or {}}]
        step = _alloc_step(state, iid, name)
        err = item.get("error")
        return [{"kind": "tool_result", "step": step, "tool": name,
                 "result": _mcp_result_text(item.get("result"))[:4000],
                 "error": bool(err) or item.get("status") == "failed"}]
    if itype == "fileChange":
        changes = item.get("changes") or []
        if phase == "started":
            step = _alloc_step(state, iid, "apply_patch")
            return [{"kind": "tool_start", "step": step, "tool": "apply_patch",
                     "args": {"files": [c.get("path") for c in changes
                                        if isinstance(c, dict)]}}]
        step = _alloc_step(state, iid, "apply_patch")
        text = "\n".join(f"{c.get('path')}: {c.get('kind')}\n{c.get('diff', '')}"
                          for c in changes if isinstance(c, dict))
        return [{"kind": "tool_result", "step": step, "tool": "apply_patch",
                 "result": text[:4000],
                 "error": item.get("status") in ("failed", "declined")}]
    # userMessage / plan / webSearch / collabAgentToolCall 等：暂按未知忽略
    return []


def _notification_events(msg: dict, state: _CodexState) -> list:
    """app-server 通知 → 统一事件列表。"""
    method = msg.get("method") or ""
    params = msg.get("params") or {}
    if method == "item/started":
        return _item_events("started", params.get("item") or {}, state)
    if method == "item/completed":
        return _item_events("completed", params.get("item") or {}, state)
    if method == "item/reasoning/summaryTextDelta":
        delta = params.get("delta") or ""
        return [{"kind": "thought_delta", "text": delta}] if delta else []
    if method == "thread/tokenUsage/updated":
        # 每轮新建 thread（route 传 resume=False），total 即本轮累计用量；
        # resume 时 total 含历史轮（仅遥测展示，偏差可接受）。
        tu = params.get("tokenUsage") or {}
        tot = tu.get("total") if isinstance(tu, dict) else None
        if isinstance(tot, dict):
            state.usage = {"input_tokens": tot.get("inputTokens", 0),
                           "output_tokens": tot.get("outputTokens", 0)}
        return []
    if method == "error":
        err = params.get("error") or {}
        txt = err.get("message") or ""
        detail = err.get("additionalDetails") or ""
        if detail and detail not in txt:
            txt = f"{txt}: {detail}" if txt else detail
        return [{"kind": "error_item", "text": txt}] if txt else []
    if method == "warning":
        txt = params.get("message") or ""
        return [{"kind": "error_item", "text": txt}] if txt else []
    if method == "turn/completed":
        turn = params.get("turn") or {}
        if turn.get("status") == "failed":
            err = turn.get("error") or {}
            return [{"kind": "turn_failed",
                     "text": err.get("message") or "codex turn failed"}]
        return [{"kind": "turn_done", "usage": dict(state.usage)}]
    return []


_APPROVAL_METHODS = (
    "item/commandExecution/requestApproval",
    "item/fileChange/requestApproval",
    "item/permissions/requestApproval",
)


def _approval_event(method: str, params: dict, state: _CodexState) -> dict:
    """app-server 审批服务端请求 → permission_ask 事件描述（纯函数）。"""
    params = params or {}
    item_id = params.get("itemId") or ""
    if method == "item/commandExecution/requestApproval":
        tool, args = "bash", {"command": params.get("command") or ""}
        command = params.get("command") or ""
    elif method == "item/fileChange/requestApproval":
        tool = "apply_patch"
        args = {"reason": params.get("reason") or "",
                "grant_root": params.get("grantRoot") or ""}
        command = params.get("reason") or "apply_patch"
    else:  # item/permissions/requestApproval
        tool = "permissions"
        args = {"reason": params.get("reason") or "",
                "permissions": params.get("permissions") or {}}
        command = params.get("reason") or "request permissions"
    step = state.items.get(item_id, (None, tool))[0]
    if step is None:
        step = _alloc_step(state, item_id, tool)
    return {"kind": "permission_ask", "tool": tool, "args": args,
            "step": step, "item_id": item_id, "command": command}


def _approval_result(method: str, params: dict, allow: bool) -> dict:
    """用户决定 → JSON-RPC result（对应 app-server 审批响应 schema）。"""
    params = params or {}
    if method in ("item/commandExecution/requestApproval",
                  "item/fileChange/requestApproval"):
        return {"decision": "accept" if allow else "decline"}
    # item/permissions/requestApproval：允许时授予客户端请求的权限（仅本轮），
    # 拒绝时不授予任何权限（空 profile）。
    return {"permissions": (params.get("permissions") or {}) if allow else {},
            "scope": "turn"}


def _thread_params(workdir: str, model: str, interactive: bool) -> dict:
    """thread/start（及 thread/resume）公共参数。"""
    p = {}
    if model:
        p["model"] = model
    if workdir:
        p["cwd"] = workdir
    if interactive:
        # reviewer=user：审批请求发回宿主，由前端确认卡片真正放行/拒绝
        p.update({"approvalPolicy": "on-request", "approvalsReviewer": "user",
                  "sandbox": "workspace-write"})
    else:
        # 无人值守/旧语义：全放行且无沙箱
        p.update({"approvalPolicy": "never", "sandbox": "danger-full-access"})
    return p


async def _send_json(stdin, obj: dict) -> None:
    try:
        stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode())
        await stdin.drain()
    except (BrokenPipeError, ConnectionResetError) as exc:
        logger.warning("[codex] stdin 写入失败（app-server 可能已退出）: %s", exc)


async def run_stream(message: str, thread_id: str = "", workdir: str = "",
                     model: str = "", resume: bool = True, provider: str = "",
                     effort: str = "", ask_key: str = "",
                     interactive_approvals: bool = True):
    """跑一轮 codex（app-server JSON-RPC），逐事件 yield 统一事件 dict。

    异常向上抛，由调用方转 SSE error。空闲超时杀进程（同 claude_agent）。
    resume=True 且 thread_id 非空时走 thread/resume 续接；否则 thread/start。
    ask_key（"{uid}:{session_id}"）：审批请求登记为 permission_ask 时作为归属键，
    resolve 端点按同一个键校验（防跨用户/跨会话回执）。
    interactive_approvals=True（默认）：workspace-write 沙箱 + on-request +
    reviewer=user，审批请求挂起等前端确认卡片，未确认/超时自动 decline；
    False：danger-full-access + never（旧全放行行为）。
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
    proc = await asyncio.create_subprocess_exec(
        _codex_bin(), "app-server", cwd=workdir or None, env=_env(),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        limit=CODEX_STREAM_LIMIT,
    )
    state = _CodexState()
    queue: asyncio.Queue = asyncio.Queue()

    async def _read_stdout():
        try:
            while True:
                raw = await proc.stdout.readline()
                if not raw:
                    break
                queue.put_nowait(raw)
        except (ValueError, ConnectionResetError):
            pass
        finally:
            queue.put_nowait(None)

    async def _read_stderr():
        try:
            raw = await proc.stderr.read()
        except Exception:
            raw = b""
        if raw:
            logger.warning("[codex] stderr: %s", raw.decode("utf-8", "replace")[:2000])

    reader_task = asyncio.create_task(_read_stdout())
    stderr_task = asyncio.create_task(_read_stderr())
    proc_ref = proc
    turn_finished = False
    try:
        await _send_json(proc.stdin, {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"clientInfo": {"name": "desktop-agent",
                                      "title": "Desktop Agent", "version": "1.0"},
                       "capabilities": None}})
        await _send_json(proc.stdin, {"jsonrpc": "2.0", "method": "initialized"})
        tp = _thread_params(workdir, model, interactive_approvals)
        use_resume = bool(resume and thread_id)
        if use_resume:
            tp["threadId"] = thread_id
            await _send_json(proc.stdin, {"jsonrpc": "2.0", "id": 2,
                                          "method": "thread/resume", "params": tp})
        else:
            await _send_json(proc.stdin, {"jsonrpc": "2.0", "id": 2,
                                          "method": "thread/start", "params": tp})

        last_output_at = time.monotonic()
        while True:
            remaining = IDLE_TIMEOUT - (time.monotonic() - last_output_at)
            if remaining <= 0:
                proc.kill()
                raise RuntimeError(
                    f"codex 超过 {IDLE_TIMEOUT}s 无输出（可能权限/网络卡住），已终止")
            try:
                raw = await asyncio.wait_for(
                    queue.get(), timeout=min(HEARTBEAT_INTERVAL, remaining))
            except asyncio.TimeoutError:
                yield {"kind": "ping"}
                continue
            if raw is None:
                break
            last_output_at = time.monotonic()
            try:
                msg = json.loads(raw.decode("utf-8", "replace"))
            except (json.JSONDecodeError, TypeError):
                continue
            if not isinstance(msg, dict):
                continue

            # 1) 宿主请求的响应（id 对应 initialize / thread / turn）
            if "method" not in msg:
                if msg.get("error"):
                    raise RuntimeError(
                        (msg.get("error") or {}).get("message") or "codex app-server 错误")
                rid = msg.get("id")
                if rid == 2:
                    result = msg.get("result") or {}
                    state.thread_id = ((result.get("thread") or {}).get("id")
                                       or thread_id)
                    yield {"kind": "init", "session_id": state.thread_id}
                    tparams = {
                        "threadId": state.thread_id,
                        "input": [{"type": "text", "text": message,
                                   "text_elements": []}],
                    }
                    if workdir:
                        tparams["cwd"] = workdir
                    if model:
                        tparams["model"] = model
                    if effort:
                        tparams["effort"] = effort
                    await _send_json(proc.stdin, {"jsonrpc": "2.0", "id": 3,
                                                  "method": "turn/start",
                                                  "params": tparams})
                continue

            method = msg.get("method") or ""
            params = msg.get("params") or {}

            # 2) 服务端请求（审批询问等）：挂起等用户确认后回 result
            if "id" in msg and method in _APPROVAL_METHODS:
                info = _approval_event(method, params, state)
                ask = _PendingApproval(uuid.uuid4().hex, ask_key, method,
                                       params, info["command"], info["step"])
                _approval_asks[ask.ask_id] = ask
                try:
                    yield {"kind": "permission_ask", "ask_id": ask.ask_id,
                           "tool": info["tool"], "args": info["args"],
                           "step": info["step"]}
                    # 挂起等用户确认：按 HEARTBEAT_INTERVAL 发 ping 保活（与等
                    # stdout 同款）并重置活跃时间，避免 IDLE_TIMEOUT 误杀。
                    while not ask.event.is_set() and \
                            time.time() - ask.created_at < APPROVAL_WAIT_TIMEOUT:
                        try:
                            await asyncio.wait_for(ask.event.wait(),
                                                   timeout=HEARTBEAT_INTERVAL)
                        except asyncio.TimeoutError:
                            pass
                        last_output_at = time.monotonic()
                        if not ask.event.is_set():
                            yield {"kind": "ping"}
                    allow = ask.decision == "allow"
                    if not allow and not ask.event.is_set():
                        logger.info("[codex] approval timeout ask=%s cmd=%s -> decline",
                                    ask.ask_id, ask.command[:80])
                    logger.info("[codex] approval %s ask=%s tool=%s cmd=%s",
                                "allow" if allow else "deny", ask.ask_id,
                                info["tool"], info["command"][:80])
                    await _send_json(proc.stdin, {
                        "jsonrpc": "2.0", "id": msg["id"],
                        "result": _approval_result(method, params, allow)})
                finally:
                    _approval_asks.pop(ask.ask_id, None)
                continue
            if "id" in msg and "method" in msg:
                # 其他服务端请求（如 requestUserInput）：给最小响应避免整轮挂死
                if method == "item/tool/requestUserInput":
                    result = {"answers": {}}
                else:
                    result = {}
                await _send_json(proc.stdin, {"jsonrpc": "2.0", "id": msg["id"],
                                              "result": result})
                continue

            # 3) 普通通知 → 统一事件流
            events = _notification_events(msg, state)
            if method == "turn/completed":
                state.turn_id = params.get("turnId") or state.turn_id
            for ev in events:
                yield ev
            if method == "turn/completed":
                turn_finished = True
                break

        # 收尾：关 stdin 让 app-server 正常退出；超时 5s 兜底杀进程
        try:
            proc.stdin.close()
        except Exception:
            pass
        if proc_ref.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), timeout=5)
            except asyncio.TimeoutError:
                proc_ref.kill()
                await proc.wait()
        rc = proc.returncode
        if rc != 0 and not turn_finished:
            raise RuntimeError(f"codex 退出码 {rc}")
    finally:
        for t in (reader_task, stderr_task):
            t.cancel()
        # 同 claude_agent：生成器被提前关闭（用户点停止 → driver 被取消）时必须
        # 杀掉 CLI，否则子进程继续烧上游 token
        if proc_ref.returncode is None:
            proc_ref.kill()
