"""WorkBuddy OpenAI 兼容 shim 网关测试。

覆盖两层：
  1. 纯函数：设备指纹派生、请求头三件套（load_ctx / build_headers）
  2. 端到端：起真实 ThreadingHTTPServer，mock 上游 urlopen，用 http.client 发请求，
     验证强制 stream=true、SSE 逐行透传 + [DONE] 主动收尾、上游错误透传。

注意：conftest.py 已把 HOME 重定向到临时目录，网关的 TOKEN_FILE/DEVICE_FILE
默认也指向临时目录，绝不触碰真实凭据。测试里再 monkeypatch 到 tmp_path。
客户端刻意用 http.client 而非 urllib.request —— 后者被本测试 patch 掉以 mock 上游。
"""
import hashlib
import http.client
import importlib.util
import io
import json
import os
import sys
import threading
import urllib.error
import uuid
from pathlib import Path

import pytest
from http.server import ThreadingHTTPServer

# 独立加载网关模块（纯标准库、无相对 import），避免触发 agent_core 包的其他依赖。
# gateway 内部 `import anthropic_compat` 按裸模块名导入，需要 agent_core 在 sys.path
# （全量跑时会被其他测试注入而"碰巧"通过；这里显式注入，保证单文件也能跑）。
_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "agent_core"))
_spec = importlib.util.spec_from_file_location(
    "workbuddy_gateway", _ROOT / "agent_core" / "workbuddy_gateway.py"
)
gw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gw)

UID = "u-123"
TOKEN = "tok-abc"
SALT = "salty"


def _derive(purpose):
    """与网关 load_ctx 内 derive 同式，独立算一遍做交叉验证。"""
    return hashlib.sha256(
        f"{gw.NS}\0{SALT}\0{purpose}\0{UID}".encode()
    ).hexdigest()[:36]


@pytest.fixture
def token_files(monkeypatch, tmp_path):
    tf = tmp_path / "tokens.json"
    tf.write_text(json.dumps({"accounts": [
        {"uid": UID, "accessToken": TOKEN, "domain": "cn"}
    ]}), encoding="utf-8")
    df = tmp_path / "device.json"
    df.write_text(json.dumps({"salt": SALT}), encoding="utf-8")
    # load_ctx 走 workbuddy_cred.load()（vault 优先、快照回退），所以用环境变量锁定来源，
    # 而不是 monkeypatch gw.TOKEN_FILE —— 后者已不再是读取入口。
    monkeypatch.setenv("WB_TOKEN_FILE", str(tf))
    monkeypatch.setattr(gw, "DEVICE_FILE", str(df))
    return tf, df


class FakeUpstream:
    """行为像 urllib 响应：逐行读、有 status / headers.get / close。"""

    def __init__(self, lines, status=200, content_type="text/event-stream"):
        self.status = status
        self.headers = {"Content-Type": content_type}
        self._lines = [x if isinstance(x, bytes) else x.encode() for x in lines]
        self.closed = False

    def readline(self):
        return self._lines.pop(0) if self._lines else b""

    def close(self):
        self.closed = True


@pytest.fixture
def shim(token_files, monkeypatch):
    """起真实网关 server；mock 上游 urlopen，用 captured 交换 fake 响应。"""
    captured = {"requests": [], "upstream": None}

    def fake_urlopen(req, timeout=None):
        captured["requests"].append(req)
        up = captured["upstream"]
        if isinstance(up, Exception):
            raise up
        return up

    # 网关所有上游请求统一走 gw._urlopen（内部用无代理 opener），故在这里换掉它，
    # 而不是 patch 全局 urllib.request.urlopen。
    monkeypatch.setattr(gw, "_urlopen", fake_urlopen)

    server = ThreadingHTTPServer(("127.0.0.1", 0), gw.Handler)
    server.daemon_threads = True
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        yield server.server_address[1], captured
    finally:
        server.shutdown()
        server.server_close()
        t.join(timeout=5)


def _request(port, method, path, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, path, body=body, headers={"Content-Type": "application/json"})
    resp = conn.getresponse()
    data = resp.read()
    headers = {k.lower(): v for k, v in resp.getheaders()}
    status = resp.status
    conn.close()
    return status, headers, data


