"""回归测试：claude 桥接调参（思考预算 / effort 档位）设置页 → CLI 子进程链路。

背景（2026-12-10）：134 分钟长任务的根因是 LLM 流式输出，砍思考预算是仅有的
有效旋钮之一（实测 glm-5.3-flash 同题：MAX_THINKING_TOKENS=2000 → 思考量约减半、
耗时 -33%）。两个旋钮从设置页一路注入到 claude 子进程环境：
  config.claude_thinking_budget → MAX_THINKING_TOKENS
  config.claude_effort_level   → CLAUDE_CODE_EFFORT_LEVEL

运行：python -m pytest tests/test_claude_tuning_env.py -q
"""
import inspect
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "agent_core"))

import claude_agent as ca  # noqa: E402


def _load_cfg(tmp_path, monkeypatch, budget, effort):
    """构造隔离的 AgentConfig 并写入磁盘（_claude_tuning_env 走 AgentConfig.load() 现读）。

    HOME 指到 tmp，避免读写真实 config.json。
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    import importlib
    import config as config_mod
    importlib.reload(config_mod)
    cfg = config_mod.AgentConfig()
    cfg.claude_thinking_budget = budget
    cfg.claude_effort_level = effort
    cfg.save()
    return cfg


def test_budget_positive_sets_env(tmp_path, monkeypatch):
    """预算>0 → 注入 MAX_THINKING_TOKENS。"""
    monkeypatch.setenv("MAX_THINKING_TOKENS", "999")  # 预置脏值，验证会被覆盖/清理
    cfg = _load_cfg(tmp_path, monkeypatch, 2000, "")
    env = ca._claude_tuning_env({"MAX_THINKING_TOKENS": "999"})
    assert env["MAX_THINKING_TOKENS"] == "2000"
    assert "CLAUDE_CODE_EFFORT_LEVEL" not in env


def test_budget_zero_strips_env(tmp_path, monkeypatch):
    """预算=0（默认，不限制）→ 移除 MAX_THINKING_TOKENS，CLI 回落 adaptive 自适应。"""
    cfg = _load_cfg(tmp_path, monkeypatch, 0, "")
    env = ca._claude_tuning_env({"MAX_THINKING_TOKENS": "999"})
    assert "MAX_THINKING_TOKENS" not in env


def test_effort_valid_sets_env(tmp_path, monkeypatch):
    """合法档位 → 注入 CLAUDE_CODE_EFFORT_LEVEL（小写归一）。"""
    cfg = _load_cfg(tmp_path, monkeypatch, 0, "LOW")
    env = ca._claude_tuning_env({})
    assert env["CLAUDE_CODE_EFFORT_LEVEL"] == "low"


def test_effort_invalid_strips_env(tmp_path, monkeypatch):
    """非法档位（load 侧白名单外的脏值）→ 不注入，CLI 跟随默认。"""
    cfg = _load_cfg(tmp_path, monkeypatch, 0, "ultra")
    env = ca._claude_tuning_env({"CLAUDE_CODE_EFFORT_LEVEL": "ultra"})
    assert "CLAUDE_CODE_EFFORT_LEVEL" not in env


def test_config_roundtrip_and_clamp(tmp_path, monkeypatch):
    """config save → load 往返保真；load 侧 clamp 把非法 effort 回落为空。"""
    import json
    cfg = _load_cfg(tmp_path, monkeypatch, 3000, "low")
    cfg_file = tmp_path / ".desktop_agent" / "config.json"
    data = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert data["claude_thinking_budget"] == 3000
    assert data["claude_effort_level"] == "low"

    # 脏值写入文件后 load 应 clamp 回安全值
    data["claude_thinking_budget"] = -5
    data["claude_effort_level"] = "bogus"
    cfg_file.write_text(json.dumps(data), encoding="utf-8")
    import importlib
    import config as config_mod
    importlib.reload(config_mod)
    loaded = config_mod.AgentConfig.load()
    assert loaded.claude_thinking_budget == 0  # 负数归零（不注入）
    assert loaded.claude_effort_level == ""  # 白名单外回落


def test_env_wiring_in_claude_env(tmp_path, monkeypatch):
    """_env() 整链路：预算/档位最终出现在 claude 子进程环境里。"""
    cfg = _load_cfg(tmp_path, monkeypatch, 2000, "low")
    env = ca._env("", "http://127.0.0.1:1", "k", "m")
    assert env["MAX_THINKING_TOKENS"] == "2000"
    assert env["CLAUDE_CODE_EFFORT_LEVEL"] == "low"
    # 原有注入不受影响
    assert env["IS_SANDBOX"] == "1"


def test_effort_override_wins_over_config(tmp_path, monkeypatch):
    """发送区请求级档位覆盖 Claude 全局 effort；none/minimal 视为不注入。"""
    _load_cfg(tmp_path, monkeypatch, 0, "low")
    env = ca._env("", "http://127.0.0.1:1", "k", "m", effort_override="high")
    assert env["CLAUDE_CODE_EFFORT_LEVEL"] == "high"
    env = ca._env("", "http://127.0.0.1:1", "k", "m", effort_override="none")
    assert "CLAUDE_CODE_EFFORT_LEVEL" not in env
