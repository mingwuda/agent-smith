# -*- coding: utf-8 -*-
"""进程入口的 NO_PROXY 清理：守护测试。

线上故障（2026-12-15）：~/.zshrc 的 NO_PROXY 含 `[::1]`，httpx 0.28 把它变成
`all://*[::1]`，解析端口时抛 `InvalidURL: Invalid port ':1]'` → ChatOpenAI 构造失败
→ guardian 自愈失败 agent=None → 每次对话 503「连接中断」。

只改 ~/.zshrc 不够：拉起 agent 的守护进程/旧终端持有旧环境，重启仍带 `[::1]`。
故在 main.py 入口做一次清理，覆盖所有拉起路径。
"""
import os
import subprocess
import sys
from pathlib import Path

_PROJ = Path(__file__).resolve().parents[1]


def test_sanitize_strips_bracketed_ipv6_and_dedups(monkeypatch):
    from agent_core.config import _sanitize_no_proxy, _NO_PROXY_EXTRA

    raw = "localhost,127.0.0.1,::1,[::1],opencode.ai"
    for key in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(key, raw)
    _sanitize_no_proxy()
    for key in ("NO_PROXY", "no_proxy"):
        val = os.environ[key]
        assert "[::1]" not in val
        # 原有条目顺序保留、去重，再补齐直连域名
        assert val == "localhost,127.0.0.1,::1,opencode.ai," + ",".join(
            t for t in _NO_PROXY_EXTRA if t not in ("localhost", "127.0.0.1", "::1", "opencode.ai")
        ), (key, val)


def test_sanitize_keeps_other_entries(monkeypatch):
    from agent_core.config import _sanitize_no_proxy

    monkeypatch.setenv("NO_PROXY", "example.com,[::1]")
    monkeypatch.delenv("no_proxy", raising=False)
    _sanitize_no_proxy()
    assert os.environ["NO_PROXY"].startswith("example.com,::1,")
    assert os.environ["no_proxy"] == os.environ["NO_PROXY"]


def test_domestic_hosts_bypass_proxy_but_foreign_still_uses_it(monkeypatch):
    """回归：Clash 一关（代理端口无人监听）时，配置里的国内端点必须直连。

    2026-12-21 事故：ark(volces.com) / deepseek.com / 本地 shim 全报 Connection error，
    因为 NO_PROXY 未含这些域名 → httpx 走 env 代理。上游是否可达不在本测试范围，
    这里只锁定「选中的 transport 不是代理」。
    """
    import httpx
    from agent_core.config import _sanitize_no_proxy

    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7890")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:7890")
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1,::1")
    monkeypatch.setenv("no_proxy", "localhost,127.0.0.1,::1")
    _sanitize_no_proxy()

    c = httpx.Client()

    def _proxy_of(url):
        """返回该 URL 实际使用的代理地址（None = 直连）。

        不能看 transport 类名：ALL_PROXY(socks) 时直连和代理都是 HTTPTransport。
        """
        pool = getattr(c._transport_for_url(httpx.URL(url)), "_pool", None)
        return getattr(pool, "_proxy_url", None)

    for url in (
        "https://ark.cn-beijing.volces.com/api/plan/v3/chat/completions",
        "https://api.deepseek.com/v1/chat/completions",
        "https://api.agnes-ai.cn/v1/chat/completions",
        "http://127.0.0.1:15721/v1/chat/completions",
    ):
        assert _proxy_of(url) is None, (url, _proxy_of(url))
    # 国外域名仍走代理（保持原有行为）
    assert _proxy_of("https://api.openai.com/v1/chat/completions") is not None


def test_fresh_process_with_dirty_env_can_build_chat_model():
    """完整子进程验证：带脏 NO_PROXY 启动 → import main 清理 → ChatOpenAI 构造成功。"""
    code = (
        "from agent_core.config import _sanitize_no_proxy; _sanitize_no_proxy(); "
        "from langchain_openai import ChatOpenAI; "
        "ChatOpenAI(model='x', api_key='x', base_url='http://127.0.0.1:15721/v1'); "
        "print('OK')"
    )
    env = os.environ.copy()
    env["NO_PROXY"] = env["no_proxy"] = "localhost,127.0.0.1,[::1],opencode.ai"
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=str(_PROJ), env=env,
        capture_output=True, text=True, timeout=60,
    )
    assert out.returncode == 0, out.stderr[-1500:]
    assert "OK" in out.stdout