def _post(port, obj, path="/v1/chat/completions"):
    body = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
    return _request(port, "POST", path, body)


def _hdr(req, name):
    """urllib 会把 header 名 capitalize，故大小写不敏感地取。"""
    for k, v in req.headers.items():
        if k.lower() == name.lower():
            return v
    return None


# ---------- 纯函数层 ----------

def test_upstream_ignores_proxy_env(monkeypatch):
    """上游请求不得走环境代理。

    历史故障：网关启动时 shell 有 https_proxy，urllib 全局 opener 把代理固化，
    代理一关所有请求 Errno 61 → 502，对话全断。两个断言守住回归：
      1. _OPENER 里没有任何 ProxyHandler —— ProxyHandler({}) 传入空映射后不注册
         任何 http_open/https_open，add_handler 会把它丢掉，同时 build_opener
         又跳过了默认的 ProxyHandler 类，于是彻底没有代理路由。
         （换成 ProxyHandler() 不带参数则会读 getproxies()，等于没修。）
      2. 所有上游请求都经 _urlopen（唯一出口），不散落 urlopen。
    """
    # ProxyHandler 独有的 proxy_open，任何代理路由都必须由它驱动 —— 它不在就等于直连。
    leaked = [type(h).__name__ for h in gw._OPENER.handlers if hasattr(h, "proxy_open")]
    assert leaked == [], f"opener 里不该有任何代理 handler，实际有 {leaked}"

    # _urlopen 必须委派给 _OPENER，而不是绕过它去用全局 urlopen
    sentinel = object()
    calls = []

    class _Recorder:
        def open(self, req, timeout=None):
            calls.append((req, timeout))
            return sentinel

    monkeypatch.setattr(gw, "_OPENER", _Recorder())
    monkeypatch.setattr(gw.urllib.request, "urlopen", lambda *a, **k: pytest.fail("上游走了全局 urlopen"))
    assert gw._urlopen("req", 5) is sentinel
    assert calls == [("req", 5)]

def test_load_ctx_derives_stable_fingerprints(token_files):
    acct, uid, machine, session, region = gw.load_ctx()
    assert uid == UID
    assert acct["accessToken"] == TOKEN
    # sha256 前 36 位；两个 purpose 派生的值不同
    assert machine == _derive("machine")
    assert session == _derive("session")
    assert machine != session
    for v in (machine, session):
        assert len(v) == 36
        assert all(c in "0123456789abcdef" for c in v)


def test_load_ctx_rereads_token_file(token_files):
    """每次请求现读凭据 —— WorkBuddy 刷新 token 后无需重启网关。"""
    tf, _ = token_files
    gw.load_ctx()  # 第一次
    tf.write_text(json.dumps({"accounts": [
        {"uid": UID, "accessToken": "NEW-TOKEN", "domain": "cn"}
    ]}), encoding="utf-8")
    acct, *_ = gw.load_ctx()
    assert acct["accessToken"] == "NEW-TOKEN"


def test_build_headers_shape_and_fresh_ids():
    acct = {"accessToken": TOKEN, "domain": "cn"}
    h = gw.build_headers(acct, UID, "M" * 36, "S" * 36)
    assert h["Authorization"] == f"Bearer {TOKEN}"
    assert h["X-User-Id"] == UID
    assert h["X-Machine-ID"] == "M" * 36
    assert h["X-Session-ID"] == "S" * 36
    assert h["User-Agent"] == gw.UA
    assert h["X-Domain"] == "cn"
    # 会话三件套必须是合法且互不相同的 UUID
    ids = [h["X-Conversation-ID"], h["X-Conversation-Request-ID"], h["X-Conversation-Message-ID"]]
    assert len({str(uuid.UUID(i)) for i in ids}) == 3
    # 下次调用生成全新 id
    h2 = gw.build_headers(acct, UID, "M" * 36, "S" * 36)
    assert h2["X-Conversation-ID"] != h["X-Conversation-ID"]


