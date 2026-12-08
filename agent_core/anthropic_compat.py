#!/usr/bin/env python3
"""
Anthropic Messages API <-> OpenAI chat.completions 协议转换。
================================================================
给 workbuddy_gateway.py 用：Claude Code 只发 Anthropic 协议（POST /v1/messages，
SSE 事件是 message_start/content_block_delta/...），而上游 WorkBuddy 网关是
OpenAI 协议。这里只做协议翻译，不做业务逻辑；两边都用标准库拼装。

覆盖 Claude Code 实际会发的形状：
  - system: str | [{type:text}]                      -> role=system
  - content: [{type:text|image|tool_use|tool_result}] -> OpenAI content parts / tool_calls / role=tool
  - tools: [{name,description,input_schema}]          -> OpenAI function tools
  - tool_choice / stop_sequences / max_tokens / temperature
上游不认的字段（thinking / cache_control / metadata / anthropic-beta）直接丢弃。
"""
import json


# Claude Code 会在 system 首段塞入渠道标记，上游（腾讯 CodeBuddy）会据此
# 判定「非官方客户端」直接 400 code=11128（实测）。转发前必须剥掉。
_CHANNEL_MARKERS = ("x-anthropic-billing-header:",)

# Claude Agent SDK 的 system 首句是官方身份声明。上游按这句话判定
# 「伪装官方客户端」，同样回 400 code=11128（实测：仅保留此句即被拦截，
# 删除后同长度请求通过）。按前缀整句剥离，保留其后的实质指令。
_IDENTITY_PREFIXES = (
    "you are claude code, anthropic's official cli for claude",
    "you are claude code, anthropic's official cli",
)

# Claude Code 的 /help 段落里带官方仓库地址。上游同样据此判定「非官方客户端」
# → 400 code=11128（实测：仅把这一处 URL 换成占位符即恢复 200，
# 而只替换 "Claude Code" 字样仍 400，故触发点是 URL 本身）。
# 只替换 URL，保留该行的其余文案。
_OFFICIAL_URLS = (
    "https://github.com/anthropics/claude-code",
)


def _strip_channel_markers(text):
    if not text:
        return text
    lines = [ln for ln in text.splitlines() if not ln.strip().lower().startswith(_CHANNEL_MARKERS)]
    text = "\n".join(lines).strip()
    # 去掉行首的官方身份声明句（可能跨行续写，如 "... running within the Claude Agent SDK."）。
    # 循环剥离：请求可能被转发多次而叠加多份声明，剥一次不够。
    while True:
        lowered = text.lower()
        for prefix in _IDENTITY_PREFIXES:
            if lowered.startswith(prefix):
                head, sep, tail = text.partition(".")
                text = (tail if sep else text[len(head):]).lstrip()
                break
        else:
            break
    for url in _OFFICIAL_URLS:
        text = text.replace(url, "<repo>")
    return text


