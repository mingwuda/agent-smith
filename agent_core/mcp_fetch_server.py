#!/usr/bin/env python3
"""Codex MCP stdio server：把本仓库 web_tools.web_fetch 暴露为 MCP 工具。

ponytail: 纯标准库 newline-delimited JSON-RPC + 复用现有 web_fetch，无新依赖；
只实现 initialize / tools/list / tools/call，覆盖 Codex 0.180 本地 stdio MCP。
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

TOOL = {
    "name": "web_fetch",
    "description": "获取指定网页的正文内容（纯文本，自动去除脚本/样式并截断）。适合查看文章、文档、API 文档。",
    "inputSchema": {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "网页链接（http/https）"},
            "max_chars": {"type": "integer", "description": "最大返回字符数，默认 5000", "default": 5000},
        },
        "required": ["url"],
    },
}


def handle(req):
    rid = req.get("id")
    if rid is None:  # notifications/initialized 等无需回应
        return None
    method = req.get("method")
    params = req.get("params") or {}
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": params.get("protocolVersion", "2024-11-05"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "desktop-agent-web-fetch", "version": "1.0"},
        }}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": [TOOL]}}
    if method == "tools/call":
        args = params.get("arguments") or {}
        try:
            from tools.web_tools import web_fetch
            text = web_fetch.func(url=str(args.get("url") or ""),
                                  max_chars=int(args.get("max_chars") or 5000))
            is_error = text.startswith("❌")
        except Exception as e:
            text, is_error = f"web_fetch error: {e}", True
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "content": [{"type": "text", "text": text}],
            "isError": is_error,
        }}
    return {"jsonrpc": "2.0", "id": rid,
            "error": {"code": -32601, "message": f"method not found: {method}"}}


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = handle(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