def test_global_provider_uses_global_gateway_and_catalog(shim, tmp_path, monkeypatch):
    """workbuddy-global（dsh 国际区）走 workbuddy.ai 网关 + global 凭据 + global 目录。

    回归：shim 曾经只有 CN 网关一条路，global 的 provider 会被当成直连 provider
    （或落到 CN 网关），拿 CN token 打 workbuddy.ai 直接 401。
    """
    port, cap = shim
    vault = tmp_path / "vault" / "global"
    vault.mkdir(parents=True)
    (vault / "acct.json").write_text(json.dumps({
        "auth": {"accessToken": "GLOBAL-TOKEN", "domain": "www.workbuddy.ai"},
        "account": {"uid": "u-global"},
    }), encoding="utf-8")
    monkeypatch.setattr(gw.workbuddy_cred, "_VAULT_ROOT", tmp_path / "vault")
    monkeypatch.delenv("WB_TOKEN_FILE", raising=False)

    cap["upstream"] = FakeUpstream([
        'data: {"id":"1","choices":[{"delta":{"content":"ok"}}]}\n',
        "data: [DONE]\n",
    ])
    status, _headers, _body = _post(
        port,
        {"model": "gpt-6-astra", "messages": [{"role": "user", "content": "hi"}], "stream": True},
        path="/p/workbuddy-global/v1/chat/completions",
    )
    assert status == 200
    req = cap["requests"][0]
    assert req.full_url == gw.GATEWAY_GLOBAL
    assert _hdr(req, "Authorization") == "Bearer GLOBAL-TOKEN"
    assert _hdr(req, "Origin") == "https://www.workbuddy.ai"
    assert _hdr(req, "X-Domain") == "www.workbuddy.ai"
    assert json.loads(req.data)["model"] == "gpt-6-astra"

    status, _headers, body = _request(port, "GET", "/p/workbuddy-global/v1/models")
    assert status == 200
    assert "gpt-6-astra" in [m["id"] for m in json.loads(body)["data"]]


def test_global_gateway_prepends_system_head(shim, tmp_path, monkeypatch):
    """国际版网关首条消息必须是 system（11128 first message is not system prompt）。

    客户端只发 user 消息时 shim 必须补一条占位 system，否则整个 global 链路不可用。
    """
    port, cap = shim
    vault = tmp_path / "vault" / "global"
    vault.mkdir(parents=True)
    (vault / "acct.json").write_text(json.dumps({
        "auth": {"accessToken": "GLOBAL-TOKEN", "domain": "www.workbuddy.ai"},
        "account": {"uid": "u-global"},
    }), encoding="utf-8")
    monkeypatch.setattr(gw.workbuddy_cred, "_VAULT_ROOT", tmp_path / "vault")
    monkeypatch.delenv("WB_TOKEN_FILE", raising=False)

    cap["upstream"] = FakeUpstream([
        'data: {"id":"1","choices":[{"delta":{"content":"ok"}}]}\n',
        "data: [DONE]\n",
    ])
    status, _headers, _body = _post(
        port,
        {"model": "deepseek-v4.1-flash",
         "messages": [{"role": "user", "content": "hi"}], "stream": True},
        path="/p/workbuddy-global/v1/chat/completions",
    )
    assert status == 200
    sent = json.loads(cap["requests"][0].data)
    assert sent["messages"][0]["role"] == "system"
    assert sent["messages"][1]["role"] == "user"


def test_httpx_client_can_read_shim_response(shim, monkeypatch):
    """回归（2026-12-29）：shim 曾用 selectors + setblocking(False) 轮询 server，

    accept 出来的连接继承非阻塞 → http.server 读半包抛 BlockingIOError →
    连接被 RST。httpx/anyio 客户端（desktop-agent 的流式请求、/health 探测）
    于是 ReadError('')，表现为「Connection error」。

    这里用 httpx 发一次普通 GET：server 走 serve_forever（阻塞 accept）时能正常
    读到响应；若谁把主循环改回 selectors + 非阻塞 socket，这条会立刻失败。
    """
    import asyncio

    import httpx

    port, _cap = shim
    # 本机 shell 的 NO_PROXY 可能含 httpx 解析不了的 "[::1]"（见 config._sanitize_no_proxy），
    # 测试里清掉代理相关变量，避免把环境问题误报成 shim 问题。
    for name in ("NO_PROXY", "no_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                 "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)

    async def fetch():
        async with httpx.AsyncClient(timeout=5) as client:
            return await client.get(f"http://127.0.0.1:{port}/health")

    response = asyncio.run(fetch())
    assert response.status_code == 200
    assert response.json()["ok"] is True