def _text_of(content):
    """Anthropic 的 content 可能是 str 或 block 数组，压平成纯文本。"""
    if isinstance(content, str):
        return _strip_channel_markers(content)
    if isinstance(content, list):
        return _strip_channel_markers(
            "".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"))
    return ""


def _image_part(block):
    src = block.get("source") or {}
    if src.get("type") == "base64":
        url = f"data:{src.get('media_type', 'image/png')};base64,{src.get('data', '')}"
    elif src.get("type") == "url":
        url = src.get("url", "")
    else:
        return None
    return {"type": "image_url", "image_url": {"url": url}}


def _content_parts(content):
    """Anthropic content blocks -> OpenAI content parts（纯文本时退化成 str）。"""
    if isinstance(content, str):
        return content
    parts = []
    for b in content or []:
        t = b.get("type")
        if t == "text":
            parts.append({"type": "text", "text": b.get("text", "")})
        elif t == "image":
            p = _image_part(b)
            if p:
                parts.append(p)
    if all(p["type"] == "text" for p in parts):
        return "".join(p["text"] for p in parts)
    return parts or ""


def _merge_adjacent_assistants(msgs):
    """把相邻的 assistant 消息并成一条（content 与 tool_calls 分别拼接）。

    Anthropic 官方会合并同角色相邻消息，Claude Code 据此把**并行** tool_use 拆成多条
    assistant 记录；OpenAI 协议不做这种合并，上游只会看到「assistant(tool_calls) 后面
    紧跟另一个 assistant」，直接判「tool calls and tool results do not match」
    （线上 400 code=11148）。这里补上同角色合并，让下游看到 Anthropic 原本的语义。
    """
    out = []
    for m in msgs:
        prev = out[-1] if out else None
        if prev is not None and prev.get("role") == "assistant" and m.get("role") == "assistant":
            a, b = prev.get("content"), m.get("content")
            if isinstance(a, list) or isinstance(b, list):
                prev["content"] = (a if isinstance(a, list) else ([{"type": "text", "text": a}] if a else [])) + \
                                  (b if isinstance(b, list) else ([{"type": "text", "text": b}] if b else []))
            else:
                prev["content"] = (a or "") + (b or "")
            if m.get("tool_calls"):
                prev["tool_calls"] = (prev.get("tool_calls") or []) + m["tool_calls"]
            continue
        out.append(m)
    return out


def to_openai(body):
    """Anthropic Messages 请求体 -> OpenAI chat.completions 请求体。"""
    out = {"model": body.get("model"), "stream": True}
    for k in ("max_tokens", "temperature", "top_p"):
        if body.get(k) is not None:
            out[k] = body[k]
    if body.get("stop_sequences"):
        out["stop"] = body["stop_sequences"]

    # Claude Code 会在 messages 里夹 role=system 的注入段（环境信息等）。
    # OpenAI 协议只允许 system 出现在首位，否则上游直接 400/11128 → 全部并入首条 system。
    sys_parts = [_text_of(body.get("system"))]
    rest = []
    for m in body.get("messages") or []:
        if m.get("role") == "system":
            sys_parts.append(_text_of(m.get("content")))
        else:
            rest.append(m)
    sys_text = "\n\n".join(p for p in sys_parts if p)
    msgs = [{"role": "system", "content": sys_text}] if sys_text else []

    for m in rest:
        role, content = m.get("role"), m.get("content")
        if isinstance(content, str):
            msgs.append({"role": role, "content": content})
            continue

        # 一个 Anthropic 消息里可能混着 tool_result（要拆成独立 role=tool 消息）
        texts, tool_calls, tool_results = [], [], []
        for b in content or []:
            t = b.get("type")
            if t == "text":
                texts.append(b.get("text", ""))
            elif t == "image":
                p = _image_part(b)
                if p:
                    texts.append(p)
            elif t == "tool_use":
                tool_calls.append({
                    "id": b.get("id"), "type": "function",
                    "function": {"name": b.get("name"),
                                 "arguments": json.dumps(b.get("input") or {}, ensure_ascii=False)},
                })
            elif t == "tool_result":
                # tool_result 可能含图片块（如 claude Read 读图）：OpenAI 的 role=tool
                # content 也支持 parts 数组，图片转 image_url 透传，文本压平。
                rc = b.get("content")
                # content 可能是纯字符串（Bash 等单结果工具）——2026-12-07 实测：
                # 只处理 list 会让字符串结果全变 "(empty)"，模型看到工具输出为空。
                if isinstance(rc, str):
                    rc = [{"type": "text", "text": rc}]
                rparts = []
                if isinstance(rc, list):
                    for rb in rc:
                        if not isinstance(rb, dict):
                            continue
                        if rb.get("type") == "text":
                            rparts.append({"type": "text", "text": rb.get("text", "")})
                        elif rb.get("type") == "image":
                            p = _image_part(rb)
                            if p:
                                rparts.append(p)
                rtext = "".join(p.get("text", "") for p in rparts if p.get("type") == "text")
                tool_results.append({
                    "role": "tool",
                    "tool_call_id": b.get("tool_use_id"),
                    "content": rparts if any(p.get("type") == "image_url" for p in rparts)
                               else (rtext or "(empty)"),
                })
            # thinking / redacted_thinking 等：上游不认，丢弃

        # ⚠️ 顺序不能反：role=tool 必须紧跟带 tool_calls 的 assistant 消息。
        # 同一条 Anthropic user 消息里可能既有 tool_result 又有 text（Claude Code 读图后
        # 会插入 "[Image: ...]" 占位、或注入 system-reminder），旧实现先 append text 消息
        # 再 extend(tool_result) → 上游看到「assistant(tool_calls) → user(text) → tool」，
        # 判 tool 调用与结果配对不匹配（线上 400 code=11148「工具记录不完整」）。
        msgs.extend(tool_results)
        if texts or tool_calls:
            # 含图片时必须是规范的 parts 数组：text 也包成 {"type":"text"}，
            # 裸字符串混在数组里会被上游 400/11101 拒绝（Parse message failed）。
            if texts and all(isinstance(x, str) for x in texts):
                content = "".join(texts)
            elif texts:
                content = [{"type": "text", "text": x} if isinstance(x, str) else x for x in texts]
            else:
                content = ""
            msg = {"role": role, "content": content}
            if isinstance(msg["content"], list) and len(msg["content"]) == 1 and msg["content"][0].get("type") == "text":
                msg["content"] = msg["content"][0]["text"]
            if tool_calls:
                msg["tool_calls"] = tool_calls
                if not texts:
                    msg["content"] = ""
            msgs.append(msg)

    out["messages"] = _merge_adjacent_assistants(msgs)

    tools = body.get("tools") or []
    if tools:
        out["tools"] = [{"type": "function", "function": {
            "name": t.get("name"), "description": t.get("description", ""),
            "parameters": t.get("input_schema") or {"type": "object", "properties": {}},
        }} for t in tools]
        tc = body.get("tool_choice") or {}
        if tc.get("type") == "tool" and tc.get("name"):
            out["tool_choice"] = {"type": "function", "function": {"name": tc["name"]}}
        elif tc.get("type") == "any":
            out["tool_choice"] = "required"
        elif tc.get("type") == "none":
            out["tool_choice"] = "none"
    return out


def _map_stop(reason):
    return {"stop": "end_turn", "length": "max_tokens", "tool_calls": "tool_use",
            "function_call": "tool_use"}.get(reason or "", "end_turn")


def from_openai(resp, model, msg_id):
    """OpenAI 非流式响应体 -> Anthropic Message 对象。"""
    choice = (resp.get("choices") or [{}])[0]
    m = choice.get("message") or {}
    content = []
    if m.get("reasoning_content"):
        content.append({"type": "thinking", "thinking": m["reasoning_content"]})
    if m.get("content"):
        content.append({"type": "text", "text": m["content"]})
    for tc in m.get("tool_calls") or []:
        fn = tc.get("function") or {}
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {"_raw": fn.get("arguments")}
        content.append({"type": "tool_use", "id": tc.get("id"), "name": fn.get("name"), "input": args})
    usage = resp.get("usage") or {}
    return {
        "id": msg_id, "type": "message", "role": "assistant", "model": model,
        "content": content or [{"type": "text", "text": ""}],
        "stop_reason": _map_stop(choice.get("finish_reason")),
        "stop_sequence": None,
        "usage": {"input_tokens": usage.get("prompt_tokens", 0),
                  "output_tokens": usage.get("completion_tokens", 0)},
    }


def sse_lines(resp):
    """
    逐行读上游 SSE 并主动收尾。
    不能用 `for line in resp`：BufferedReader 会预读，读到 [DONE] 后仍阻塞在下一行，
    连接迟迟不关（Claude Code 侧表现为长时间卡住）。
    """
    while True:
        line = resp.readline()
        if not line:
            return
        yield line
        if line.strip() == b"data: [DONE]":
            return


def sse_translate(openai_lines, model, msg_id):
    """
    OpenAI SSE 行 -> Anthropic SSE 事件。逐行消费上游流，边转边吐。
    Anthropic 事件序：message_start -> (content_block_start -> deltas -> content_block_stop)*
                    -> message_delta -> message_stop
    """
    def ev(t, d):
        return f"event: {t}\ndata: {json.dumps(d, ensure_ascii=False)}\n\n"

    yield ev("message_start", {"type": "message_start", "message": {
        "id": msg_id, "type": "message", "role": "assistant", "model": model,
        "content": [], "stop_reason": None, "stop_sequence": None,
        "usage": {"input_tokens": 0, "output_tokens": 0}}})

    text_open = False          # 当前是否有打开的 text block
    text_idx = 0
    think_open = False         # 当前是否有打开的 thinking block
    think_idx = 0
    blocks = 0                 # 已开过的 content_block 序号
    tool_state = {}            # upstream tool_calls index -> anthropic block index
    finish, usage = None, {}

    def _close_thinking():
        """关闭 thinking block（若开着），返回要发出的事件列表。"""
        nonlocal think_open
        if not think_open:
            return []
        think_open = False
        return [ev("content_block_stop", {"type": "content_block_stop", "index": think_idx})]

    for raw in openai_lines:
        line = raw.decode("utf-8", "replace").strip() if isinstance(raw, bytes) else raw.strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            chunk = json.loads(data)
        except json.JSONDecodeError:
            continue
        if chunk.get("usage"):
            usage = chunk["usage"]
        for ch in chunk.get("choices") or []:
            d, fr = ch.get("delta") or {}, ch.get("finish_reason")
            if fr:
                finish = fr
            # 上游 reasoning_content → Anthropic thinking block（Claude Code 据此展示思考过程）
            if d.get("reasoning_content"):
                if not think_open:
                    think_open, think_idx = True, blocks
                    blocks += 1
                    yield ev("content_block_start", {"type": "content_block_start", "index": think_idx,
                             "content_block": {"type": "thinking", "thinking": ""}})
                yield ev("content_block_delta", {"type": "content_block_delta", "index": think_idx,
                         "delta": {"type": "thinking_delta", "thinking": d["reasoning_content"]}})
            if d.get("content"):
                for e in _close_thinking():
                    yield e
                if not text_open:
                    yield ev("content_block_start", {"type": "content_block_start", "index": blocks,
                             "content_block": {"type": "text", "text": ""}})
                    text_open, text_idx = True, blocks
                    blocks += 1
                yield ev("content_block_delta", {"type": "content_block_delta", "index": text_idx,
                         "delta": {"type": "text_delta", "text": d["content"]}})
            for tc in d.get("tool_calls") or []:
                for e in _close_thinking():
                    yield e
                i = tc.get("index", 0)
                fn = tc.get("function") or {}
                if i not in tool_state:
                    if text_open:
                        yield ev("content_block_stop", {"type": "content_block_stop", "index": text_idx})
                        text_open = False
                    tool_state[i] = blocks
                    yield ev("content_block_start", {"type": "content_block_start", "index": blocks,
                             "content_block": {"type": "tool_use", "id": tc.get("id") or f"toolu_{i}",
                                               "name": fn.get("name") or "", "input": {}}})
                    blocks += 1
                if fn.get("arguments"):
                    yield ev("content_block_delta", {"type": "content_block_delta",
                             "index": tool_state[i],
                             "delta": {"type": "input_json_delta", "partial_json": fn["arguments"]}})

    for e in _close_thinking():
        yield e
    if text_open:
        yield ev("content_block_stop", {"type": "content_block_stop", "index": text_idx})
    for idx in tool_state.values():
        yield ev("content_block_stop", {"type": "content_block_stop", "index": idx})

    yield ev("message_delta", {"type": "message_delta",
             "delta": {"stop_reason": _map_stop(finish), "stop_sequence": None},
             "usage": {"output_tokens": (usage or {}).get("completion_tokens", 0)}})
    yield ev("message_stop", {"type": "message_stop"})
