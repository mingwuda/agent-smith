"""P2 回归测试：单轮输出上限必须下发到模型实例。

背景（2026-12-14 实测）：ChatOpenAI 的 max_tokens 默认是 None（无上限），长上下文下
模型会「无限输出」（单轮 chunk 破万、耗时 310s+），而超时看门狗因「一直有数据」永不触发，
用户侧表现为「卡住」。本测试锁定：配置值必须真的传到 LLM 实例上。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from agent_core.main import app  # noqa: F401  触发 sys.path 注入

from agent_core.config import AgentConfig


def _config_with_limit(limit: int) -> AgentConfig:
    c = AgentConfig()
    c.llm_max_output_tokens = limit
    c.providers = {
        "test": {
            "model": "deepseek-chat",
            "api_key": "sk-test",
            "base_url": "https://example.invalid/v1",
            "models": ["deepseek-chat"],
        }
    }
    c.active_provider = "test"
    c.model = "deepseek-chat"
    return c


def test_max_output_tokens_reaches_llm():
    """配置了上限 → LLM 实例的 max_tokens 必须是该值（不能留在 None）。"""
    from agent_core.agent_init import AgentInitMixin

    cfg = _config_with_limit(4096)
    llm = AgentInitMixin._build_llm(_self_stub(cfg), "deepseek-chat", "test")
    assert getattr(llm, "max_tokens", None) == 4096, (
        f"max_tokens 未下发，实际={getattr(llm, 'max_tokens', None)}"
    )


def test_zero_limit_keeps_sdk_default():
    """显式配 0 = 不限 → 不强行塞值（尊重「用户要求不限」）。"""
    from agent_core.agent_init import AgentInitMixin

    cfg = _config_with_limit(0)
    llm = AgentInitMixin._build_llm(_self_stub(cfg), "deepseek-chat", "test")
    # ChatOpenAI 默认 None（不限）；关键是「不能变成某个我们臆造的数」
    assert getattr(llm, "max_tokens", None) is None


def test_default_config_has_a_limit():
    """默认配置必须有非零上限，否则又会退化成无上限（回归根因）。"""
    assert AgentConfig().llm_max_output_tokens > 0
    assert AgentConfig().llm_max_output_tokens <= 32768, "默认上限不应大到失去保护意义"


def test_claude_channel_gets_max_output_env():
    """claude CLI 通道同样要拿到上限（langchain 通道有，claude 通道曾完全没有）。

    事故形态：用户那次卡住走的正是 claude CLI 通道，单轮 chunk 10258 / 310s。
    若只修 langchain 通道，用户侧感受不到任何变化。
    """
    from agent_core.claude_agent import _env
    import os

    # _claude_tuning_env 内部走 AgentConfig.load()（文件+环境变量，环境变量优先），
    # 直接走环境变量这条真实链路，比 patch 模块对象更贴近线上行为。
    old = os.environ.get("AGENT_LLM_MAX_OUTPUT_TOKENS")
    os.environ["AGENT_LLM_MAX_OUTPUT_TOKENS"] = "4096"
    try:
        env = _env("/tmp", model="deepseek-chat")
    finally:
        if old is None:
            os.environ.pop("AGENT_LLM_MAX_OUTPUT_TOKENS", None)
        else:
            os.environ["AGENT_LLM_MAX_OUTPUT_TOKENS"] = old

    assert env.get("CLAUDE_CODE_MAX_OUTPUT_TOKENS") == "4096", (
        f"claude 通道未下发输出上限，实际={env.get('CLAUDE_CODE_MAX_OUTPUT_TOKENS')!r}"
    )


def test_claude_channel_zero_limit_unsets_env():
    """配 0 = 不限 → 不能残留旧值（否则「不限」永远不生效）。"""
    from agent_core.claude_agent import _env
    import os

    old = os.environ.get("AGENT_LLM_MAX_OUTPUT_TOKENS")
    old_flag = os.environ.pop("CLAUDE_CODE_MAX_OUTPUT_TOKENS", None)
    os.environ["AGENT_LLM_MAX_OUTPUT_TOKENS"] = "0"
    try:
        env = _env("/tmp", model="deepseek-chat")
    finally:
        if old is None:
            os.environ.pop("AGENT_LLM_MAX_OUTPUT_TOKENS", None)
        else:
            os.environ["AGENT_LLM_MAX_OUTPUT_TOKENS"] = old
        if old_flag is not None:
            os.environ["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = old_flag

    assert "CLAUDE_CODE_MAX_OUTPUT_TOKENS" not in env


def test_settings_route_accepts_max_output_tokens():
    """设置页参数必须能落库到 llm_max_output_tokens（前端调参入口回归）。

    事故形态（2026-12-23）：第三方网关报「exceeded the 8192 output token maximum」，
    该值就是本配置注入的，但设置页此前没有这个字段，用户只能改文件。
    """
    from agent_core.api.routes.system import SettingsRequest

    req = SettingsRequest()
    assert req.llm_max_output_tokens == 8192  # 默认与 AgentConfig 一致，不会悄悄变 0
    req2 = SettingsRequest(llm_max_output_tokens=32000)
    assert req2.llm_max_output_tokens == 32000


def test_reasoning_effort_reaches_llm():
    """配置 effort → 主模型必须携带 reasoning.effort；空值不得下发。"""
    from agent_core.agent_init import AgentInitMixin

    cfg = _config_with_limit(4096)
    cfg.reasoning_effort = "LOW"
    llm = AgentInitMixin._build_llm(_self_stub(cfg), "deepseek-chat", "test")
    assert getattr(llm, "reasoning", None) == {"effort": "low"}

    cfg.reasoning_effort = ""
    llm = AgentInitMixin._build_llm(_self_stub(cfg), "deepseek-chat", "test")
    assert getattr(llm, "reasoning", None) is None

    # 发送区请求级覆盖优先于全局设置；非法值回落到全局设置
    cfg.reasoning_effort = "low"
    llm = AgentInitMixin._build_llm(_self_stub(cfg), "deepseek-chat", "test", reasoning_effort="HIGH")
    assert getattr(llm, "reasoning", None) == {"effort": "high"}
    llm = AgentInitMixin._build_llm(_self_stub(cfg), "deepseek-chat", "test", reasoning_effort="bogus")
    assert getattr(llm, "reasoning", None) == {"effort": "low"}


def _self_stub(config):
    """最小 stub：_build_llm 依赖 self.config 与 self._resolve_provider_config。

    直接复用真实类的 _resolve_provider_config（它只读 self.config），
    避免在测试里复制一份 provider 解析逻辑（复制品会随源码漂移而失真）。
    """
    from agent_core.agent_init import AgentInitMixin

    class _Stub(AgentInitMixin):
        pass

    s = object.__new__(_Stub)   # 绕过 __init__（它需要完整 config，本测试只关心 _build_llm）
    s.config = config
    return s


if __name__ == "__main__":
    test_max_output_tokens_reaches_llm()
    test_zero_limit_keeps_sdk_default()
    test_default_config_has_a_limit()
    test_settings_route_accepts_max_output_tokens()
    test_reasoning_effort_reaches_llm()
    print("✅ 全部断言通过")