# ---------- GET 端点 ----------

def test_health_endpoint(shim):
    port, _ = shim
    status, headers, body = _request(port, "GET", "/health")
    assert status == 200
    obj = json.loads(body)
    assert obj["ok"] is True
    assert obj["gateway"] == gw.GATEWAY


def test_models_endpoint_lists_all_models(shim):
    port, _ = shim
    status, _headers, body = _request(port, "GET", "/v1/models")
    assert status == 200
    obj = json.loads(body)
    assert obj["object"] == "list"
    ids = [m["id"] for m in obj["data"]]
    assert ids == gw.MODELS
    assert "hy4flash-free" in ids


def test_unknown_routes_404(shim):
    port, _ = shim
    assert _request(port, "GET", "/nope")[0] == 404
    assert _post(port, {}, path="/nope")[0] == 404


def test_options_cors_preflight(shim):
    port, _ = shim
    status, headers, body = _request(port, "OPTIONS", "/v1/chat/completions")
    assert status == 204
    assert body == b""
    assert headers["access-control-allow-origin"] == "*"
    assert "POST" in headers["access-control-allow-methods"]


# ---------- POST 主路径 ----------

def test_post_forces_stream_and_passthrough_sse(shim):
    """客户端要流式 → 强制上游 stream=true，SSE 原样透传。"""
    port, cap = shim
    cap["upstream"] = FakeUpstream([
        'data: {"id":"1","choices":[{"delta":{"content":"你好"}}]}\n',
        'data: {"id":"2","choices":[{"delta":{"content":"世界"}}]}\n',
        "data: [DONE]\n",
    ])
    status, headers, body = _post(port, {
        "model": "hy4flash-free",
        "messages": [{"role": "user", "content": "hi"}],
        "stream": True,
    })
    assert status == 200
    text = body.decode()
    assert "你好" in text and "世界" in text
    assert "[DONE]" in text
    assert headers["content-type"] == "text/event-stream"
    assert headers["access-control-allow-origin"] == "*"
    assert headers["connection"] == "close"

    req = cap["requests"][0]
    sent = json.loads(req.data)
    assert sent["stream"] is True  # 核心：强制流式
    assert sent["model"] == "hy4flash-free"
    # 上游请求头正确：Bearer token + 设备指纹
    assert _hdr(req, "Authorization") == f"Bearer {TOKEN}"
    assert _hdr(req, "X-Machine-ID") == _derive("machine")
    assert _hdr(req, "X-Session-ID") == _derive("session")
    assert cap["upstream"].closed is True  # 流结束后关闭上游


def test_post_non_stream_aggregates_json(shim):
    """客户端要非流式 → 上游仍强制 stream=true，但把 SSE 聚合成单个
    chat.completion JSON 返回（上游不支持非流式，实测 code 11101）。"""
    port, cap = shim
    cap["upstream"] = FakeUpstream([
        'data: {"id":"1","choices":[{"delta":{"content":"你好"}}]}\n',
        'data: {"id":"2","choices":[{"delta":{"content":"世界"}}]}\n',
        "data: [DONE]\n",
    ])
    status, headers, body = _post(port, {
        "model": "hy4flash-free",
        "messages": [{"role": "user", "content": "hi"}],
        "stream": False,
    })
    assert status == 200
    obj = json.loads(body.decode())  # 必须是合法 JSON，OpenAI SDK 才能解析
    assert obj["object"] == "chat.completion"
    assert obj["id"] == "1"
    msg = obj["choices"][0]["message"]
    assert msg["role"] == "assistant"
    assert msg["content"] == "你好世界"
    assert obj["choices"][0]["finish_reason"] == "stop"
    assert headers["access-control-allow-origin"] == "*"

    req = cap["requests"][0]
    assert json.loads(req.data)["stream"] is True  # 上游仍被强制流式


