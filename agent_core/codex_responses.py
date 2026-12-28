#!/usr/bin/env python3
"""
OpenAI Responses API <-> OpenAI chat.completions 协议转换。
==========================================================
给 workbuddy_gateway.py 用：Codex CLI 只发 Responses 协议（POST /v1/responses，
SSE 事件是 response.created / response.output_item.* / response.completed），
而本 shim 的上游（WorkBuddy 网关 / 各直连 provider）是 chat.completions 协议。
与 anthropic_compat.py 同定位：只做协议翻译，不做业务逻辑；标准库拼装。

覆盖 Codex CLI 实际会发的形状（0.180 实测，tests/check_codex_responses.py 有样例）：
  - input: [{type:message, role:user|developer|assistant, content:[{type:input_text|output_text|input_image}]}]
           [{type:function_call, name, arguments, call_id}]
           [{type:function_call_output, call_id, output(str|list)}]
           [{type:reasoning, ...}] → 上游不认，丢弃
  - tools: [{type:function, name, description, parameters, strict}]
           + [{type:namespace, name, tools:[{type:function, name, ...}]}]（codex 0.180 的
             MCP/内置命名空间工具，展开为顶层 function，扁平名 `{namespace}__{name}`）→
             ChatToResponsesStream 回程按映射还原成带 namespace 的 function_call
           + web_search 等非 function 工具 → 丢弃（上游无服务端检索，与 anthropic_compat 处理一致）
  - reasoning: {summary: ...} → 丢弃；store/include 等上游不认的字段 → 丢弃
流式方向：chat SSE chunk → Responses SSE 事件（逐行边转边吐，不缓冲）。
  文本 delta → response.output_text.delta；reasoning_content → response.reasoning_summary_text.delta；
  tool_calls → response.function_call_arguments.delta；结尾补 output_item.done + response.completed。
"""
import json
import uuid

from anthropic_compat import _merge_adjacent_assistants


