#!/usr/bin/env python3
"""提交信息生成使用当前所选模型的回归自检（无网络、无外部依赖）。

跑法：python3 tests/check_commit_message_model.py
"""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent_core"))

import agent_init  # noqa: E402
import config as config_mod  # noqa: E402
import user_config  # noqa: E402
from api.routes import files as files_mod  # noqa: E402

def _make_cfg():
    return SimpleNamespace(
        active_provider="lightvela",
        model="auto",
        api_key="",
        base_url="",
        providers={
            "lightvela": {"model": "auto", "api_key": "lv-key", "base_url": "https://lightvela.example/v1", "models": ["auto"]},
            "workbuddy": {"model": "hy4flash-free", "api_key": "wb-key", "base_url": "http://127.0.0.1:15721/v1", "models": ["hy4std", "hy4flash-free"]},
        },
        llm_max_output_tokens=4096,
        api_max_retries=0,
        api_timeout_seconds=120.0,
        api_host_ips="",
        reasoning_effort="",
    )


# 1) 当前用户生效配置覆盖全局 active_provider（未传 composer 选择时的兜底）
base_cfg = _make_cfg()
orig_load = config_mod.AgentConfig.load
orig_effective = user_config.get_user_effective_config
config_mod.AgentConfig.load = classmethod(lambda cls: _make_cfg())
user_config.get_user_effective_config = lambda uid: {
    "active_provider": "workbuddy",
    "model": "hy4std",
    "api_key": "wb-key",
    "base_url": "http://127.0.0.1:15721/v1",
    "providers": dict(_make_cfg().providers),
}
try:
    user_cfg = files_mod._commit_config_for_user("alice")
    assert user_cfg.active_provider == "workbuddy"
    pid, model, key, url, _ = agent_init.resolve_provider_config(user_cfg)
    assert (pid, model, key, url) == ("workbuddy", "hy4flash-free", "wb-key", "http://127.0.0.1:15721/v1")

    # 用户配置中的 provider 已被删除时，不能把不存在的 provider 当默认
    user_config.get_user_effective_config = lambda uid: {
        "active_provider": "deleted-provider",
        "providers": dict(_make_cfg().providers),
    }
    stale_cfg = files_mod._commit_config_for_user("alice")
    assert stale_cfg.active_provider == "lightvela", stale_cfg.active_provider
    user_config.get_user_effective_config = lambda uid: {
        "active_provider": "workbuddy",
        "model": "hy4std",
        "api_key": "wb-key",
        "base_url": "http://127.0.0.1:15721/v1",
        "providers": dict(_make_cfg().providers),
    }

    # 2) 请求显式携带发送区选择时，按 provider+model 解析（而不是全局 lightvela）
    pid, model, key, url, _ = agent_init.resolve_provider_config(_make_cfg(), "hy4std", "workbuddy")
    assert (pid, model, key, url) == ("workbuddy", "hy4std", "wb-key", "http://127.0.0.1:15721/v1")

    # 3) 生成提交信息时把所选模型/档位传给 build_llm，并解析返回文本
    captured = {}

    class _FakeResp:
        content = '"feat: 使用所选模型生成提交信息"'

    class _FakeLLM:
        def invoke(self, messages):
            captured["prompt"] = messages[0].content
            return _FakeResp()

    def _fake_build_llm(cfg, model="", provider="", effort="", timeout=None):
        captured.update(cfg=cfg, model=model, provider=provider, effort=effort, timeout=timeout)
        return _FakeLLM()

    orig_build = agent_init.build_llm
    orig_cfg_for_user = files_mod._commit_config_for_user
    agent_init.build_llm = _fake_build_llm
    files_mod._commit_config_for_user = lambda uid: base_cfg
    try:
        msg = files_mod._llm_commit_message(
            "+ print('x')", "a.py | 1 +", [],
            provider="workbuddy", model="hy4std", reasoning_effort="HIGH", user_id="alice",
        )
    finally:
        agent_init.build_llm = orig_build
        files_mod._commit_config_for_user = orig_cfg_for_user
    assert msg == "feat: 使用所选模型生成提交信息", msg
    assert captured["model"] == "hy4std"
    assert captured["provider"] == "workbuddy"
    assert captured["effort"] == "HIGH"
    assert captured["timeout"] == 30
    assert "diff (节选)" in captured["prompt"]

    # 4) 路由层从请求体取出当前所选 provider/model/档位，并带上当前用户
    route_args = {}

    def _fake_route_llm(diff, stat, untracked, **kwargs):
        route_args.update(kwargs)
        return "feat: 路由传入所选模型"

    def _fake_git_rc(repo, *args, timeout=15):
        if args[:2] == ("diff", "HEAD"):
            return ("a.py | 1 +", "", 0) if "--stat" in args else ("+x", "", 0)
        if args[:1] == ("status",):
            return (" M a.py", "", 0)
        return ("", "", 0)

    orig_route_llm = files_mod._llm_commit_message
    orig_repo_root = files_mod._resolve_repo_root
    orig_git_rc = files_mod._git_rc
    files_mod._llm_commit_message = _fake_route_llm
    files_mod._resolve_repo_root = lambda request, project_id: ROOT
    files_mod._git_rc = _fake_git_rc
    try:
        req = SimpleNamespace(state=SimpleNamespace(user_id="alice"))
        resp = asyncio.run(files_mod.generate_commit_message(req, {
            "project_id": "", "provider": "workbuddy", "model": "hy4std", "reasoning_effort": "high",
        }))
    finally:
        files_mod._llm_commit_message = orig_route_llm
        files_mod._resolve_repo_root = orig_repo_root
        files_mod._git_rc = orig_git_rc
    assert resp == {"message": "feat: 路由传入所选模型", "fallback": False}, resp
    assert route_args == {
        "provider": "workbuddy", "model": "hy4std", "reasoning_effort": "high", "user_id": "alice",
    }, route_args

    # 4b) LLM 失败时必须显式标记 fallback，前端才能提示已降级而非假装模型生成成功
    files_mod._llm_commit_message = lambda *a, **k: None
    files_mod._resolve_repo_root = lambda request, project_id: ROOT
    files_mod._git_rc = _fake_git_rc
    try:
        req = SimpleNamespace(state=SimpleNamespace(user_id="alice"))
        resp = asyncio.run(files_mod.generate_commit_message(req, {"project_id": ""}))
    finally:
        files_mod._llm_commit_message = orig_route_llm
        files_mod._resolve_repo_root = orig_repo_root
        files_mod._git_rc = orig_git_rc
    assert resp == {"message": "chore: 更新 1 个文件", "fallback": True}, resp
finally:
    config_mod.AgentConfig.load = orig_load
    user_config.get_user_effective_config = orig_effective

# 5) 前端提交信息请求携带发送区当前选择
ws = (ROOT / "desktop" / "js" / "features" / "workspace.js").read_text(encoding="utf-8")
start = ws.index("async function commitGenerate()")
end = ws.index("async function commitDo(", start)
body = ws[start:end]
assert "composerProvider" in body and "composerReasoningEffort" in body
assert "provider: provider" in body and "model: model" in body
assert "reasoning_effort:" in body and "/files/generate-commit-message" in body
assert "d.fallback" in body and "modelLabel" in body

print("✅ 提交信息模型选择自检通过：使用当前选择的 provider/model/档位生成")