def test_post_sse_stops_at_done(shim):
    """流式透传读到 [DONE] 即主动收尾，不透传之后的帧（上游慢关连接时避免挂起）。"""
    port, cap = shim
    cap["upstream"] = FakeUpstream([
        "data: first\n",
        "data: [DONE]\n",
        "data: AFTER_DONE_SHOULD_NOT_APPEAR\n",
    ])
    _status, _headers, body = _post(port, {"model": "m", "messages": [], "stream": True})
    text = body.decode()
    assert "first" in text
    assert "AFTER_DONE_SHOULD_NOT_APPEAR" not in text


def test_post_trailing_slash_accepted(shim):
    port, cap = shim
    cap["upstream"] = FakeUpstream(["data: [DONE]\n"])
    status, _h, _b = _post(port, {"model": "m"}, path="/v1/chat/completions/")
    assert status == 200
    assert len(cap["requests"]) == 1


def test_post_invalid_json_400(shim):
    port, cap = shim
    status, _h, body = _post(port, b"not json")
    assert status == 400
    assert "invalid JSON" in body.decode()
    assert cap["requests"] == []  # 没打到上游


def test_post_upstream_http_error_passthrough(shim):
    """上游非 200：原样回传状态码和 body，便于诊断（不吞错误）。"""
    port, cap = shim
    err_body = b'{"error":{"message":"rate limited"}}'
    cap["upstream"] = urllib.error.HTTPError(
        gw.GATEWAY, 429, "Too Many", {}, io.BytesIO(err_body)
    )
    status, _h, body = _post(port, {"model": "m"})
    assert status == 429
    assert body == err_body


def test_post_upstream_exception_502(shim):
    port, cap = shim
    cap["upstream"] = RuntimeError("boom")
    status, _h, body = _post(port, {"model": "m"})
    assert status == 502
    assert "boom" in body.decode()


# ---------- Anthropic 服务端 web_search（Claude Code WebSearch） ----------

def test_anthropic_server_web_search_intercepted(shim, monkeypatch):
    """带 web_search_20250305 工具时，shim 本地检索并按 Anthropic SSE 回文本，
    不打上游（上游 OpenAI 协议不认服务端工具，会返回空调用）。"""
    port, cap = shim
    seen = {}

    def fake_search(tool, abody):
        seen["query"] = gw._web_search_query(abody)
        seen["tool"] = tool
        return "1. **asyncio docs**\n链接: https://docs.python.org/3/library/asyncio.html"

    monkeypatch.setattr(gw, "_run_web_search", fake_search)
    status, headers, body = _post(port, {
        "model": "m",
        "stream": True,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": "Perform a web search for the query: python asyncio"}]}],
        "tools": [{"type": "web_search_20250305", "name": "web_search",
                   "allowed_domains": ["docs.python.org"], "max_uses": 8}],
    }, path="/v1/messages")
    assert status == 200
    assert headers["content-type"].startswith("text/event-stream")
    text = body.decode()
    assert "content_block_delta" in text and "asyncio docs" in text
    assert "message_stop" in text
    assert seen["query"] == "python asyncio"
    assert seen["tool"]["allowed_domains"] == ["docs.python.org"]
    assert cap["requests"] == []  # 未打到上游


def test_anthropic_native_provider_passthrough(shim, monkeypatch, tmp_path):
    """anthropic_native provider 经 shim 透传 /v1/messages，且 web_search 仍在入口拦截。"""
    port, cap = shim
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps({"providers": {"lv": {
        "base_url": "https://lv.example/v1", "api_key": "k", "model": "auto",
        "anthropic_native": True}}}), encoding="utf-8")
    monkeypatch.setattr(gw, "CFG_FILE", str(cfg))

    route = gw.provider_route("lv", 15721)
    assert route[0] == "https://lv.example/v1/messages" and route[3] is True
    # Responses 路由翻译成 chat.completions 后不能发 /messages（实测 400002 tools 无效）
    chat_route = gw.provider_route("lv", 15721, force_chat=True)
    assert chat_route[0] == "https://lv.example/v1/chat/completions" and chat_route[3] is False

    sse_body = b'event: message_start\ndata: {"type":"message_start"}\n\nevent: message_stop\ndata: {"type":"message_stop"}\n\n'
    cap["upstream"] = FakeUpstream([sse_body], content_type="text/event-stream")
    cap["upstream"].read = lambda: sse_body
    status, headers, body = _post(port, {
        "model": "auto", "stream": True,
        "messages": [{"role": "user", "content": "hi"}],
    }, path="/p/lv/v1/messages")
    assert status == 200
    assert body == sse_body
    assert cap["requests"][0].full_url == "https://lv.example/v1/messages"
    assert _hdr(cap["requests"][0], "Authorization") == "Bearer k"


