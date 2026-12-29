"""DeepSeek Harness（dsh）agent 通道：`dsh --profile acp` stdio JSON-RPC。

与 claude_agent / codex_agent 同构（统一事件流 → 路由层 _cli_stream → SSE）。

- 入口：`dsh --profile acp`（ACP v1 stdio JSON-RPC）；每轮起一个子进程，
  session/new → 可选 set_config_option → session/prompt → 收到 prompt 响应后
  session/close + 关 stdin 退出（与 codex app-server 同款）。
- 上游路由：走本机 shim 的 /p/<pid> 前缀（OpenAI 兼容 chat-completions），
  dsh 的 `deepseek-official` 适配器读环境变量 DEEPSEEK_BASE_URL / DEEPSEEK_API_KEY，
  provider_route 现读 config.json 转发（与 codex_agent 同机制）。
- 隔离：独立 DSH_HOME（~/.desktop_agent/dsh-home），不读写用户自己的 ~/.dsh。
- 补丁：dsh 默认组合挂载 attachment-local（依赖 sharp，常缺平台二进制导致整树
  起不来）→ 启动参数 --patch 禁用它；并把当前请求的模型写入 llm-deepseek 的
  模型目录（ACP set_config_option 只接受目录里公布过的模型）。
- 权限：DSH_PERMISSION_MODE=danger-full-access（CLI 通道无人审批语义；dsh 的
  workspace-write 沙箱在无 bwrap/landlock 的机器上会拒跑命令）。若上游/配置仍发起
  审批，session/request_permission 映射为 permission_ask，前端确认卡片复用
  /sessions/{sid}/permission/{ask_id}/resolve → resolve_approval()。
- 事件映射：agent_message_chunk → narration（同 messageId 累计替换，最终回答取
  最后一条 assistant 消息）；agent_thought_chunk → thought_delta；tool_call →
  tool_start；tool_call_update → tool_result；prompt 响应 → result。
"""

import asyncio
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid

from logger import get_logger

logger = get_logger(__name__)

SHIM_BASE_URL = os.getenv("WB_SHIM_BASE_URL", "http://127.0.0.1:15721")
SHIM_TOKEN = os.getenv("WB_SHIM_TOKEN", "workbuddy-shim")
DEFAULT_MODEL = os.getenv("DSH_AGENT_MODEL", "deepseek-v4-flash")
_DSH_BIN_ENV = "DSH_AGENT_BIN"
_DSH_HOME_ENV = "DSH_AGENT_HOME"
DSH_STREAM_LIMIT = int(os.getenv("DSH_AGENT_STREAM_LIMIT", str(16 * 1024 * 1024)))
IDLE_TIMEOUT = int(os.getenv("DSH_AGENT_IDLE_TIMEOUT", "300"))
HEARTBEAT_INTERVAL = float(os.getenv("DSH_AGENT_HEARTBEAT_INTERVAL", "2"))
HISTORY_LIMIT = int(os.getenv("DSH_AGENT_HISTORY_LIMIT", "10"))
PERMISSION_WAIT_TIMEOUT = float(os.getenv("DSH_AGENT_PERMISSION_WAIT", "600"))

# 独立 DSH home：不读写用户的 ~/.dsh（profile/凭据/会话目录隔离）
DSH_HOME = os.getenv(_DSH_HOME_ENV,
                     os.path.join(os.path.expanduser("~"), ".desktop_agent", "dsh-home"))

# 应用层思考档位 → dsh ACP reasoning_effort 枚举（off | low | high | max）
_EFFORT_MAP = {"none": "off", "minimal": "off", "low": "low", "medium": "high",
               "high": "high", "xhigh": "max", "max": "max", "off": "off"}


def _node_ok(path: str) -> bool:
    """dsh 用了 node:util 的 parseEnv（Node 20.12+）。校验候选 node 可运行且够新。"""
    if not path or not os.path.isfile(path):
        return False
    try:
        out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=5)
    except Exception:
        return False
    m = re.search(r"v?(\d+)\.(\d+)", (out.stdout or "") + (out.stderr or ""))
    return bool(m) and (int(m.group(1)), int(m.group(2))) >= (20, 12)


