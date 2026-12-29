#!/usr/bin/env python3
"""
WorkBuddy OpenAI 兼容 shim 网关。
=================================
把 desktop-agent（ChatOpenAI）接进 WorkBuddy CN 网关（copilot.tencent.com）。

机制（逆向自 dsh-connect-workbuddy 插件 5.30.0，2026-11-23 实测通过）：
  - 凭据：~/.workbuddy-tokens/workbuddy-cn-tokens.json 的 accounts[0].accessToken（OAuth Bearer JWT）
  - 设备指纹：X-Machine-ID / X-Session-ID = sha256(NS\0salt\0purpose\0uid)[:36]
    salt 来自 ~/.dsh/.workbuddy-device.json（与 dsh 插件共享同一台机器的稳定盐）
  - 会话三件套：X-Conversation-ID / -Request-ID / -Message-ID（每请求现生成）
  - 端点：POST https://copilot.tencent.com/v2/chat/completions （强制 stream=true）
  - 上游只接受流式（非流式返回 code 11101）；返回标准 OpenAI SSE（chat.completion.chunk），
    本 shim 逐块原样透传（不缓冲，保证打字机体验）。

运行（日志与其他 agent 日志同放 ~/.desktop_agent/logs/）：
    cd agent_core && nohup ../.venv/bin/python workbuddy_gateway.py 15721 \
        >> ~/.desktop_agent/logs/workbuddy-shim.log 2>&1 &
无第三方依赖（仅标准库 urllib，Python 3.9+）。
"""
import base64
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import anthropic_compat
import workbuddy_cred

HOME = os.path.expanduser("~")
# 凭据来源交给 workbuddy_cred：它优先读 dsh 插件持续刷新的 vault
# （~/.dsh/workbuddy-vault/cn/*.json），回退到一次性导出的快照
# （~/workbuddy-tokens/…）。历史上这里只认快照，导致插件早已刷新、
# shim 仍拿旧 token → 上游 401 而本地 exp 未到，极难排障。
TOKEN_FILE = workbuddy_cred.describe_source()
DEVICE_FILE = os.path.join(HOME, ".dsh/.workbuddy-device.json")
GATEWAY = "https://copilot.tencent.com/v2/chat/completions"
# 国际版（dsh 的 workbuddy-global 区域）网关。两个区的账号/token 不互通：
# 拿 CN token 调 workbuddy.ai 会被 401，反之亦然，所以 region 必须跟着 provider 走。
GATEWAY_GLOBAL = "https://www.workbuddy.ai/v2/chat/completions"
GATEWAY_BY_REGION = {"cn": GATEWAY, "global": GATEWAY_GLOBAL}
UA = "CLI/2.63.2 CodeBuddy/2.63.2"
TIMEOUT = 300
MODELS = [
    "hy4std", "hy4flash-free", "hy4flash", "deepseek-v4.1-flash", "glm-5.3",
    "glm-5.3-flash", "glm-5.2", "space-bunny", "minimax-m3.1-flash",
    "kimi-k3.1-pro", "kimi-k3-1", "kimi-k2.8-preview", "deepseek-v4-pro",
    "step-5-preview", "mimo-v2.6-pro",
]
# 国际版模型目录（取自 dsh-connect-workbuddy 的 FALLBACK_WORKBUDDY_MODELS_GLOBAL）。
# 与 CN 目录不重合的只是少数；两个区同名模型的 id 可以共用。
MODELS_GLOBAL = [
    "fast-model", "balanced-model", "primary-model", "deep-model",
    "deepseek-v4.1-flash", "gpt-6-astra", "hy4-preview", "hy3",
    "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna", "gpt-5.5", "gpt-5.4",
    "gpt-5.3-codex", "gemini-3.5-flash", "glm-5.3", "glm-5.2",
    "kimi-k3", "kimi-k2.6",
]
MODELS_BY_REGION = {"cn": MODELS, "global": MODELS_GLOBAL}
NS = "workbuddy-device-id"
# Claude Code 会自己发一堆模型名（主模型 + 后台小模型 haiku + 探测），上游只认 MODELS
# 里的名字，其余一律 400。默认落到 WB_DEFAULT_MODEL。
DEFAULT_MODEL = os.getenv("WB_DEFAULT_MODEL", "hy4flash-free")
DEFAULT_MODEL_GLOBAL = os.getenv("WB_DEFAULT_MODEL_GLOBAL", "deepseek-v4.1-flash")
DEFAULT_MODEL_BY_REGION = {"cn": DEFAULT_MODEL, "global": DEFAULT_MODEL_GLOBAL}

# ponytail: 上游固定直连，不再让 urllib 从环境变量推断代理。
# 历史故障：进程启动时 shell 里有 https_proxy，urllib 的全局 opener 在首次
# 请求时把代理固化下来（之后删环境变量也不生效），代理一关就全量
# Errno 61 → 502，对话直接断掉。copilot.tencent.com 本身直连可达。
# 天花板：需要靠代理才能访问该域名的环境用不了（出口 IP 被墙等）。
# 升级路径：那时读一个显式变量（如 WB_UPSTREAM_PROXY）构造 ProxyHandler。
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _urlopen(req, timeout):
    """所有上游请求的唯一出口；测试通过 patch 本函数替换上游。"""
    return _OPENER.open(req, timeout=timeout)


