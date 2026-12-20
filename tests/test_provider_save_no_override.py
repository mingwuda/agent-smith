"""回归：新增厂商模型保存不应覆盖已有厂商模型。

覆盖两个已知写路径：
1. AgentConfig.set_model_order：model_order 只作为排序/新增依据，
   空列表或仅部分列表不得清空 provider 已有 models。
2. user_config.save_user_config：providers 按 provider 级合并，
   只提交新厂商时不得把旧厂商整包覆盖。
"""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agent_core"))


def test_set_model_order_empty_does_not_wipe_models():
    import config
    cfg = config.AgentConfig()
    cfg.providers["a"] = {"name": "a", "is_custom": True, "model": "m1", "models": ["m1", "m2"]}
    cfg.set_model_order("a", [])
    assert cfg.providers["a"]["models"] == ["m1", "m2"], "空 model_order 清空了已有模型"
    # 空 order 不应把 model_order 回写成空；它应按当前真实 models 保持排序。
    assert cfg.providers["a"]["model_order"] == ["m1", "m2"]
    # 重排 + 新增：order 是完整模型列表，提交顺序同时落库为 models / model_order
    cfg.set_model_order("a", ["m2", "m1", "m3"])
    assert cfg.providers["a"]["models"] == ["m2", "m1", "m3"]
    assert cfg.providers["a"]["model_order"] == ["m2", "m1", "m3"]


def test_user_config_providers_merged_by_provider():
    import user_config
    test_user = "__test_provider_save_no_override__"
    path = user_config._user_config_path(test_user)
    # 隔离：指向临时目录，避免污染真实用户配置
    tmp_dir = path.parent.parent
    user_config.USERS_DIR = tmp_dir

    try:
        # 第一次保存：两个厂商
        user_config.save_user_config(test_user, {
            "providers": {
                "openai": {"name": "OpenAI", "model": "gpt-1", "models": ["gpt-1", "gpt-2"]},
                "deepseek": {"name": "DeepSeek", "model": "v1", "models": ["v1"]},
            }
        })
        stored = user_config._load_user_config(test_user)["providers"]
        assert stored["openai"]["models"] == ["gpt-1", "gpt-2"]
        assert stored["deepseek"]["models"] == ["v1"]

        # 第二次只提交新厂商（模拟新增厂商保存）
        user_config.save_user_config(test_user, {
            "providers": {
                "newvendor": {"name": "New", "model": "n1", "models": ["n1"]},
            }
        })
        after = user_config._load_user_config(test_user)["providers"]
        # 已有厂商不得被覆盖
        assert after["openai"]["models"] == ["gpt-1", "gpt-2"], f"已有厂商 openai 被覆盖: {after}"
        assert after["deepseek"]["models"] == ["v1"], f"已有厂商 deepseek 被覆盖: {after}"
        # 新厂商正确写入
        assert after["newvendor"]["models"] == ["n1"]
    finally:
        # 清理测试用户配置
        p = user_config._user_config_path(test_user)
        if p.exists():
            p.unlink()