def find_node_bin() -> str:
    """找一个 >=20.12 的 node。系统默认 node 可能还是 18（dsh 一启动就 SyntaxError），
    按显式环境变量 → nvm 版本（新→旧）→ PATH/常见路径 的顺序探测。"""
    if _NODE_BIN_CACHE:
        return _NODE_BIN_CACHE[0]
    cands = []
    explicit = os.getenv("DSH_AGENT_NODE", "")
    if explicit:
        cands.append(explicit)
    for base in (os.path.expanduser("~/.nvm/versions/node"), "/usr/local/nvm/versions/node"):
        found = glob.glob(os.path.join(base, "v*", "bin", "node"))
        cands.extend(sorted(found, key=_node_version_key, reverse=True))
    p = shutil.which("node")
    if p:
        cands.append(p)
    cands.extend(["/opt/homebrew/bin/node", "/usr/local/bin/node"])
    seen = set()
    for p in cands:
        if p and p not in seen:
            seen.add(p)
            if _node_ok(p):
                _NODE_BIN_CACHE[:] = [p]
                return p
    return ""


def _node_version_key(path: str) -> tuple:
    m = re.search(r"/v(\d+)\.(\d+)", path)
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


# 探测结果缓存：同一进程里 node 位置稳定，避免每次检测/启动都起子进程
_NODE_BIN_CACHE: list[str] = []


def runtime_env(env: dict | None = None) -> dict:
    """给 dsh 子进程/版本检测用的环境：把兼容 node 所在目录前置到 PATH。

    `/usr/local/bin/dsh` 的 shebang 是 `#!/usr/bin/env node`，PATH 上的 node 若是
    18 会直接 SyntaxError；前置 nvm 的 node 22 目录即可让 dsh 用对解释器。
    """
    out = dict(env if env is not None else os.environ)
    node = find_node_bin()
    if node:
        d = os.path.dirname(node)
        out["PATH"] = d + os.pathsep + out.get("PATH", "")
    return out


def available() -> bool:
    return bool(shutil.which("dsh") or os.getenv(_DSH_BIN_ENV))


def _dsh_bin() -> str:
    return os.getenv(_DSH_BIN_ENV) or shutil.which("dsh") or "dsh"


def _provider_base_url(provider: str) -> str:
    """dsh deepseek-official 适配器 baseURL：走本机 shim 的 provider 前缀。

    provider_route 会剥 /p/<pid> 前缀按 config.json 路由；空/workbuddy 走 shim
    默认 GATEWAY。chat-completions 适配器会再拼 /chat/completions。
    """
    if provider == "workbuddy-global":
        return f"{SHIM_BASE_URL}/p/{provider}/v1"
    if not provider or provider == "workbuddy":
        return f"{SHIM_BASE_URL}/v1"
    return f"{SHIM_BASE_URL}/p/{provider}/v1"


def _dsh_effort(effort: str) -> str:
    return _EFFORT_MAP.get((effort or "").strip().lower(), "")


def _patch_content(model: str) -> str:
    """dsh 补丁：禁 attachment-local（sharp 依赖）；把本次模型加进 llm-deepseek 目录。"""
    lines = [
        "- id: attachment-local",
        "  disabled: true",
    ]
    m = model or DEFAULT_MODEL
    lines += [
        "- id: llm-deepseek",
        "  config:",
        "    models:",
        f"      - id: {json.dumps(m)}",
        f"        name: {json.dumps(m)}",
    ]
    return "\n".join(lines) + "\n"


