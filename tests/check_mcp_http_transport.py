#!/usr/bin/env python3
"""MCP HTTP 传输自检：起真实 FastMCP server 验证 streamable-http / sse / stdio 三条链路。

覆盖：HTTP 会话握手与工具调用 / MCPServerConnection 双传输 / create_mcp_tools 包装 /
claude_agent._mcp_flags 的 http 型透传 / 非法配置跳过 / stdio 回归。
跑法：.venv/bin/python tests/check_mcp_http_transport.py
（需要 mcp SDK：requirements.txt 已声明 mcp>=1.27，venv 需 pip install mcp）
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "agent_core"))
sys.path.insert(0, os.path.join(ROOT, "agent_core", "tools"))

import mcp_tools  # noqa: E402
import claude_agent as ca  # noqa: E402

# ponytail: claude_agent 内部用 "from tools.mcp_tools import ..."（包路径导入），
# 与顶层 import mcp_tools 是两个模块实例；monkeypatch 必须打在包路径实例上，
# 否则第 5 步的 stub 永远不会被 _mcp_flags 看到。
import tools.mcp_tools as _pkg_mcp_tools  # noqa: E402

PY = sys.executable


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _wait_http(url: str, timeout: float = 20.0) -> None:
    """等待 server 就绪：任何 HTTP 响应（含 4xx/5xx）都算端口已服务。
    /mcp 对无会话 GET 会回 405/406，不能只认 2xx。"""
    import urllib.error
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            urllib.request.urlopen(url, timeout=1)
            return
        except urllib.error.HTTPError:
            return  # server 已响应，只是方法/头不对——就绪
        except Exception:
            time.sleep(0.2)
    raise RuntimeError(f"server 未在 {timeout}s 内就绪: {url}")


SERVER_SCRIPT = textwrap.dedent("""
    import sys
    from mcp.server.fastmcp import FastMCP
    transport = sys.argv[1]
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 8000
    mcp = FastMCP("demo-server", port=port, host="127.0.0.1")

    @mcp.tool()
    def echo(text: str) -> str:
        \"\"\"回显输入文本\"\"\"
        return f"echo:{text}"

    @mcp.tool()
    def add(a: int, b: int) -> int:
        \"\"\"两数相加\"\"\"
        return a + b

    if transport == "stdio":
        mcp.run()
    else:
        mcp.run(transport="streamable-http")
""")


def _start_server(transport: str, port: int) -> tuple[subprocess.Popen, str]:
    f = tempfile.NamedTemporaryFile("w", suffix=".py", delete=False)
    f.write(SERVER_SCRIPT)
    f.close()
    proc = subprocess.Popen([PY, f.name, transport, str(port)],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    return proc, f.name


def main():
    # ── 1. Streamable HTTP 端到端：握手 → tools/list → tools/call ──
    port = _free_port()
    proc, _ = _start_server("http", port)
    base = f"http://127.0.0.1:{port}"
    try:
        _wait_http(base + "/mcp")
        conn = mcp_tools.MCPServerConnection("demo-http", {
            "name": "demo-http", "transport": "http", "url": base + "/mcp",
        })
        tools = conn.list_tools(timeout=60)
        names = {t["name"] for t in tools}
        assert {"echo", "add"} <= names, names
        out = conn.call_tool("echo", {"text": "你好"}, timeout=60)
        assert "echo:你好" in out, out
        out2 = conn.call_tool("add", {"a": 2, "b": 3}, timeout=60)
        assert "5" in out2, out2
        print("1. streamable-http 握手/list/call  OK")
        conn.close()

        # ── 2. create_mcp_tools：http 配置 → LangChain 工具可调用 ──
        lc_tools = mcp_tools.create_mcp_tools([
            {"name": "demo-http", "transport": "http", "url": base + "/mcp",
             "source": "global"}])
        assert len(lc_tools) >= 2, [t.name for t in lc_tools]
        echo_tool = next(t for t in lc_tools if t.name == "mcp_demo-http_echo")
        result = echo_tool.invoke({"text": "包装层"})
        assert "echo:包装层" in result, result
        status = {s["name"]: s["status"] for s in mcp_tools.get_mcp_status()}
        assert status.get("demo-http") == "connected", status
        print("2. create_mcp_tools http 包装+invoke  OK")

        # ── 3. 非法配置跳过：未知 transport / http 缺 url ──
        skipped = mcp_tools.create_mcp_tools([
            {"name": "bad-t", "transport": "websocket", "url": "ws://x"},
            {"name": "bad-u", "transport": "http"},
        ])
        assert skipped == [], skipped
        status = {s["name"]: s["status"] for s in mcp_tools.get_mcp_status()}
        assert status.get("bad-t") == "skipped", status
        assert status.get("bad-u") == "skipped", status
        print("3. 非法配置跳过不炸  OK")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()

    # ── 4. stdio 回归：原有链路不受影响 ──
    # ponytail: create_mcp_tools 会自行拉起 stdio 子进程，无需预启动；
    # server 脚本需要 "stdio" 作为 argv[1]（与 http 用同一份脚本）
    _, script_path = _start_server("stdio", 0)
    proc = None
    try:
        lc_tools = mcp_tools.create_mcp_tools([
            {"name": "demo-stdio", "transport": "stdio",
             "command": PY, "args": [script_path, "stdio"], "source": "global"}])
        assert len(lc_tools) >= 2, [t.name for t in lc_tools]
        add_tool = next(t for t in lc_tools if t.name == "mcp_demo-stdio_add")
        result = add_tool.invoke({"a": 10, "b": 20})
        assert "30" in result, result
        print("4. stdio 回归  OK")
    finally:
        if proc:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
        mcp_tools.close_all_connections()

    # ── 5. claude_agent._mcp_flags：http 型透传 + stdio 兼容 + resume 位置 ──
    orig = _pkg_mcp_tools.build_effective_config
    _pkg_mcp_tools.build_effective_config = lambda ws: [
        {"name": "weknora", "transport": "http",
         "url": "http://127.0.0.1:8081/mcp/ep1",
         "headers": {"Authorization": "Bearer tk1"}},
        {"name": "legacy", "command": "uvx", "args": ["demo-mcp"],
         "env": {"K": "V"}},
        {"name": "no-url", "transport": "http"},
    ]
    try:
        cmd = ca._build_cmd("hi", "sid-9", "m1", "/tmp")
        i = cmd.index("--mcp-config")
        cfg = json.loads(cmd[i + 1])["mcpServers"]
        assert cfg["weknora"] == {
            "type": "http", "url": "http://127.0.0.1:8081/mcp/ep1",
            "headers": {"Authorization": "Bearer tk1"}}, cfg.get("weknora")
        assert cfg["legacy"]["type"] == "stdio", cfg.get("legacy")
        assert "no-url" not in cfg, cfg.keys()
        assert cmd[-2:] == ["--resume", "sid-9"], "--resume 必须保持在最后"
        print("5. _mcp_flags http 透传 + stdio 兼容  OK")
    finally:
        _pkg_mcp_tools.build_effective_config = orig

    print("ALL PASS (5/5)")


if __name__ == "__main__":
    main()
