"""SSE 事件协议的唯一标准定义。

`/run`、`/run/stream`、会话回放共用同一种帧格式：`data: {JSON}\\n\\n`，
JSON 必含 `type` 字段。所有事件类型集中登记在这里：

- 后端产出前经 `sse()` 校验 type，拼错会在开发期立刻报错；
- 前端 `desktop/js/features/streaming.js` 的 `handleStreamEvent()` 按同一套 type 分支；
- `tests/test_sse_schema.py` 校验前后端类型集合一致。

新增事件类型：先加进 `EVENT_TYPES`，再补前端 case 与文档。
"""
from __future__ import annotations

import json

EVENT_TYPES = frozenset({
    # 模型输出
    "token", "token_delta", "reasoning", "thought", "thought_delta",
    "llm_thinking", "llm_response", "narration",
    # 工具与执行轨迹
    "tool_start", "tool_output", "tool_result", "progress",
    "subagent_start", "subagent_end",
    # 流程与控制
    "todo", "context_compacted", "reflection", "llm_retry",
    "model_switch", "ping", "ask_user_modal", "inbox_next_turn", "permission_ask",
    "user_message_injected",
    # 终态
    "error", "done",
    # 插件扩展（前端 default 分支按 event 字段 dispatch）
    "plugin_event",
})


def sse(data: dict) -> str:
    """校验事件类型并序列化为一条 SSE 帧。"""
    event_type = data.get("type")
    if event_type not in EVENT_TYPES:
        raise ValueError(f"未知 SSE 事件类型: {event_type!r}")
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"