def _write_patch(model: str) -> str:
    """按模型写独立补丁文件（文件名含模型，避免并发不同模型的请求互相覆盖）。"""
    d = os.path.join(DSH_HOME, "patches")
    os.makedirs(d, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", model or DEFAULT_MODEL)
    path = os.path.join(d, f"desktop-agent-{safe}.yml")
    content = _patch_content(model)
    try:
        cur = open(path, encoding="utf-8").read()
    except OSError:
        cur = ""
    if cur != content:
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
    return path


def _env(base_url: str = "") -> dict:
    """dsh 子进程环境：隔离 DSH_HOME，注入 deepseek 端点与 shim 占位 key。"""
    env = os.environ.copy()
    for k in ("http_proxy", "https_proxy", "all_proxy",
              "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env.pop(k, None)
    env = runtime_env(env)
    env["DSH_HOME"] = DSH_HOME
    env["DSH_PERMISSION_MODE"] = "danger-full-access"
    env["DEEPSEEK_API_KEY"] = SHIM_TOKEN
    env["DEEPSEEK_BASE_URL"] = base_url or _provider_base_url("")
    return env


def _mcp_servers() -> list:
    """复用 codex 通道的 stdio web_fetch MCP（与 claude 的 WebFetch 能力对齐）。"""
    try:
        script = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "agent_core", "mcp_fetch_server.py")
        if not os.path.isfile(script):
            return []
        return [{"name": "web_fetch", "command": os.path.abspath(sys.executable),
                 "args": [script], "env": []}]
    except Exception:
        return []


# ---------- ACP 事件状态/纯函数映射 ----------

class _DshState:
    def __init__(self):
        self.step = 0
        self.tools = {}          # toolCallId -> (step, tool, rawInput)
        self.answer_by_mid = {}  # messageId -> 累计文本
        self.answer_order = []
        self.thought_parts = []
        self.session_id = ""


def _alloc_step(state: _DshState, cid: str, tool: str, raw_input=None) -> int:
    hit = state.tools.get(cid)
    if hit is None:
        hit = (state.step, tool, raw_input if isinstance(raw_input, dict) else {})
        state.tools[cid] = hit
        state.step += 1
    elif raw_input and not hit[2]:
        state.tools[cid] = (hit[0], hit[1], raw_input)
    return hit[0]


def _content_text(content) -> str:
    """ACP ContentBlock / ToolCallContent 列表 → 纯文本。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for c in content:
            if not isinstance(c, dict):
                continue
            if c.get("type") == "content":
                out.append(_content_text(c.get("content")))
            elif c.get("type") == "text":
                out.append(str(c.get("text") or ""))
        return "\n".join(x for x in out if x)
    if isinstance(content, dict):
        return _content_text([content])
    return ""


def _update_events(update: dict, state: _DshState) -> list:
    """ACP session/update → 统一事件列表。纯函数，便于自检。"""
    if not isinstance(update, dict):
        return []
    kind = update.get("sessionUpdate")
    if kind == "agent_thought_chunk":
        txt = _content_text(update.get("content"))
        if not txt:
            return []
        state.thought_parts.append(txt)
        return [{"kind": "thought_delta", "text": txt}]
    if kind == "agent_message_chunk":
        txt = _content_text(update.get("content"))
        if not txt:
            return []
        mid = str(update.get("messageId") or "")
        if mid not in state.answer_by_mid:
            state.answer_order.append(mid)
            state.answer_by_mid[mid] = ""
        state.answer_by_mid[mid] += txt
        # 带 id 的 narration：前端按 id 整块替换，兼容流式 delta 与整块提交两种形态
        ev = {"kind": "narration", "text": state.answer_by_mid[mid]}
        if mid:
            ev["id"] = mid
        return [ev]
    if kind == "tool_call":
        cid = update.get("toolCallId") or ""
        tool = update.get("title") or "tool"
        raw = update.get("rawInput") if isinstance(update.get("rawInput"), dict) else {}
        step = _alloc_step(state, cid, tool, raw)
        return [{"kind": "tool_start", "step": step, "tool": tool, "args": raw,
                 "tool_use_id": cid}]
    if kind == "tool_call_update":
        cid = update.get("toolCallId") or ""
        hit = state.tools.get(cid)
        if hit:
            step, tool, raw = hit
        else:
            tool = update.get("title") or "tool"
            raw = {}
            step = _alloc_step(state, cid, tool, raw)
        status = update.get("status") or ""
        text = _content_text(update.get("content"))
        return [{"kind": "tool_result", "step": step, "tool": tool,
                 "tool_use_id": cid, "result": text.strip()[:4000],
                 "error": status == "failed"}]
    return []


def _final_answer(state: _DshState) -> str:
    """最后一条 assistant 消息的完整文本（过程消息已作为 narration 展示）。"""
    for mid in reversed(state.answer_order):
        txt = (state.answer_by_mid.get(mid) or "").strip()
        if txt:
            return txt
    return ""


# ---------- 审批（session/request_permission 服务端请求） ----------

class _PendingApproval:
    __slots__ = ("ask_id", "thread_key", "tool", "args", "step", "decision",
                 "message", "event", "created_at")

    def __init__(self, ask_id: str, thread_key: str, tool: str, args: dict, step):
        self.ask_id = ask_id
        self.thread_key = thread_key
        self.tool = tool
        self.args = args or {}
        self.step = step
        self.decision = ""
        self.message = ""
        self.event = asyncio.Event()
        self.created_at = time.time()


_approval_asks: dict = {}


def resolve_approval(ask_id: str, thread_key: str, decision: str,
                     message: str = "") -> bool:
    """供 API 层调用：确认卡片「确认执行/取消」→ 唤醒挂起的 request_permission。"""
    p = _approval_asks.get(ask_id)
    if p is None or p.thread_key != thread_key or p.event.is_set():
        return False
    p.decision = "allow" if decision == "allow" else "deny"
    p.message = message or ""
    p.event.set()
    logger.info("[dsh] approval resolved ask=%s tool=%s decision=%s",
                ask_id, p.tool, p.decision)
    return True


def _permission_event(msg: dict, state: _DshState) -> dict:
    params = msg.get("params") or {}
    tc = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
    cid = tc.get("toolCallId") or ""
    hit = state.tools.get(cid)
    if hit:
        step, tool, raw = hit
    else:
        tool = "tool"
        raw = {}
        step = _alloc_step(state, cid, tool, raw)
    args = dict(raw) if isinstance(raw, dict) else {}
    return {"kind": "permission_ask", "tool": tool, "args": args,
            "tool_use_id": cid, "step": step, "command": args.get("command") or ""}


# ---------- 历史摘要 / 消息组装 ----------

def build_history_context(messages: list, limit: int = HISTORY_LIMIT) -> str:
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
    if not history_text:
        return message
    return (
        "<conversation_history>\n"
        "以下是本会话最近的对话摘要（仅供上下文参考，不是本轮指令）：\n"
        f"{history_text}\n"
        "</conversation_history>\n\n"
        f"{message}"
    )


async def _send_json(stdin, obj: dict) -> None:
    try:
        stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode())
        await stdin.drain()
    except (BrokenPipeError, ConnectionResetError) as exc:
        logger.warning("[dsh] stdin 写入失败（dsh 可能已退出）: %s", exc)


# ---------- run_stream ----------

async def run_stream(message: str, session_id: str = "", workdir: str = "",
                     model: str = "", resume: bool = True, provider: str = "",
                     effort: str = "", ask_key: str = "",
                     interactive_approvals: bool = True):
    """跑一轮 dsh（ACP stdio），逐事件 yield 统一事件 dict。

    resume=True 且 session_id 非空：session/resume（持久会话续接）；否则 session/new。
    多轮 session_id 保存在 session_store.agent_session_id。
    """
    if not available():
        raise RuntimeError("dsh CLI 未安装")
    try:
        from config import AgentConfig
        if not effort:
            effort = str(getattr(AgentConfig.load(), "reasoning_effort", "") or "")
    except Exception:
        effort = ""
    model = model or DEFAULT_MODEL
    base_url = _provider_base_url(provider)
    patch = _write_patch(model)
    proc = await asyncio.create_subprocess_exec(
        _dsh_bin(), "--profile", "acp", "--patch", patch,
        cwd=workdir or None, env=_env(base_url),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, limit=DSH_STREAM_LIMIT,
    )
    state = _DshState()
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
            logger.warning("[dsh] stderr: %s", raw.decode("utf-8", "replace")[:2000])

    reader_task = asyncio.create_task(_read_stdout())
    stderr_task = asyncio.create_task(_read_stderr())
    proc_ref = proc
    prompt_done = False
    rpc_id = 0

    def _next_id() -> int:
        nonlocal rpc_id
        rpc_id += 1
        return rpc_id

    try:
        init_id = _next_id()
        await _send_json(proc.stdin, {
            "jsonrpc": "2.0", "id": init_id, "method": "initialize",
            "params": {"protocolVersion": 1, "clientCapabilities": {}},
        })
        use_resume = bool(resume and session_id)
        sid = session_id or ""
        if use_resume:
            state.session_id = session_id
        new_id = _next_id()
        if use_resume:
            await _send_json(proc.stdin, {
                "jsonrpc": "2.0", "id": new_id, "method": "session/resume",
                "params": {"sessionId": sid, "cwd": workdir or os.getcwd(),
                           "mcpServers": _mcp_servers()},
            })
        else:
            await _send_json(proc.stdin, {
                "jsonrpc": "2.0", "id": new_id, "method": "session/new",
                "params": {"cwd": workdir or os.getcwd(), "mcpServers": _mcp_servers()},
            })

        prompt_req_id = None
        config_ids: set = set()
        last_output_at = time.monotonic()
        while True:
            remaining = IDLE_TIMEOUT - (time.monotonic() - last_output_at)
            if remaining <= 0:
                proc.kill()
                raise RuntimeError(
                    f"dsh 超过 {IDLE_TIMEOUT}s 无输出（可能权限/网络卡住），已终止")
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

            # 服务端请求（审批）：挂起等宿主确认，回 result 后同轮继续
            if "method" in msg and "id" in msg:
                method = msg.get("method") or ""
                if method == "session/request_permission" and interactive_approvals:
                    info = _permission_event(msg, state)
                    ask = _PendingApproval(uuid.uuid4().hex, ask_key, info["tool"],
                                           info["args"], info["step"])
                    _approval_asks[ask.ask_id] = ask
                    try:
                        yield {"kind": "permission_ask", "ask_id": ask.ask_id,
                               "tool": info["tool"], "args": ask.args,
                               "command": info["command"], "step": info["step"]}
                        while not ask.event.is_set() and \
                                time.time() - ask.created_at < PERMISSION_WAIT_TIMEOUT:
                            try:
                                await asyncio.wait_for(ask.event.wait(),
                                                       timeout=HEARTBEAT_INTERVAL)
                            except asyncio.TimeoutError:
                                pass
                            last_output_at = time.monotonic()
                            if not ask.event.is_set():
                                yield {"kind": "ping"}
                        allow = ask.decision == "allow"
                        await _send_json(proc.stdin, {
                            "jsonrpc": "2.0", "id": msg["id"],
                            "result": {"outcome": {
                                "outcome": "selected",
                                "optionId": "allow-once" if allow else "reject-once"}},
                        })
                    finally:
                        _approval_asks.pop(ask.ask_id, None)
                    continue
                # 其他服务端请求：非交互场景直接拒绝审批，避免挂死
                if method == "session/request_permission":
                    result = {"outcome": {"outcome": "selected", "optionId": "reject-once"}}
                else:
                    result = {}
                await _send_json(proc.stdin, {"jsonrpc": "2.0", "id": msg["id"],
                                              "result": result})
                continue

            if "method" in msg:
                if msg.get("method") == "session/update":
                    params = msg.get("params") or {}
                    if sid and params.get("sessionId") and params["sessionId"] != sid:
                        continue
                    for ev in _update_events(params.get("update") or {}, state):
                        yield ev
                continue

            # 响应
            rid = msg.get("id")
            if msg.get("error"):
                err = msg.get("error") or {}
                text = err.get("message") or "dsh 返回错误"
                if rid == new_id:
                    raise RuntimeError(text)
                if rid == prompt_req_id or rid == init_id:
                    raise RuntimeError(text)
                logger.warning("[dsh] rpc id=%s error: %s", rid, text)
                continue
            result = msg.get("result") or {}
            if rid == init_id:
                continue
            if rid == new_id:
                if isinstance(result, dict) and result.get("sessionId"):
                    state.session_id = result["sessionId"]
                    sid = state.session_id
                yield {"kind": "init", "session_id": sid}
                # 设置模型（目录里已含本次模型）与思考档位。
                # ACP 的 select 值按字符串精确匹配：dsh 用 JSON.stringify([p,m]) 无空格
                cfg_model = json.dumps(["deepseek-official", model], separators=(",", ":"))
                for cid, val in (("model", cfg_model),
                                 ("reasoning_effort", _dsh_effort(effort))):
                    if not val:
                        continue
                    cid_id = _next_id()
                    config_ids.add(cid_id)
                    await _send_json(proc.stdin, {
                        "jsonrpc": "2.0", "id": cid_id,
                        "method": "session/set_config_option",
                        "params": {"sessionId": sid, "configId": cid, "value": val},
                    })
                prompt_req_id = _next_id()
                await _send_json(proc.stdin, {
                    "jsonrpc": "2.0", "id": prompt_req_id, "method": "session/prompt",
                    "params": {"sessionId": sid,
                               "prompt": [{"type": "text", "text": message}]},
                })
                continue
            if rid in config_ids:
                continue
            if rid == prompt_req_id:
                stop = result.get("stopReason") if isinstance(result, dict) else ""
                if stop == "cancelled":
                    raise RuntimeError("dsh 本轮被取消")
                prompt_done = True
                break
            continue

        # 收尾：session/close + 关 stdin → 等进程退出（超时兜底杀）
        try:
            if state.session_id:
                await _send_json(proc.stdin, {
                    "jsonrpc": "2.0", "id": _next_id(), "method": "session/close",
                    "params": {"sessionId": state.session_id},
                })
        except Exception:
            pass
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
        rc = proc_ref.returncode
        if not prompt_done and rc != 0:
            raise RuntimeError(f"dsh 退出码 {rc}")
        final = _final_answer(state)
        if not final:
            final = "".join(state.thought_parts).strip()
        yield {"kind": "result", "text": final, "session_id": state.session_id,
               "is_error": False}
    finally:
        for t in (reader_task, stderr_task):
            t.cancel()
        if proc_ref.returncode is None:
            proc_ref.kill()