def default_binds() -> str:
    """默认监听地址。Linux 上额外含 docker0 网桥（供同宿主机容器接入）；macOS 没有该网卡。

    历史教训：把 "127.0.0.1,172.17.0.1" 写死为默认值，在 macOS 上 bind 直接
    OSError [Errno 49] Can't assign requested address，shim 起不来、同步按钮报「链路未就绪」。
    """
    return "127.0.0.1,172.17.0.1" if sys.platform.startswith("linux") else "127.0.0.1"


def normalize_model(name, region="cn"):
    """模型名不在该区域白名单里时落回该区域默认模型。"""
    catalog = MODELS_BY_REGION.get(region, MODELS)
    if name in catalog:
        return name
    return DEFAULT_MODEL_BY_REGION.get(region, DEFAULT_MODEL)


# ── 按 provider 直连上游（不再一律送 Tencent）────────────────────────
# 历史：所有请求都写死 GATEWAY=copilot.tencent.com，于是 agent 选 ark 的
# deepseek-v4.1-flash 时也被塞进腾讯网关 → 上游 HTML 401，看起来像「ark 认证失败」。
# 现在只有 workbuddy 自己的模型走 GATEWAY；其他 provider 走各自的 base_url + key。
# provider 由调用方用路径前缀 /p/<pid>/v1/messages 指定（Claude Code 只发模型名，
# 而同一个模型名可能同时挂在 workbuddy 和 ark 上，光看 model 无法消歧）。
CFG_FILE = os.path.join(HOME, ".desktop_agent", "config.json")
SHIM_PATH_PREFIX = "/p/"


def gateway_provider(pid):
    """走 WorkBuddy 网关（而非直连 provider）的 provider id。

    cn 区的 id 是 workbuddy（历史约定，空 pid 也回落它）；global 区是
    workbuddy-global（与 dsh-connect-workbuddy 的 provider id 对齐）。两个 id
    共用本 shim，但网关、凭据、模型目录按 region 分家。
    """
    return pid in ("", "workbuddy", "workbuddy-global")


def gateway_region(pid):
    """provider id → 网关区域（cn / global）。未知 pid 按 cn 处理（历史默认）。"""
    return "global" if pid == "workbuddy-global" else "cn"


# 国际版网关的渠道校验：请求 messages 首条必须是 system，否则 11128
# 「first message is not system prompt」。dsh 插件（ensureSystemHead）也补这一条。
FALLBACK_SYSTEM_PROMPT = "You are a helpful assistant."


def ensure_system_head(body):
    """给缺失 system 头的 chat 请求补一条占位 system。

    只改网关路径（workbuddy / workbuddy-global），直连 provider 不动：占位内容
    对普通 OpenAI 兼容上游无意义，而国际版 WorkBuddy 网关会直接拒。
    """
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        return body
    first = messages[0]
    if not isinstance(first, dict):
        return body
    if str(first.get("role") or "").strip().lower() in ("system", "developer"):
        return body
    messages.insert(0, {"role": "system", "content": FALLBACK_SYSTEM_PROMPT})
    return body


def split_pid(path):
    """/p/<pid>/v1/messages → (pid, "/v1/messages")；无前缀 → ("", path)。"""
    if not path.startswith(SHIM_PATH_PREFIX):
        return "", path
    pid, _, rest = path[len(SHIM_PATH_PREFIX):].partition("/")
    return pid, "/" + rest if rest else "/"


def provider_route(pid, port, force_chat=False):
    """provider id → (url, headers, fallback_model, native)；None 表示该走 WorkBuddy GATEWAY。

    native=True 表示原生 Anthropic 协议（anthropic_native），/v1/messages 原样透传。
    force_chat=True（Responses 路由翻译成 chat.completions 后）强制走 /chat/completions。

    返回 None 的两种情况：未指定 provider，或 provider 就指向本 shim 自己
    （workbuddy 的 base_url 是 http://127.0.0.1:15721/v1，照抄会自己套自己）。
    """
    if gateway_provider(pid):
        return None
    try:
        cfg = json.load(open(CFG_FILE, encoding="utf-8"))
        p = (cfg.get("providers") or {}).get(pid) or {}
    except Exception as e:
        log(f"[route] 读 config 失败: {e!r}")
        return None
    base = (p.get("base_url") or "").rstrip("/")
    key = p.get("api_key") or ""
    if not base or not key:
        log(f"[route] provider={pid} 缺 base_url/api_key，回落 GATEWAY")
        return None
    # 自指保护：base_url 指回本机同一个端口 → 会无限嵌套
    if "127.0.0.1" in base or "localhost" in base:
        if f":{port}" in base:
            log(f"[route] provider={pid} 指向本 shim，回落 GATEWAY")
            return None
    # ponytail: fallback = provider 配置里声明的默认模型。直连 provider 时
    # Claude Code 可能发 claude-sonnet-5 等上游不认的名字 → 兜底映射到配置的 model。
    # 只对直连 provider 生效（WorkBuddy GATEWAY 有自己的 MODELS 白名单，不受影响）。
    fallback = p.get("model") or ""
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    # ponytail: /v1/responses 翻译成 chat.completions 后再发，不能走 /messages
    # 原生 Anthropic 端点（codex 0.180 实测返回 400002 tools[0].name invalid）。
    # 天花板：Responses 侧没有原生协议透传，统一走 /chat/completions。
    if p.get("anthropic_native") and not force_chat:
        # 走 shim 而非直连，是为了让 WebSearch 的 web_search 服务端工具能在入口被
        # 本地检索拦截（直连时上游不认该工具，只回空调用 → WebSearch 永远空结果）。
        url = base + "/messages" if base.endswith("/v1") else base + "/v1/messages"
        return url, headers, fallback, True
    return base + "/chat/completions", headers, fallback, False


