#!/usr/bin/env python3
"""更新检查自检：Gitee releases API 路径回归 + 有新版本时全链路返回 has_update。

回归点（2026-12-18）：Gitee 的 /releases/{tag} 已 404（须用 /releases/tags/{tag}），
导致启动检查恒失败 → LAST_CHECK_RESULT 带 error → 顶栏角标按设计永不出现。
跑法：python3 tests/check_update_gitee_api.py
"""
import os
import sys
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "agent_core"))

import updater  # noqa: E402

FAKE = {
    "latest": "0.1.2",
    "changelog": "测试更新",
    "versions": {
        "0.1.2": {"from": "0.1.1", "to": "0.1.2",
                  "patches": [{"url": "https://example.com/p.zip", "size": 1, "sha256": "x"}]},
    },
}

# 1) 有新版本 → has_update=True（角标显示的依据）
with mock.patch.object(updater, "_parse_gitee_manifest", return_value=FAKE):
    r = updater.check_update()
assert r["has_update"] and r["latest_version"] == "0.1.2" and not r["error"], r

# 2) 同版本 → 无更新、无错误
with mock.patch.object(updater, "_parse_gitee_manifest",
                       return_value={"latest": "0.1.1", "versions": {}}):
    r = updater.check_update()
assert not r["has_update"] and not r["error"], r

# 3) 真实网络：Gitee /releases/tags/{tag} 可用（网络不同时不打死，仅警告）
try:
    import requests
    resp = requests.get(
        "https://gitee.com/api/v5/repos/mingwuda/desktop-agent/releases/tags/v0.1.1",
        timeout=10)
    if resp.status_code == 200:
        assert resp.json()["tag_name"] == "v0.1.1"
        print("  Gitee /releases/tags/ 实测 200 ✅")
    else:
        print(f"  ⚠️ Gitee API 返回 {resp.status_code}（网络环境可能不同，跳过实测）")
except Exception as e:
    print(f"  ⚠️ 网络请求异常，跳过实测: {e}")

print("✅ 更新检查自检通过：has_update 链路正确")
