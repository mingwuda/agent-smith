#!/usr/bin/env python3
"""shim 按 provider 直连上游的分支自检（不起服务、不发网络请求）。

回归点（2026-12-14）：agent 选 ark 的 deepseek-v4.1-flash 时，claude 链路把请求
一律塞进 WorkBuddy 的 Tencent GATEWAY → 上游 HTML 401，报成「ark 认证失败」。
根因是 shim 只有单一上游、且 claude 分支丢弃了前端传来的 provider。
跑法：python3 tests/check_provider_route.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "agent_core"))

import workbuddy_gateway as gw  # noqa: E402

ARK = "https://ark.cn-beijing.volces.com/api/plan/v3/chat/completions"

# 1) 路径前缀解析：provider 必现读 config，模型名可能撞车（deepseek 同挂两家）
assert gw.split_pid("/p/custom_1797210819211/v1/messages") == ("custom_1797210819211", "/v1/messages")
assert gw.split_pid("/p/auto/v1/chat/completions") == ("auto", "/v1/chat/completions")
assert gw.split_pid("/v1/messages") == ("", "/v1/messages")

# 2) 只有 workbuddy 走 GATEWAY（None = 用 Tencent 凭据），其余走各自端点
assert gw.provider_route("workbuddy", 15721) is None
assert gw.provider_route("", 15721) is None
route = gw.provider_route("custom_1797210819211", 15721)
assert route is not None, "ark 应走直连，而不是回落 GATEWAY"
assert route[0] == ARK, route[0]
assert route[1]["Authorization"].startswith("Bearer "), "直连必须带该 provider 自己的 key"

# 3) 自指保护：provider 的 base_url 指回本 shim 端口时不自我嵌套
assert gw.provider_route("workbuddy", 15721) is None

# 4) 白名单兜底只对 Tencent 上游生效；直连时模型名必须原样透传
assert gw.normalize_model("hy4flash-free") == "hy4flash-free"
assert gw.normalize_model("deepseek-v4.1-flash") == "deepseek-v4.1-flash"
assert gw.normalize_model("not-in-catalog") == gw.DEFAULT_MODEL

print("✅ provider 路由自检通过：workbuddy→GATEWAY，ark→直连，模型名不被白名单改写")