def _items_text(content):
    """Responses message content（str | block 数组）压平成纯文本。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            b.get("text", "") for b in content
            if isinstance(b, dict) and b.get("type") in ("input_text", "output_text", "text"))
    return ""


def _image_data_url(block):
    """input_image → OpenAI image_url part。"""
    url = block.get("image_url") or block.get("url") or ""
    if not url:
        return None
    return {"type": "image_url", "image_url": {"url": url}}


def _normalize_tool_history(msgs):
    """合并相邻 assistant（并行 tool_calls），并修复 tool_call ↔ tool 配对。

    上游 chat.completions 校验「assistant(tool_calls) 后紧跟每个 tool_call_id 的
    tool 消息」。Codex 的 Responses history 把并行工具调用拆成多条相邻的
    function_call item，不合并就会变成 assistant(tool_calls) → assistant(tool_calls)
    → tool，上游直接 400 insufficient tool messages（2026-12-26 DeepSeek 实测）。
    取消/截断留下的缺结果 tool_call、孤儿 tool 消息也在这里丢弃。
    """
    merged = _merge_adjacent_assistants(msgs)
    out = []
    i = 0
    while i < len(merged):
        m = merged[i]
        if m.get("role") != "assistant" or not m.get("tool_calls"):
            if m.get("role") != "tool":  # 孤儿 tool（前面没有待配对的 tool_call）丢弃
                out.append(m)
            i += 1
            continue
        calls = m["tool_calls"]
        pending = {}
        for idx, c in enumerate(calls):
            pending.setdefault(c.get("id"), []).append(idx)
        results, j = {}, i + 1
        while j < len(merged) and merged[j].get("role") == "tool":
            q = pending.get(merged[j].get("tool_call_id"))
            if q:
                results[q.pop(0)] = merged[j]
            j += 1
        if results:
            # 残缺块只保留有结果的 tool_call，结果按 call 顺序紧跟 assistant
            m = dict(m)
            m["tool_calls"] = [c for k, c in enumerate(calls) if k in results]
            out.append(m)
            out.extend(results[k] for k in sorted(results))
        elif m.get("content"):
            out.append({"role": "assistant", "content": m["content"]})
        i = j
    return out


def tool_alias_map(body):
    """命名空间工具展开映射：扁平名 -> (namespace, 原名)。

    codex 0.180 把 MCP 工具以 {"type":"namespace","name":"mcp__web_fetch",
    "tools":[{"type":"function","name":"web_fetch",...}]} 发送（不再是顶层
    type:function）。chat.completions 没有 namespace 概念，统一展开成顶层
    function 并拼扁名 `{namespace}__{name}`；回程流式转换据此还原 namespace。
    """
    aliases = {}
    for t in (body.get("tools") or []):
        if not isinstance(t, dict) or t.get("type") != "namespace":
            continue
        ns = t.get("name") or ""
        for inner in (t.get("tools") or []):
            if isinstance(inner, dict) and inner.get("type") == "function" and inner.get("name"):
                aliases[f"{ns}__{inner['name']}"] = (ns, inner["name"])
    return aliases


def iter_response_tools(body):
    """展开 Responses 顶层 function 与 namespace 内的 function 工具。"""
    for t in (body.get("tools") or []):
        if not isinstance(t, dict):
            continue
        if t.get("type") == "function":
            yield t.get("name"), t.get("description", ""), t.get("parameters")
        elif t.get("type") == "namespace":
            ns = t.get("name") or ""
            for inner in (t.get("tools") or []):
                if isinstance(inner, dict) and inner.get("type") == "function" and inner.get("name"):
                    yield (f"{ns}__{inner['name']}", inner.get("description", ""),
                           inner.get("parameters"))


def to_chat(body):
    """Responses 请求体 -> chat.completions 请求体。"""
    out = {"model": body.get("model"), "stream": True}
    for k in ("temperature", "top_p"):
        if body.get(k) is not None:
            out[k] = body[k]
    # Responses 的 max_output_tokens 对齐 chat 的 max_tokens
    if body.get("max_output_tokens") is not None:
        out["max_tokens"] = body["max_output_tokens"]

    msgs = []
    # developer/system 消息归并为首条 system；Responses 的 instructions 字段也是 system 语义
    sys_parts = [_items_text(body.get("instructions"))]
    raw_input = body.get("input") or []
    if isinstance(raw_input, str):  # Responses API 也允许 input 为纯字符串
        raw_input = [{"type": "message", "role": "user", "content": raw_input}]
    for item in raw_input:
        itype = item.get("type")
        if itype == "message":
            role = item.get("role") or "user"
            content = item.get("content")
            if role == "developer":
                sys_parts.append(_items_text(content))
                continue
            if role == "system":
                sys_parts.append(_items_text(content))
                continue
            if isinstance(content, str):
                msgs.append({"role": role, "content": content})
                continue
            parts, texts = [], []
            for b in content or []:
                if not isinstance(b, dict):
                    continue
                bt = b.get("type")
                if bt in ("input_text", "output_text", "text"):
                    parts.append({"type": "text", "text": b.get("text", "")})
                    texts.append(b.get("text", ""))
                elif bt == "input_image":
                    p = _image_data_url(b)
                    if p:
                        parts.append(p)
            if parts and all(p["type"] == "text" for p in parts):
                msgs.append({"role": role, "content": "".join(texts)})
            else:
                msgs.append({"role": role, "content": parts or ""})
        elif itype == "function_call":
            name = item.get("name") or ""
            if item.get("namespace"):
                name = f"{item['namespace']}__{name}"
            msgs.append({
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": item.get("call_id") or item.get("id") or f"call_{len(msgs)}",
                    "type": "function",
                    "function": {"name": name,
                                 "arguments": item.get("arguments") or "{}"},
                }],
            })
        elif itype == "function_call_output":
            oc = item.get("output")
            if isinstance(oc, list):
                oc = "".join(
                    b.get("text", "") or json.dumps(b.get("output") or "", ensure_ascii=False)
                    for b in oc if isinstance(b, dict))
            elif not isinstance(oc, str):
                oc = json.dumps(oc or "", ensure_ascii=False)
            msgs.append({"role": "tool",
                         "tool_call_id": item.get("call_id") or item.get("id") or "",
                         "content": oc or "(empty)"})
        # reasoning / web_search_call / local_shell_call 等上游不认的 item：丢弃

    sys_text = "\n\n".join(p for p in sys_parts if p)
    if sys_text:
        msgs.insert(0, {"role": "system", "content": sys_text})
    out["messages"] = _normalize_tool_history(msgs)

    tools = [{"type": "function",
              "function": {"name": name, "description": desc or "",
                           "parameters": params or {"type": "object", "properties": {}}}}
             for name, desc, params in iter_response_tools(body) if name]
    if tools:
        out["tools"] = tools
    if body.get("tool_choice"):
        out["tool_choice"] = "auto"
    out["parallel_tool_calls"] = True
    return out


def _ev(t, d):
    return f"event: {t}\ndata: {json.dumps(d, ensure_ascii=False)}\n\n"


class ChatToResponsesStream:
    """chat.completions SSE 增量 → Responses SSE 事件的有状态转换器。

    Codex 依赖事件序：response.created → (每个 item: output_item.added → deltas →
    output_item.done) → response.completed。文本/思考/工具调用交错时按块顺序开合。
    feed(chunk_dict) 逐 chunk 喂入，finish() 收尾；返回值都是事件字符串列表。
    """

    def __init__(self, model, resp_id=None, alias_map=None):
        self.model = model
        self.resp_id = resp_id or ("resp_" + uuid.uuid4().hex[:24])
        self.alias_map = alias_map or {}   # 扁平工具名 -> (namespace, 原名)
        self.started = False
        self.item_index = -1          # 当前 output_index
        self.item_type = None         # message | reasoning | function_call
        self.item_id = None
        self.call_id = None
        self.call_name = None
        self.finish_reason = None
        self.acc_text = ""    # 当前 message item 已累积文本（done 事件回填）
        self.acc_args = ""    # 当前 function_call item 已累积参数
        self.tool_items = {}  # chat tool_calls index -> {call_id,name,args,out}
        self.usage = {}

    def _start(self):
        if not self.started:
            self.started = True
            return [_ev("response.created", {"type": "response.created", "response": {
                "id": self.resp_id, "model": self.model}})]
        return []

    def _open_item(self, itype, item_id):
        self.item_index += 1
        self.item_type = itype
        self.item_id = item_id
        return [_ev("response.output_item.added", {
            "type": "response.output_item.added", "output_index": self.item_index,
            "item": {"id": item_id, "type": itype}})]

    def _close_item(self):
        if self.item_type is None:
            return []
        item = {"id": self.item_id, "type": self.item_type}
        if self.item_type == "message":
            item.update({"role": "assistant", "content": [
                {"type": "output_text", "text": self.acc_text}], "status": "completed"})
        elif self.item_type == "function_call":
            item.update({"call_id": self.call_id, "name": self.call_name,
                         "arguments": self.acc_args, "status": "completed"})
            self._apply_namespace(item)
        elif self.item_type == "reasoning":
            item.update({"summary": [{"type": "summary_text", "text": self.acc_text}]})
        evs = [_ev("response.output_item.done", {
            "type": "response.output_item.done", "output_index": self.item_index,
            "item": item})]
        self.item_type = None
        self.item_id = None
        self.tc_index = None
        self.acc_text = ""
        self.acc_args = ""
        return evs

    def _apply_namespace(self, item):
        """扁平工具名命中 namespace 映射时还原 (namespace, 原名) 供 codex 路由。"""
        hit = self.alias_map.get(item.get("name"))
        if hit:
            item["namespace"] = hit[0]
            item["name"] = hit[1]
        return item

    def feed(self, chunk):
        """喂一个 chat.completion.chunk dict，返回 Responses 事件字符串列表。"""
        if chunk.get("usage"):
            self.usage = chunk["usage"]
        evs = self._start()
        for ch in chunk.get("choices") or []:
            d = ch.get("delta") or {}
            fr = ch.get("finish_reason")
            if fr:
                self.finish_reason = fr
            # 1) tool_calls：chat 的并行 index 流 → 各自独立的 Responses item。
            # ponytail: 每个 index 开一个 item，delta 按 index 路由，done 在 finish()
            # 按 index 顺序统一补发（OpenAI Responses 语义里 done 才是权威，codex 逐
            # item 执行；done 顺序化不损失信息，只失去并行度——上游本就按 index 并行）。
            for tc in d.get("tool_calls") or []:
                fn = tc.get("function") or {}
                idx = tc.get("index", 0)
                st = self.tool_items.get(idx)
                if st is None:
                    for e in self._close_item():
                        evs.append(e)
                    self.item_index += 1
                    call_id = tc.get("id") or f"call_{self.item_index + 1}"
                    st = {"call_id": call_id, "name": fn.get("name") or "",
                          "args": "", "out": self.item_index}
                    self.tool_items[idx] = st
                    evs.append(_ev("response.output_item.added", {
                        "type": "response.output_item.added",
                        "output_index": self.item_index,
                        "item": self._apply_namespace(
                            {"id": call_id, "type": "function_call",
                             "call_id": call_id, "name": st["name"],
                             "arguments": ""})}))
                if fn.get("name"):
                    st["name"] = fn["name"]
                if fn.get("arguments"):
                    st["args"] += fn["arguments"]
                    evs.append(_ev("response.function_call_arguments.delta", {
                        "type": "response.function_call_arguments.delta",
                        "item_id": st["call_id"], "output_index": st["out"],
                        "delta": fn["arguments"]}))
            # 2) reasoning_content：thinking 块（上游返回深度思考内容时）
            if d.get("reasoning_content"):
                if self.item_type != "reasoning":
                    for e in self._close_item():
                        evs.append(e)
                    evs.extend(self._open_item("reasoning", f"rs_{self.item_index + 1}"))
                evs.append(_ev("response.reasoning_summary_text.delta", {
                    "type": "response.reasoning_summary_text.delta",
                    "item_id": self.item_id, "output_index": self.item_index,
                    "summary_index": 0, "delta": d["reasoning_content"]}))
                self.acc_text += d["reasoning_content"]
            # 3) 文本
            if d.get("content"):
                if self.item_type != "message":
                    for e in self._close_item():
                        evs.append(e)
                    evs.extend(self._open_item("message", f"msg_{self.item_index + 1}"))
                evs.append(_ev("response.output_text.delta", {
                    "type": "response.output_text.delta",
                    "item_id": self.item_id, "output_index": self.item_index,
                    "content_index": 0, "delta": d["content"]}))
                self.acc_text += d["content"]
        return evs

    def finish(self):
        """收尾：闭合最后一个 item + 按序补发工具 item.done + response.completed。"""
        evs = []
        evs.extend(self._close_item())
        for idx in sorted(self.tool_items):
            st = self.tool_items[idx]
            evs.append(_ev("response.output_item.done", {
                "type": "response.output_item.done", "output_index": st["out"],
                "item": self._apply_namespace(
                    {"id": st["call_id"], "type": "function_call",
                     "call_id": st["call_id"], "name": st["name"],
                     "arguments": st["args"], "status": "completed"})}))
        evs.append(_ev("response.completed", {
            "type": "response.completed", "response": {
                "id": self.resp_id, "model": self.model,
                "usage": {
                    "input_tokens": (self.usage or {}).get("prompt_tokens", 0),
                    "output_tokens": (self.usage or {}).get("completion_tokens", 0),
                    "total_tokens": (self.usage or {}).get("total_tokens", 0),
                }}}))
        return evs
