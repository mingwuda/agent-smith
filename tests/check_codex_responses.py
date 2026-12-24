#!/usr/bin/env python3
"""codex_responses 桥自检：Responses 请求 -> chat 请求 + chat SSE -> Responses 事件流。

覆盖（2026-12-24 用 fake server 对 codex 0.180 实测得到的真实形状）：
  to_chat：input_text/output_text 合并、developer->system、function_call->tool_calls、
           function_call_output->role=tool、reasoning/web_search 丢弃、instructions 归并
  流式：事件序 created→(added→delta→done)*→completed、done item 回填累积文本/参数、
        并行 tool_calls 按 index 串行化
跑法：python3 tests/check_codex_responses.py
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "agent_core"))

import codex_responses as cr  # noqa: E402


def main():
    body = {
        "model": "m1", "stream": True, "store": False,
        "instructions": "base instructions",
        "input": [
            {"type": "message", "role": "developer",
             "content": [{"type": "input_text", "text": "dev rules"}]},
            {"type": "message", "role": "user",
             "content": [{"type": "input_text", "text": "hi"},
                         {"type": "input_image", "image_url": "http://127.0.0.1:1/x.png"}]},
            {"type": "function_call", "call_id": "fc_1", "name": "exec_command",
             "arguments": "{\"cmd\":\"ls\"}"},
            {"type": "function_call_output", "call_id": "fc_1", "output": "a\nb"},
            {"type": "reasoning", "id": "rs_1", "summary": []},
        ],
        "tools": [
            {"type": "function", "name": "exec_command", "description": "d",
             "parameters": {"type": "object"}, "strict": False},
            {"type": "web_search", "external_web_access": True},
        ],
        "reasoning": {"summary": "auto"},
        "include": ["reasoning.encrypted_content"],
    }
    chat = cr.to_chat(body)
    # 1. 结构：system 合并 instructions+developer；user 消息保留；reasoning 丢弃
    roles = [m["role"] for m in chat["messages"]]
    assert roles == ["system", "user", "assistant", "tool"], roles
    assert chat["messages"][0]["content"] == "base instructions\n\ndev rules"
    # 2. 图片转 image_url part
    assert isinstance(chat["messages"][1]["content"], list)
    assert chat["messages"][1]["content"][1]["type"] == "image_url"
    # 3. function_call -> assistant tool_calls；output -> role=tool
    tc = chat["messages"][2]["tool_calls"][0]
    assert tc["id"] == "fc_1" and tc["function"]["name"] == "exec_command"
    assert chat["messages"][3] == {"role": "tool", "tool_call_id": "fc_1", "content": "a\nb"}
    # 4. 非 function 工具被丢弃
    assert [t["function"]["name"] for t in chat["tools"]] == ["exec_command"]

    # 流式转换：文本 + 思考 + 工具交错
    conv = cr.ChatToResponsesStream("m1")
    chunks = [
        {"choices": [{"delta": {"reasoning_content": "si"}}]},
        {"choices": [{"delta": {"content": "hello"}}]},
        {"choices": [{"delta": {"content": " world"}}]},
        {"choices": [{"delta": {"reasoning_content": "more"}}]},
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "id": "fc_a", "function": {"name": "f1", "arguments": "{\"x\":"}},
            {"index": 1, "id": "fc_b", "function": {"name": "f2", "arguments": "{}"}}]}}]},
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": "1}"}}]}}]},
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}],
         "usage": {"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12}},
    ]
    out = []
    for c in chunks:
        out.extend(conv.feed(c))
    out.extend(conv.finish())
    seq = [re.search(r"event: (\S+)", e).group(1) for e in out]
    # 5. created 在最前、completed 在最后，output_item.done 数量 = item 数
    assert seq[0] == "response.created" and seq[-1] == "response.completed", seq
    assert seq.count("response.output_item.done") == seq.count("response.output_item.added")
    # 6. done item 回填累积参数与文本
    done_items = [json.loads(re.search(r"data: (.*)", e).group(1))["item"]
                  for e in out if '"response.output_item.done"' in e]
    fc = [i for i in done_items if i["type"] == "function_call"]
    assert [i["name"] for i in fc] == ["f1", "f2"], fc  # 并行 index 串行化
    assert fc[0]["arguments"] == '{"x":1}' and fc[1]["arguments"] == "{}"
    msg = [i for i in done_items if i["type"] == "message"][0]
    assert msg["content"][0]["text"] == "hello world"
    rs = [i for i in done_items if i["type"] == "reasoning"]
    # reasoning 被文本打断 → 两个独立 item（块级语义）；全部拼接 = 原始 reasoning_content
    assert "".join(i["summary"][0]["text"] for i in rs) == "simore"
    # 7. usage 透传
    comp = json.loads(re.search(r"data: (.*)", out[-1]).group(1))
    assert comp["response"]["usage"]["input_tokens"] == 5
    assert comp["response"]["usage"]["output_tokens"] == 7

    print("ALL PASS (7/7)")


if __name__ == "__main__":
    main()
