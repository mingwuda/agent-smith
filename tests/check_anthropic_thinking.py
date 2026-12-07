#!/usr/bin/env python3
"""shim 的 reasoning_content → Anthropic thinking 块翻译自检。

根因：上游 SSE 带 delta.reasoning_content，但 anthropic_compat 只转 text/tool_use，
Claude Code 收不到 thinking 块 → 用户看不到思考过程。跑法：
python3 tests/check_anthropic_thinking.py
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "agent_core"))

import anthropic_compat as ac  # noqa: E402


def _line(delta):
    return ("data: " + json.dumps({"choices": [{"delta": delta}]}) + "\n").encode()


def _translate(lines):
    starts, deltas, stops = [], [], 0
    for chunk in ac.sse_translate(lines, "hy4-flash-free", "msg_test"):
        s = chunk.decode() if isinstance(chunk, bytes) else chunk
        if "event: content_block_start" in s:
            starts.append(json.loads(s.split("data: ")[1].split("\n")[0])["content_block"]["type"])
        if "event: content_block_delta" in s:
            d = json.loads(s.split("data: ")[1].split("\n")[0])["delta"]
            deltas.append((d.get("type"), d.get("thinking") or d.get("text")))
        if "event: content_block_stop" in s:
            stops += 1
    return starts, deltas, stops


def main():
    done = b"data: [DONE]\n"

    # 1. reasoning 连续 delta 合成一个 thinking block，再 text、tool_use
    starts, deltas, stops = _translate([
        _line({"reasoning_content": "想A"}),
        _line({"reasoning_content": "想B"}),
        _line({"content": "答案"}),
        _line({"tool_calls": [{"index": 0, "id": "t1", "function": {"name": "Bash", "arguments": ""}}]}),
        done,
    ])
    assert starts == ["thinking", "text", "tool_use"], starts
    assert deltas == [("thinking_delta", "想A"), ("thinking_delta", "想B"),
                      ("text_delta", "答案")], deltas
    assert stops == 3, stops

    # 2. 无 reasoning 时行为不变（回归）
    starts, deltas, stops = _translate([_line({"content": "你好"}), done])
    assert starts == ["text"] and deltas == [("text_delta", "你好")] and stops == 1

    # 3. 只有 reasoning 也要正常收尾（thinking block 不能漏 content_block_stop）
    starts, deltas, stops = _translate([_line({"reasoning_content": "想完了"}), done])
    assert starts == ["thinking"] and deltas == [("thinking_delta", "想完了")] and stops == 1

    # 4. 非流式 from_openai 也带 thinking 块
    msg = ac.from_openai({"choices": [{"message": {
        "content": "答案", "reasoning_content": "思考"}}]}, "m", "id")
    assert msg["content"][0] == {"type": "thinking", "thinking": "思考"}, msg["content"]

    print("ALL PASS (4/4)")


if __name__ == "__main__":
    main()