def test_anthropic_native_provider_openai_route_uses_chat_completions(shim, monkeypatch, tmp_path):
    """anthropic_native provider 的 /v1/chat/completions 不得走 /messages。

    回归（2026-12-30）：dsh（DeepSeek harness）用 chat.completions 协议请求
    lightvela（anthropic_native），shim 把请求发到了上游 /messages 端点 →
    上游 400 400002 tools[0].name invalid → dsh 报
    「DeepSeek API request to .../p/<pid>/v1 failed」。
    """
    port, cap = shim
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps({"providers": {"lv": {
        "base_url": "https://lv.example/v1", "api_key": "k", "model": "auto",
        "anthropic_native": True}}}), encoding="utf-8")
    monkeypatch.setattr(gw, "CFG_FILE", str(cfg))

    chat_sse = [b'data: {"choices":[{"delta":{"content":"hi"}}]}\n',
                b'data: [DONE]\n']
    cap["upstream"] = FakeUpstream(chat_sse, content_type="text/event-stream")
    status, _h, body = _post(port, {
        "model": "auto", "stream": True,
        "messages": [{"role": "user", "content": "hi"}],
    }, path="/p/lv/v1/chat/completions")
    assert status == 200
    assert cap["requests"][0].full_url == "https://lv.example/v1/chat/completions"
    assert b"hi" in body


# ---------- Codex Responses 服务端 web_search（与 Claude 共用本地检索） ----------

def test_responses_web_search_injected(shim, monkeypatch):
    """Codex 带 web_search 工具时复用 web_tools 检索，把结果注入上游上下文。"""
    port, cap = shim
    seen = {}

    def fake_search(query, tool=None):
        seen["query"] = query
        seen["tool"] = tool
        return "1. **Python docs** https://docs.python.org"

    monkeypatch.setattr(gw, "_do_web_search", fake_search)
    cap["upstream"] = FakeUpstream([
        b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n',
        b'data: [DONE]\n\n',
    ])
    status, headers, body = _post(port, {
        "model": "m", "stream": True,
        "input": [{"type": "message", "role": "user", "content": [
            {"type": "input_text", "text":
             "<conversation_history>旧摘要</conversation_history>\n\n今天有哪些科技新闻"}]}],
        "tools": [{"type": "function", "name": "exec_command", "parameters": {}},
                  {"type": "web_search"}],
    }, path="/v1/responses")
    assert status == 200
    assert headers["content-type"].startswith("text/event-stream")
    assert "response.completed" in body.decode()
    assert seen["query"] == "今天有哪些科技新闻"
    assert seen["tool"]["type"] == "web_search"
    oa = json.loads(cap["requests"][0].data.decode())
    assert "Web search results for query: 今天有哪些科技新闻" in oa["messages"][-1]["content"]
    assert "Python docs" in oa["messages"][-1]["content"]
    assert all(t["type"] == "function" for t in oa["tools"])


def test_responses_tool_loop_no_repeat_search(shim, monkeypatch):
    """工具循环里末尾是 tool 结果时不再重复检索。"""
    port, cap = shim
    calls = []
    monkeypatch.setattr(gw, "_do_web_search",
                        lambda query, tool=None: calls.append(query) or "result")
    cap["upstream"] = FakeUpstream([
        b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n',
        b'data: [DONE]\n\n',
    ])
    _post(port, {
        "model": "m", "stream": True,
        "input": [
            {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "查一下"}]},
            {"type": "function_call", "call_id": "c1", "name": "exec_command", "arguments": "{}"},
            {"type": "function_call_output", "call_id": "c1", "output": "done"},
        ],
        "tools": [{"type": "web_search"}],
    }, path="/v1/responses")
    assert calls == []
    oa = json.loads(cap["requests"][0].data.decode())
    assert "Web search results" not in json.dumps(oa["messages"], ensure_ascii=False)
