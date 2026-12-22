"""Claude 入口选择 local 厂商模型时，端点应路由到该 local provider。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "agent_core"))

import claude_agent
from config import AgentConfig


def test_claude_local_model_routes_to_local_provider(monkeypatch, tmp_path):
    """回归：Qwen 模型只属于 local 厂商；用户从 anthropic 入口选了该模型时，
    应路由到 local 厂商的 shim 转发路径，而不是打官方 Anthropic。"""
    cfg = AgentConfig()
    cfg._normalize_providers()
    cfg.providers["local"] = {
        "name": "local",
        "is_custom": True,
        "api_key": "0000",
        "model": "Qwen3.5-9B-MLX-4bit",
        "base_url": "http://127.0.0.1:8000/v1",
        "models": ["Qwen3.5-9B-MLX-4bit"],
        "vision_models": [],
    }
    # anthropic 厂商没有 Qwen（它属于 local），api_key 非空（正常配置）
    cfg.providers["anthropic"] = {
        "name": "Anthropic",
        "is_custom": True,
        "api_key": "sk-ant-test",
        "model": "claude-sonnet-4-20250514",
        "base_url": "https://api.anthropic.com/v1",
        "models": ["claude-sonnet-4-20250514"],
        "vision_models": [],
    }
    monkeypatch.setattr(claude_agent, "SHIM_BASE_URL", "http://127.0.0.1:15721")
    monkeypatch.setattr(
        AgentConfig, "load",
        classmethod(lambda cls: cfg),
        raising=False,
    )

    base_url, api_key, model = claude_agent.resolve_endpoint(
        "Qwen3.5-9B-MLX-4bit", "anthropic")

    # 应路由到 local 厂商的 shim 转发路径，而非官方 Anthropic
    assert model == "Qwen3.5-9B-MLX-4bit"
    assert base_url == "http://127.0.0.1:15721/p/local"
    assert api_key == ""


def test_claude_native_provider_goes_through_shim(monkeypatch):
    """回归：anthropic_native provider（如 lightvela）也必须经 shim 转发，
    不能直连——直连会绕过 shim 的 WebSearch 服务端工具拦截（实测永远空结果）。"""
    cfg = AgentConfig()
    cfg._normalize_providers()
    cfg.providers["lightvela"] = {
        "name": "lightvela",
        "is_custom": True,
        "anthropic_native": True,
        "api_key": "sk-test",
        "model": "auto",
        "base_url": "https://token.lightvela.com/v1",
        "models": ["auto"],
        "vision_models": [],
    }
    monkeypatch.setattr(claude_agent, "SHIM_BASE_URL", "http://127.0.0.1:15721")
    monkeypatch.setattr(AgentConfig, "load", classmethod(lambda cls: cfg), raising=False)

    base_url, api_key, model = claude_agent.resolve_endpoint("auto", "lightvela")
    assert model == "auto"
    assert base_url == "http://127.0.0.1:15721/p/lightvela"
    assert api_key == ""
