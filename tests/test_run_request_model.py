"""验证 /run 与 /run/stream 支持按请求覆盖 model（模型级选择功能）。"""
from agent_core.main import app  # noqa: F401 — 触发 sys.path 注入
from agent_core.api.routes.agent import RunRequest


def test_run_request_accepts_model_override():
    req = RunRequest(message="hi", provider="workbuddy", model="glm-5.3-flash", reasoning_effort="high")
    assert req.provider == "workbuddy"
    assert req.model == "glm-5.3-flash"
    assert req.reasoning_effort == "high"


def test_run_request_model_defaults_empty():
    req = RunRequest(message="hi")
    assert req.model == ""
    assert req.provider == ""
    assert req.reasoning_effort == ""
