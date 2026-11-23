"""provider / model 组合不一致时，_resolve_provider_config 必须自我纠正。

线上事故：请求带 provider=custom + model=hy4flash-free（前端下拉里残留了已改属
workbuddy 的模型），后端直接把「custom 的 base_url」配「workbuddy 的 model」发给
上游 → 400 `The supported API model names are deepseek-flash, deepseek-v4-pro,
but you passed hy4flash-free`。
"""
from types import SimpleNamespace

from agent_core.main import app  # noqa: F401 — 触发 agent_core 的 sys.path 注入
from agent_core.agent_init import AgentInitMixin


class _Agent(AgentInitMixin):
    """只用到 _resolve_provider_config，故不跑完整构造。"""

    def __init__(self, providers, active, default_model=""):
        self.config = SimpleNamespace(
            providers=providers,
            active_provider=active,
            model=default_model,
            api_key="",
            base_url="",
        )


PROVIDERS = {
    "custom": {
        "name": "deepseek",
        "model": "deepseek-v4-flash",
        "models": ["deepseek-v4-flash"],
        "api_key": "key-custom",
        "base_url": "https://api.deepseek.com/v1",
    },
    "workbuddy": {
        "name": "WorkBuddy",
        "model": "hy4flash-free",
        "models": ["hy4std", "hy4flash-free"],
        "api_key": "workbuddy-shim",
        "base_url": "http://127.0.0.1:15721/v1",
    },
    "__provider_order__": ["custom", "workbuddy"],  # 非 provider 条目，不能被当成 provider
}


def test_mismatched_model_follows_its_owner():
    """模型只属于 workbuddy → 跟随模型切换 provider（这是线上那次的正确结果）。"""
    pid, model, key, base_url, _ = _Agent(PROVIDERS, "custom")._resolve_provider_config(
        "hy4flash-free", "custom"
    )
    assert (pid, model) == ("workbuddy", "hy4flash-free")
    # 关键：必须换成 workbuddy 的凭据与地址，否则依旧打错上游
    assert key == "workbuddy-shim"
    assert base_url == "http://127.0.0.1:15721/v1"


def test_unknown_model_falls_back_to_provider_default():
    """模型任何 provider 都没有 → 回落该 provider 的默认模型，不改变 provider。"""
    pid, model, key, base_url, _ = _Agent(PROVIDERS, "custom")._resolve_provider_config(
        "no-such-model", "custom"
    )
    assert (pid, model) == ("custom", "deepseek-v4-flash")
    assert key == "key-custom"
    assert base_url == "https://api.deepseek.com/v1"


def test_ambiguous_model_falls_back_to_provider_default():
    """两个**别的** provider 都有同名模型 → 归属不唯一，不能猜，回落默认模型。"""
    providers = {
        "a": {"model": "m-a", "models": ["m-a"], "base_url": "http://a"},
        "b": {"model": "m-b", "models": ["m-b", "shared"], "base_url": "http://b"},
        "c": {"model": "m-c", "models": ["m-c", "shared"], "base_url": "http://c"},
    }
    pid, model, _key, base_url, _ = _Agent(providers, "a")._resolve_provider_config("shared", "a")
    assert (pid, model) == ("a", "m-a")
    assert base_url == "http://a"


def test_matched_model_untouched():
    """正常组合不受影响（不得改变原有行为）。"""
    pid, model, key, base_url, _ = _Agent(PROVIDERS, "custom")._resolve_provider_config(
        "hy4flash-free", "workbuddy"
    )
    assert (pid, model, key) == ("workbuddy", "hy4flash-free", "workbuddy-shim")
    assert base_url == "http://127.0.0.1:15721/v1"


def test_provider_default_model_used_when_no_override():
    pid, model, _k, _b, _ = _Agent(PROVIDERS, "custom")._resolve_provider_config()
    assert (pid, model) == ("custom", "deepseek-v4-flash")


def test_provider_order_entry_not_treated_as_provider():
    """__provider_order__ 是 list，遍历 providers 时不能崩。"""
    pid, model, _k, _b, _ = _Agent(PROVIDERS, "custom")._resolve_provider_config("hy4std", "custom")
    assert (pid, model) == ("workbuddy", "hy4std")