def log(msg):
    print(f"[shim] {msg}", flush=True)


# ── Claude Code WebSearch 的服务端检索拦截 ─────────────────────────
# Claude Code 的 WebSearch 不走客户端执行：它发一个 side query 到 /v1/messages，
# tools=[{"type":"web_search_20250305","name":"web_search"}]，期待上游在服务端检索
# 并把结果写进 assistant 文本。本 shim 的上游是 OpenAI 兼容协议，不认这种服务端
# 工具（anthropic_compat 把它翻成空参数 function，模型只能吐一次空调用），于是
# WebSearch 永远返回空结果。这里在协议入口直接拦截：用本仓库已有的 web_search
# 实现（AnySearch→Bing/百度/搜狗 回退）检索，按 Anthropic SSE 回文本。
def _server_web_search_tool(abody):
    """请求里若是 Anthropic 服务端 web_search 工具则返回该工具定义，否则 None。"""
    for t in abody.get("tools") or []:
        if isinstance(t, dict) and str(t.get("type") or "").startswith("web_search"):
            return t
    return None


def _web_search_query(abody):
    """从 side query 的 user 文本提取检索词（"Perform a web search for the query: X"）。"""
    prefix = "Perform a web search for the query:"
    for m in abody.get("messages") or []:
        if m.get("role") != "user":
            continue
        c = m.get("content")
        text = c if isinstance(c, str) else "".join(
            b.get("text", "") for b in (c or [])
            if isinstance(b, dict) and b.get("type") == "text")
        if prefix in text:
            return text.split(prefix, 1)[1].strip().splitlines()[0].strip()
    return ""


def _do_web_search(query, tool=None):
    """调用 tools.web_tools.web_search，返回纯文本检索结果（Claude / Codex 共用）。"""
    tool = tool or {}
    if not query:
        return "Web search error: empty query"
    domains = tool.get("allowed_domains") or []
    if domains:
        query += " " + " OR ".join(f"site:{d}" for d in domains)
    blocked = tool.get("blocked_domains") or []
    if blocked:
        query += " " + " ".join(f"-site:{d}" for d in blocked)
    try:
        # ponytail: 惰性导入（~0.7s）与 main.py 用同一套 configure_search；每次现读
        # config，配置改了无需重启 shim。ceiling: 结果文本是 web_search 的中文排版，
        # Claude Code 会原样当检索摘要展示。
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        from tools import web_tools
        try:
            cfg = json.load(open(CFG_FILE, encoding="utf-8"))
        except Exception:
            cfg = {}
        web_tools.configure_search(
            tavily_search_enabled=bool(cfg.get("tavily_search_enabled")),
            tavily_api_key=cfg.get("tavily_api_key", ""),
            tavily_search_url=cfg.get("tavily_search_url", "https://api.tavily.com/search"),
            anysearch_api_key=cfg.get("anysearch_api_key", ""),
        )
        return web_tools.web_search.func(query=query, max_results=8)
    except Exception as e:
        log(f"[web_search] failed: {e!r}")
        return f"Web search error: {e}"


def _run_web_search(tool, abody):
    """Claude Code side query → 纯文本检索结果。"""
    return _do_web_search(_web_search_query(abody), tool)


def _response_web_search_tool(body):
    """Codex Responses 请求里若带 OpenAI 服务端 web_search 工具则返回其定义。"""
    for t in body.get("tools") or []:
        if isinstance(t, dict) and t.get("type") == "web_search":
            return t
    return None


def _response_search_query(body):
    """从 Responses input 提最后一条 user 文本作检索词。

    Codex 的 web_search 是服务端工具，不生成客户端 query，只能从用户消息提取；
    本仓库 codex_agent.compose_message 会在历史摘要后拼本轮消息，故剥掉
    </conversation_history> 之前的摘要，避免把整段历史拿去搜。
    """
    raw = body.get("input")
    text = raw if isinstance(raw, str) else ""
    if not isinstance(raw, str):
        for item in raw or []:
            if not isinstance(item, dict) or item.get("type") != "message" \
                    or item.get("role") != "user":
                continue
            c = item.get("content")
            if isinstance(c, str):
                text = c
            elif isinstance(c, list):
                text = "".join(b.get("text", "") for b in c
                               if isinstance(b, dict) and b.get("type") in
                               ("input_text", "output_text", "text"))
    if "</conversation_history>" in text:
        text = text.split("</conversation_history>", 1)[1]
    return " ".join(text.strip().split())[:200]


