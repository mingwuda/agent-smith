"""自检：claude 分支的 steps 落库后，刷新回放链路（lite 标记 + 详情接口）能还原。

复现根因：_claude_stream 此前用 add_message 存纯文本 → _decode_message_content
解析不出 steps → has_steps=False → 前端刷新后不重建工具卡片。
"""
import sys, os, tempfile, shutil
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "agent_core"))

tmp = tempfile.mkdtemp()
os.environ.setdefault("HOME", tmp)  # session_store 数据落临时目录
import importlib

import agent_core.session_store as ss
importlib.reload(ss)
from agent_core.services.agent_service import _save_assistant_result

uid, sid = "test_user", "test_session"
ss.create_session(uid, sid, session_id=sid)

steps = [
    {"type": "thought", "thought": "思考一下"},
    {"type": "tool_start", "step": 1, "tool": "Bash", "args": {"command": "ls"}},
    {"type": "tool_result", "step": 1, "tool": "Bash", "args": {"command": "ls"},
     "result": "agent_core\n", "error": False, "duration_ms": 120},
]
_save_assistant_result(uid, sid, "帮我看看目录", "目录里有 agent_core 等文件。",
                       steps=steps, model="claude")

# 1) lite 列表：has_steps 必须为 True（前端刷新后据此展开占位卡片）
sess = ss.get_session_lite(uid, sid, limit=10)
bots = [m for m in sess["messages"] if m["role"] == "assistant"]
assert bots and bots[-1].get("has_steps") is True, f"has_steps 缺失: {bots}"

# 2) 详情接口：必须能取回完整 steps（回放渲染的数据源）
detail = ss.get_message_detail(uid, sid, bots[-1]["index"])
assert detail.get("steps") == steps, f"steps 丢失: {detail.get('steps')}"
assert detail.get("content") == "目录里有 agent_core 等文件。"

# 3) 历史回灌不被污染：build_history_context 只取 text
from agent_core.claude_agent import build_history_context
raw = ss.get_session(uid, sid)["messages"]
h = build_history_context(raw)
assert "tool_start" not in h and "Bash" not in h, f"steps 泄漏进历史摘要:\n{h}"

shutil.rmtree(tmp, ignore_errors=True)
print("PASS: claude steps 落库 → has_steps 标记 → 详情回放 → 历史摘要不泄漏，全链路 OK")
