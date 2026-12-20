"""回归测试：设置页 Add Model 后保存丢失。

根因：set_model_order 原先只保留"后端已存在"的模型(if m in models)，
且仅当"有删除"时才把 models 收缩写回。前端新增模型(order 有、后端 models 没有)
会被过滤掉、永不落库 → Add Model 后保存，刷新即消失。

修复：令 order 为该 provider 的权威完整模型列表，直接写入 models，
从而同时支持"新增"(order 有而 models 没有)与"删除"(order 没有而 models 有)。
"""
from agent_core.config import AgentConfig


def _make_cfg():
    cfg = AgentConfig()
    cfg._normalize_providers()
    # 添加一个自定义 provider
    cfg.update_provider(provider_id="myprovider", provider_name="My",
                        api_key="k", model="m1", base_url="http://x")
    return cfg


def test_add_model_then_save_persists_new_model():
    cfg = _make_cfg()
    # 后端此时只有初始模型 m1
    assert cfg.providers["myprovider"]["models"] == ["m1"]

    # 前端 Add Model：order = [m1, m2]（m2 是后端尚不存在的新模型）
    order = ["m1", "m2"]
    cfg.set_model_order("myprovider", order)

    # 新模型必须落库进 models（此前会被过滤掉 → bug）
    assert cfg.providers["myprovider"]["models"] == ["m1", "m2"]
    # model_order 也与 order 一致
    assert cfg.providers["myprovider"]["model_order"] == ["m1", "m2"]


def test_delete_model_via_order_still_works():
    cfg = _make_cfg()
    cfg.set_model_order("myprovider", ["m1", "m2", "m3"])
    assert cfg.providers["myprovider"]["models"] == ["m1", "m2", "m3"]

    # 删除 m2
    cfg.set_model_order("myprovider", ["m1", "m3"])
    assert cfg.providers["myprovider"]["models"] == ["m1", "m3"]
    assert cfg.providers["myprovider"]["model_order"] == ["m1", "m3"]


def test_add_model_also_appends_after_save_settings_flow():
    """模拟完整前端流程：update_provider(model=新模型) + set_model_order(order=含新模型)。"""
    cfg = _make_cfg()
    # Add Model 时 update_provider(model=m2) 会先 append
    cfg.update_provider(provider_id="myprovider", model="m2")
    assert "m2" in cfg.providers["myprovider"]["models"]
    # 然后 set_model_order 再次用完整 order 收敛
    cfg.set_model_order("myprovider", cfg.providers["myprovider"]["models"])
    assert cfg.providers["myprovider"]["models"] == ["m1", "m2"]


def test_deleting_active_model_falls_back():
    cfg = _make_cfg()
    cfg.set_model_order("myprovider", ["m1", "m2"])
    cfg.update_provider(provider_id="myprovider", model="m2")
    assert cfg.providers["myprovider"]["model"] == "m2"

    # 删除激活模型 m2 → 回退到 m1
    cfg.set_model_order("myprovider", ["m1"])
    assert "m2" not in cfg.providers["myprovider"]["models"]
    assert cfg.providers["myprovider"]["model"] == "m1"


def test_non_custom_provider_ignored():
    """非自定义 provider 的 models 不被收缩也不被扩展，仅 model_order 更新。"""
    cfg = _make_cfg()
    cfg.providers["builtin"] = {
        "name": "builtin", "is_custom": False, "models": ["b1"],
    }
    cfg.set_model_order("builtin", ["b1", "b2"])
    # model_order 记录完整 order
    assert cfg.providers["builtin"]["model_order"] == ["b1", "b2"]
    # 非自定义 provider 的 models 保持原样（不扩展也不收缩）
    assert cfg.providers["builtin"]["models"] == ["b1"]

def test_add_model_fills_missing_default_model():
    """回归：新增厂商里添加模型后，当前默认 model 为空也要自动补齐，否则前端显示未配置模型。"""
    cfg = AgentConfig()
    cfg._normalize_providers()
    # 模拟新增厂商：update_provider 未传 model，provider.model 为空
    cfg.providers["local"] = {
        "name": "local",
        "is_custom": True,
        "api_key": "sk-...",
        "model": "",
        "base_url": "http://127.0.0.1:8000/v1",
        "models": [],
        "vision_models": [],
    }
    assert cfg.providers["local"]["model"] == ""

    # 前端 persistOrder 提交完整模型列表（新模型落库）
    cfg.set_model_order("local", ["Qwen3.5-9B-MLX-4bit"])
    assert cfg.providers["local"]["models"] == ["Qwen3.5-9B-MLX-4bit"]
    assert cfg.providers["local"]["model_order"] == ["Qwen3.5-9B-MLX-4bit"]
    assert cfg.providers["local"]["model"] == "Qwen3.5-9B-MLX-4bit"


def test_delete_missing_default_model_falls_back_to_first():
    """回归：当前默认模型被删除/收缩掉时，自动回落到第一个模型。"""
    cfg = AgentConfig()
    cfg._normalize_providers()
    cfg.providers["local"] = {
        "name": "local",
        "is_custom": True,
        "api_key": "sk-...",
        "model": "missing",
        "base_url": "http://127.0.0.1:8000/v1",
        "models": ["missing", "keep"],
        "vision_models": ["missing"],
    }

    # 删除 missing，保留 keep
    cfg.set_model_order("local", ["keep"])
    assert cfg.providers["local"]["models"] == ["keep"]
    assert cfg.providers["local"]["model"] == "keep"
    assert cfg.providers["local"]["vision_models"] == []



def test_order_is_authoritative_for_every_provider():
    """回归（160759b 后的设计）：order 是权威完整模型列表，落库 models。

    DEFAULT_PROVIDERS 已清空，_normalize_providers 把所有 provider 统一为
    is_custom=True；order 里前端新提交的模型（哪怕后端此前没有）也要落库，
    不能再按"已存在模型"过滤——否则 Add Model 后保存丢失的 bug 复发。
    """
    cfg = AgentConfig()
    cfg._normalize_providers()
    cfg.providers["openai"] = {
        "name": "openai",
        "api_key": "sk-...",
        "model": "gpt-4o",
        "base_url": "https://api.openai.com/v1",
        "models": ["gpt-4o", "gpt-4o-mini"],
        "vision_models": ["gpt-4o"],
    }

    cfg.set_model_order("openai", ["gpt-4o", "gpt-4o-mini", "unknown-model"])

    # order 权威：新模型落库，model_order 与 models 一致
    assert cfg.providers["openai"]["models"] == ["gpt-4o", "gpt-4o-mini", "unknown-model"]
    assert cfg.providers["openai"]["model_order"] == ["gpt-4o", "gpt-4o-mini", "unknown-model"]