def load_ctx(region="cn"):
    """每次请求现读凭据（支持插件刷新 vault 后自动生效）。

    按 region 读对应 vault（cn / global 账号不互通，token 不能跨区用）；
    优先读 vault（插件持续刷新），回退快照；两种形态由 workbuddy_cred 归一。

    ponytail: 2026-12-29 修复——目标 region 无凭据时自动回落另一区（跨区探测）。
    背景：global 区有 vault token 而 cn 区为空，pid="" 的旧配置按 region="cn"
    取凭据全 miss → 502。账号不互通的前提不变，只是「空区」不再让整条链路瘫痪。
    回落后第四项返回实际生效的 region，调用方据此选网关与构造请求头
    （global token 打 CN 网关会被 401，区必须跟着凭据走）。
    """
    try:
        acct, src = workbuddy_cred.load(region)
    except FileNotFoundError:
        fallback = "global" if region == "cn" else "cn"
        log(f"[shim] region={region} 无凭据，回落 {fallback}")
        acct, src = workbuddy_cred.load(fallback)
        region = fallback
    salt = json.load(open(DEVICE_FILE, encoding="utf-8"))["salt"]
    uid = acct["uid"]

    def derive(purpose):
        return hashlib.sha256(f"{NS}\0{salt}\0{purpose}\0{uid}".encode()).hexdigest()[:36]

    return acct, uid, derive("machine"), derive("session"), region


def build_headers(acct, uid, machine, session, region="cn"):
    """按区域构造上游请求头。

    国际版（global）要求 conversation 三件套（X-Conversation-ID / -Request-ID /
    -Message-ID），缺了会被 11128 拒；Origin/Referer 也要跟着凭据域走，否则
    上游把它当跨站请求。CN 区保持原样（历史行为）。
    """
    headers = {
        "Authorization": f"Bearer {acct['accessToken']}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/plain, */*",
        "X-Requested-With": "XMLHttpRequest",
        "Origin": "https://www.codebuddy.cn",
        "Referer": "https://www.codebuddy.cn/",
        "User-Agent": UA,
        "X-User-Id": uid,
        "X-Domain": acct.get("domain", ""),
        "X-Machine-ID": machine,
        "X-Session-ID": session,
        "X-Conversation-ID": str(uuid.uuid4()),
        "X-Conversation-Request-ID": str(uuid.uuid4()),
        "X-Conversation-Message-ID": str(uuid.uuid4()),
    }
    if region == "global":
        origin = "https://www.workbuddy.ai"
        headers["Origin"] = origin
        headers["Referer"] = origin + "/"
    return headers


_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0"}
_INLINE_TIMEOUT = 10


def _is_local_image_url(url):
    """只把指向本机的图片 URL 转 base64；公网 URL 原样留给上游抓取。"""
    if not isinstance(url, str):
        return False
    if not url.lower().startswith(("http://", "https://")):
        return False
    try:
        host = urllib.request.urlparse(url).hostname or ""
    except Exception:
        return False
    return host.lower() in _LOCAL_HOSTS


def _fetch_data_url(url):
    """下载本地图片并编码为 data URL；失败返回 None，由调用方保留原 URL。"""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with _urlopen(req, _INLINE_TIMEOUT) as resp:
            raw = resp.read()
            mime = resp.headers.get("Content-Type", "image/png").split(";", 1)[0].strip()
        if not raw:
            return None
        return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
    except Exception as e:
        log(f"[inline-image] fetch failed: {e!r}")
        return None


def inline_local_images(payload_bytes):
    """把 chat payload 里指向本机的 image_url 内联成 data:base64。

    上游无法访问调用方本机的 127.0.0.1 上传服务（实测 code 11135）；
    本地图片必须内联。非本地 URL 与 data URL 原样透传。转换失败不改变原请求。
    """
    try:
        body = json.loads(payload_bytes)
    except Exception:
        return payload_bytes

    changed = False
    for msg in body.get("messages") or []:
        content = msg.get("content")
        if isinstance(content, str):
            continue
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict) or part.get("type") != "image_url":
                continue
            iu = part.get("image_url") or {}
            url = iu.get("url")
            if not _is_local_image_url(url):
                continue
            data_url = _fetch_data_url(url)
            if data_url:
                iu["url"] = data_url
                changed = True
                log("[inline-image] inlined local image")

    if not changed:
        return payload_bytes
    return json.dumps(body, ensure_ascii=False).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass  # 自带 access log 太吵，用下面的 log()

    def _send_json(self, code, obj, extra=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        pid, url = split_pid(self.path.split("?", 1)[0])
        if url == "/health":
            return self._send_json(200, {"ok": True, "gateway": GATEWAY_BY_REGION[gateway_region(pid)]})
        if url == "/v1/models":
            return self._send_json(200, {
                "object": "list",
                "data": [{"id": m, "object": "model", "created": 0, "owned_by": "workbuddy"}
                         for m in MODELS_BY_REGION[gateway_region(pid)]],
            })
        self._send_json(404, {"error": {"message": f"no such route: GET {url}"}})

    def _upstream(self, payload, route=None, region="cn"):
        """发一次上游请求；返回 (response, None) 或 (None, (code, raw_bytes))。

        route 为 None → WorkBuddy GATEWAY（按 region 选网关与凭据 + 设备指纹）；
        否则走 (url, headers)，即 provider 自己的直连端点（见 provider_route）。
        """
        payload = inline_local_images(payload)
        try:
            if route:
                # route = (url, headers, fallback_model[, native])；取前两项
                url, headers = route[0], route[1]
                req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
            else:
                acct, uid, machine, session, region = load_ctx(region)
                req = urllib.request.Request(GATEWAY_BY_REGION[region], data=payload,
                                             headers=build_headers(acct, uid, machine, session, region),
                                             method="POST")
            return _urlopen(req, TIMEOUT), None
        except urllib.error.HTTPError as e:
            return None, (e.code, e.read())
        except Exception as e:
            return None, (502, json.dumps({"error": {"message": f"upstream error: {e}"}}).encode())

    def _handle_web_search_side_query(self, abody, tool):
        """服务端 web_search 工具：本地检索后按 Anthropic Messages 协议回文本。

        Claude Code 只消费 assistant 文本作为检索结果（实测 fakeshim 验证：纯文本
        响应即被拼成 Web search results for query: ... 展示给模型），无需构造
        web_search_tool_result block。
        """
        text = _run_web_search(tool, abody)
        model = abody.get("model", "")
        msg_id = "msg_" + uuid.uuid4().hex[:24]
        log(f"[web_search] query={_web_search_query(abody)[:80]!r} chars={len(text)}")
        if not abody.get("stream", True):
            return self._send_json(200, {
                "id": msg_id, "type": "message", "role": "assistant", "model": model,
                "content": [{"type": "text", "text": text}],
                "stop_reason": "end_turn", "stop_sequence": None,
                "usage": {"input_tokens": 0, "output_tokens": 0},
            })
        events = [
            ("message_start", {"type": "message_start", "message": {
                "id": msg_id, "type": "message", "role": "assistant", "model": model,
                "content": [], "stop_reason": None, "stop_sequence": None,
                "usage": {"input_tokens": 0, "output_tokens": 0}}}),
            ("content_block_start", {"type": "content_block_start", "index": 0,
                                     "content_block": {"type": "text", "text": ""}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                     "delta": {"type": "text_delta", "text": text}}),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            ("message_delta", {"type": "message_delta",
                               "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                               "usage": {"output_tokens": 0}}),
            ("message_stop", {"type": "message_stop"}),
        ]
        body = "".join(
            f"event: {t}\ndata: {json.dumps(d, ensure_ascii=False)}\n\n"
            for t, d in events).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle_anthropic_passthrough(self, abody, route, fallback_model=""):
        """原生 Anthropic provider（如 lightvela）：/v1/messages 请求原样转发、响应原样回传。

        仅用于 anthropic_native 的 provider；web_search 服务端工具已在调用方入口
        拦截（_handle_web_search_side_query），走到这里的是普通对话请求。
        """
        m = abody.get("model") or ""
        if m.startswith("claude-") and fallback_model:
            abody = dict(abody, model=fallback_model)
        payload = json.dumps(abody, ensure_ascii=False).encode("utf-8")
        started = time.time()
        log(f"[anthropic] -> model={abody.get('model', '(default)')} msgs={len(abody.get('messages') or [])} "
            f"tools={len(abody.get('tools') or [])} via=native")
        upstream, err = self._upstream(payload, route)
        if err:
            code, raw = err
            log(f"[anthropic] <- HTTP {code}")
            return self._send_json(code, json.loads(raw or b"{}") if raw[:1] in (b"{", b"[") else
                                   {"error": raw.decode("utf-8", "replace")})
        log(f"[anthropic] <- {upstream.status} ({time.time() - started:.1f}s)")
        if not abody.get("stream", True):
            raw = upstream.read()
            upstream.close()
            return self._send_json(200, json.loads(raw or b"{}"))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            while True:
                line = upstream.readline()
                if not line:
                    break
                self.wfile.write(line)
                self.wfile.flush()
            log(f"[anthropic] done native total={time.time() - started:.1f}s")
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            upstream.close()

    def handle_anthropic(self, abody, route=None, fallback_model="", region="cn"):
        """POST /v1/messages：Anthropic 协议进来，OpenAI 协议出去，事件翻译回来。

        route 非空 → 该 provider 直连（不经过 Tencent）；为空 → WorkBuddy GATEWAY（按 region）。
        fallback_model 非空 → 直连 provider 时，把未知模型名兜底成该值。
        """
        if os.getenv("WB_DUMP_DIR"):
            d = os.getenv("WB_DUMP_DIR")
            os.makedirs(d, exist_ok=True)
            n = len(os.listdir(d))
            json.dump(abody, open(os.path.join(d, f"{n:03d}-in.json"), "w"), ensure_ascii=False, indent=1)
        ws_tool = _server_web_search_tool(abody)
        if ws_tool is not None:
            return self._handle_web_search_side_query(abody, ws_tool)
        if route and len(route) > 3 and route[3]:
            return self._handle_anthropic_passthrough(abody, route, fallback_model)
        oa = anthropic_compat.to_openai(abody)
        # Claude Code 启动时按自己内置的已知模型名（含 haiku 探测）发请求；直连 provider
        # 的上游不认 claude-* → 400/404，CLI 报「model not exist or no access」。
        # 兜底：模型名以 claude- 开头即换成 provider 配置的 model（agy 等自定义命名
        # 的上游不受影响；无配置的 provider 保持原行为）。
        m0 = oa.get("model") or ""
        if m0.startswith("claude-") and not any(n.startswith("claude-") for n in MODELS_BY_REGION[region]):
            if not route:
                oa["model"] = normalize_model(m0, region)
            elif fallback_model:
                oa["model"] = fallback_model
            else:
                oa["model"] = m0
        if not route:
            ensure_system_head(oa)
        payload = json.dumps(oa, ensure_ascii=False).encode("utf-8")
        if os.getenv("WB_DUMP_DIR"):
            json.dump(oa, open(os.path.join(d, f"{n:03d}-out.json"), "w"), ensure_ascii=False, indent=1)
        started = time.time()
        model = abody.get("model", "(default)")
        log(f"[anthropic] -> model={model} msgs={len(oa.get('messages') or [])} tools={len(oa.get('tools') or [])} via={'direct' if route else 'gateway'}")
        msg_id = "msg_" + uuid.uuid4().hex[:24]

        upstream, err = self._upstream(payload, route, region)
        if err:
            code, raw = err
            log(f"[anthropic] <- HTTP {code}")
            return self._send_json(code, json.loads(raw or b"{}") if raw[:1] in (b"{", b"[") else {"error": raw.decode("utf-8", "replace")})

        log(f"[anthropic] <- {upstream.status} ({time.time() - started:.1f}s)")
        # Claude Code 一律走流式（stream=true）。如果客户端要非流式，就先收集再翻译。
        if not abody.get("stream", True):
            chunks = list(anthropic_compat.sse_lines(upstream))
            upstream.close()
            text, reasoning, usage, finish = "", "", {}, None
            tool_calls = {}
            for line in chunks:
                s = line.decode("utf-8", "replace").strip()
                if not s.startswith("data:"):
                    continue
                d = s[5:].strip()
                if d == "[DONE]":
                    break
                try:
                    c = json.loads(d)
                except json.JSONDecodeError:
                    continue
                if c.get("usage"):
                    usage = c["usage"]
                for ch in c.get("choices") or []:
                    delta = ch.get("delta") or {}
                    text += delta.get("content") or ""
                    reasoning += delta.get("reasoning_content") or ""
                    finish = ch.get("finish_reason") or finish
                    for t in delta.get("tool_calls") or []:
                        cur = tool_calls.setdefault(t.get("index", 0), {"id": t.get("id"), "function": {"name": "", "arguments": ""}})
                        fn = t.get("function") or {}
                        if fn.get("name"):
                            cur["function"]["name"] = fn["name"]
                        cur["function"]["arguments"] += fn.get("arguments") or ""
            msg = anthropic_compat.from_openai(
                {"choices": [{"message": {"content": text, "reasoning_content": reasoning,
                                          "tool_calls": list(tool_calls.values())},
                              "finish_reason": finish}], "usage": usage}, model, msg_id)
            return self._send_json(200, msg)

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Access-Control-Allow-Origin", "*")
        # ponytail: 无 Content-Length 的流响应必须显式 close，理由同 OpenAI 路由。
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            sent = 0
            for chunk in anthropic_compat.sse_translate(anthropic_compat.sse_lines(upstream), model, msg_id):
                self.wfile.write(chunk.encode("utf-8"))
                self.wfile.flush()
                sent += 1
            log(f"[anthropic] done chunks={sent} total={time.time() - started:.1f}s")
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            upstream.close()

    def handle_responses(self, body, route=None, fallback_model="", region="cn"):
        """POST /v1/responses：Codex CLI 的 Responses 协议进来，chat.completions 出去。

        codex_responses 只做协议翻译；上游路由/模型兜底/图片内联复用 OpenAI 路由
        同一套机制（_upstream + provider_route）。WorkBuddy 上游不支持非流式 →
        Responses 侧也强制流式再翻译（codex 本来就只发 stream=true）。
        """
        import codex_responses
        oa = codex_responses.to_chat(body)
        # Codex 0.180 默认带 {"type":"web_search"} 服务端工具，to_chat 只处理
        # function 与 namespace（MCP 工具）两类；web_search 走下方本地检索注入。
        # 与 Claude 侧共用 web_tools 本地检索，把结果注入上下文让上游模型回答。
        # ponytail: 直接用用户末条消息作 query（不做模型驱动的多轮 query 改写），
        # 且工具循环（末尾为 tool）不重复检索；要精准检索需改走 MCP function 工具。
        ws_tool = _response_web_search_tool(body)
        if ws_tool is not None and not (
                oa.get("messages") and oa["messages"][-1].get("role") == "tool"):
            q = _response_search_query(body)
            if q:
                text = _do_web_search(q, ws_tool)
                block = f"Web search results for query: {q}\n\n{text}"
                last = oa["messages"][-1] if oa.get("messages") else None
                if last and last.get("role") == "user" and isinstance(last.get("content"), str):
                    last["content"] += "\n\n" + block
                else:
                    oa["messages"].append({"role": "user", "content": block})
                log(f"[responses][web_search] query={q[:80]!r} chars={len(text)}")
        model = oa.get("model") or ""
        if not route:
            oa["model"] = normalize_model(model, region)
            ensure_system_head(oa)
        elif fallback_model and model not in MODELS_BY_REGION[region]:
            oa["model"] = fallback_model
        payload = json.dumps(oa, ensure_ascii=False).encode("utf-8")
        payload = inline_local_images(payload)
        started = time.time()
        log(f"[responses] -> model={oa.get('model', '(default)')} msgs={len(oa.get('messages') or [])} "
            f"tools={len(oa.get('tools') or [])} via={'direct' if route else 'gateway'}")

        upstream, err = self._upstream(payload, route, region)
        if err:
            code, raw = err
            log(f"[responses] <- HTTP {code} {raw[:200]!r}")
            return self._send_json(code, json.loads(raw or b"{}") if raw[:1] in (b"{", b"[") else
                                   {"error": {"message": raw.decode("utf-8", "replace")}})
        log(f"[responses] <- {upstream.status} ({time.time() - started:.1f}s)")

        conv = codex_responses.ChatToResponsesStream(
            oa.get("model") or model,
            alias_map=codex_responses.tool_alias_map(body))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            n = 0
            for line in anthropic_compat.sse_lines(upstream):
                s = line.decode("utf-8", "replace").strip()
                if not s.startswith("data:"):
                    continue
                d = s[5:].strip()
                if d == "[DONE]":
                    break
                try:
                    chunk = json.loads(d)
                except json.JSONDecodeError:
                    continue
                for ev in conv.feed(chunk):
                    self.wfile.write(ev.encode("utf-8"))
                    n += 1
            for ev in conv.finish():
                self.wfile.write(ev.encode("utf-8"))
                n += 1
            self.wfile.flush()
            log(f"[responses] done events={n} total={time.time() - started:.1f}s")
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            upstream.close()

    def do_POST(self):
        # 路径可能是 /p/<pid>/v1/messages（指定直连 provider），先剥前缀再匹配路由。
        pid, url = split_pid(self.path.split("?", 1)[0])
        if url in ("/v1/chat/completions", "/v1/chat/completions/"):
            mode = "openai"
        elif url in ("/v1/messages", "/v1/messages/"):
            mode = "anthropic"
        elif url in ("/v1/responses", "/v1/responses/"):
            mode = "responses"
        else:
            return self._send_json(404, {"error": {"message": f"no such route: POST {self.path}"}})
        # OpenAI 路由（dsh / ekko 走这条）本身发的是 chat.completions 协议，
        # 不能发给 anthropic_native provider 的 /messages 端点（实测 lightvela 返回
        # 400 400002 tools[0].name invalid → dsh 报「DeepSeek API request failed」）。
        # 只有 anthropic 路由才能走原生 /messages 透传。
        route = provider_route(pid, self.server.server_port, force_chat=(mode != "anthropic"))
        region = gateway_region(pid)
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            return self._send_json(400, {"error": {"message": "invalid JSON body"}})

        # 直连 provider 时：把未知模型名兜底成 provider 配置的 model（provider_route 返回三元组）
        fallback_model = route[2] if route and len(route) > 2 else ""
        if mode == "anthropic":
            return self.handle_anthropic(body, route, fallback_model, region)
        if mode == "responses":
            return self.handle_responses(body, route, fallback_model, region)

        # 上游不支持非流式请求（实测 code 11101）→ 强制 stream=true。
        client_stream = body.get("stream") is True
        if not route:
            body["model"] = normalize_model(body.get("model"), region)
            ensure_system_head(body)
        elif fallback_model and body.get("model") not in MODELS_BY_REGION[region]:
            # 直连 provider 且模型名不在已知白名单 → 用 provider 配置的 model 兜底
            body["model"] = fallback_model
        body["stream"] = True
        # Claude Agent SDK（含 ekko studio 里的 claude）会在 system 首段塞入
        # `x-anthropic-billing-header: cc_entrypoint=sdk-cli`，WorkBuddy 上游据此判定
        # 「非官方客户端」→ 400 code=11128。Anthropic 路由已在 anthropic_compat 里剥掉，
        # OpenAI 路由（ekko 走这条）同样要剥。复用同一个清洗函数，保持两边一致。
        for _m in body.get("messages") or []:
            _c = _m.get("content")
            if isinstance(_c, str):
                _m["content"] = anthropic_compat._strip_channel_markers(_c)
            elif isinstance(_c, list):
                for _p in _c:
                    if isinstance(_p, dict) and isinstance(_p.get("text"), str):
                        _p["text"] = anthropic_compat._strip_channel_markers(_p["text"])
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        payload = inline_local_images(payload)
        started = time.time()
        model = body.get("model", "(default)")
        log(f"-> model={model} msgs={len(body.get('messages') or [])} via={'direct' if route else 'gateway'}")

        upstream, err = self._upstream(payload, route, region)
        if err:
            # 上游返回非 200（通常是 JSON 错误体）：原样回传，便于诊断。
            code, raw = err
            log(f"<- HTTP {code} {raw[:200]!r}")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        log(f"<- {upstream.status} ({time.time() - started:.1f}s)")

        if not client_stream:
            # 非流式：把上游 SSE 聚合成单个 chat.completion JSON。
            text, reasoning, finish, usage, cid, model_name = [], [], None, None, None, model
            try:
                for line in anthropic_compat.sse_lines(upstream):
                    line = line.strip()
                    if not line.startswith(b"data:"):
                        continue
                    raw = line[5:].strip()
                    if raw == b"[DONE]":
                        break
                    try:
                        chunk = json.loads(raw)
                    except Exception:
                        continue
                    cid = cid or chunk.get("id")
                    model_name = chunk.get("model") or model_name
                    if chunk.get("usage"):
                        usage = chunk["usage"]
                    for ch in chunk.get("choices") or []:
                        d = ch.get("delta") or {}
                        if d.get("content"):
                            text.append(d["content"])
                        if d.get("reasoning_content"):
                            reasoning.append(d["reasoning_content"])
                        if ch.get("finish_reason"):
                            finish = ch["finish_reason"]
            finally:
                upstream.close()
            msg = {"role": "assistant", "content": "".join(text)}
            if reasoning:
                msg["reasoning_content"] = "".join(reasoning)
            return self._send_json(200, {
                "id": cid or f"chatcmpl-{uuid.uuid4().hex}",
                "object": "chat.completion",
                "created": int(started),
                "model": model_name,
                "choices": [{"index": 0, "message": msg, "finish_reason": finish or "stop"}],
                "usage": usage or {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            })

        self.send_response(200)
        self.send_header("Content-Type", upstream.headers.get("Content-Type") or "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Access-Control-Allow-Origin", "*")
        # ponytail: 无 Content-Length 的流响应必须显式 close——否则客户端会一直等
        # 连接结束（BaseHTTPRequestHandler 不会自动加 chunked 终止块）。
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            # ponytail: SSE 是按行分帧的，必须逐行读——read(8192) 会阻塞到填满
            # 缓冲区或 EOF（上游 SSE 帧很小、结束连接慢），造成客户端长时间挂起。
            # 读到 [DONE] 即主动收尾（标准 OpenAI SSE 结束标志），不必等上游关连接。
            while True:
                line = upstream.readline()
                if not line:
                    break
                self.wfile.write(line)
                if line.strip() == b"data: [DONE]":
                    # SSE 事件以空行收尾：上游是 "data: [DONE]\n\n"，逐行读只拿到
                    # 第一行；不补空行的话严格解析器（如 dsh 的 eventsource-parser）
                    # 不会派发 [DONE]，报 "SSE stream ended without [DONE]"。
                    self.wfile.write(b"\n")
                    self.wfile.flush()
                    break
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass  # 客户端断开（用户点停止），正常收尾
        finally:
            upstream.close()


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.getenv("WB_SHIM_PORT", 15721))
    # 绑定地址：默认 127.0.0.1（给本机 desktop-agent 与 Claude shim）。
    # Linux 上额外试 172.17.0.1（docker0 网桥，供同宿主机容器接入，公网不可路由）；
    # macOS 没有 docker0，历史默认值把它写死会导致 OSError: [Errno 49] 直接起不来。
    # ponytail: 探测式绑定——本机没有的地址自动跳过，不因一个可选地址拖死整个 shim；
    # 想精确控制时显式设 WB_SHIM_BINDS（逗号分隔；无鉴权服务不要写 0.0.0.0）。
    raw_binds = os.getenv("WB_SHIM_BINDS", default_binds())
    servers = []
    bound = []
    for b in [x.strip() for x in raw_binds.split(",") if x.strip()]:
        try:
            servers.append(ThreadingHTTPServer((b, port), Handler))
            bound.append(b)
        except OSError as e:
            log(f"[bind] 跳过 {b}:{port}（{e}）")
    if not servers:
        log(f"❌ 所有绑定地址均不可用: {raw_binds}，退出")
        sys.exit(1)
    log(f"listening on {', '.join(bound)}:{port} -> cn={GATEWAY} ({len(MODELS)} models), "
        f"global={GATEWAY_GLOBAL} ({len(MODELS_GLOBAL)} models)")
    try:
        # 每个 server 一条 serve_forever 线程。
        # 不要用 selectors + _handle_request_noblock：那条路径会把监听 socket
        # setblocking(False)，accept 出来的连接继承非阻塞，http.server 的
        # rfile.readline() 在读到半包时抛 BlockingIOError → 连接被直接 RST。
        # 实测（2026-12-29）：httpx/anyio 客户端（desktop-agent 的流式请求、
        # 健康检查）几乎每次都 ReadError('')，而 curl 这种「一次 write 完整个
        # 请求」的客户端才偶然成功。多 server 用多线程即可，ThreadingHTTPServer
        # 本身每个连接也已开线程。
        import threading
        for s in servers:
            threading.Thread(target=s.serve_forever, daemon=True).start()
        threading.Event().wait()  # 主线程保持运行，Ctrl-C 走下面的 except
    except KeyboardInterrupt:
        pass
    finally:
        for s in servers:
            s.server_close()
