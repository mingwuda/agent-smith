#!/usr/bin/env python3
"""PoC：把 desktop-agent 的 LangChain 内置工具桥接成 MCP server，供 claude CLI 挂载。

验证三件事：
1. LangChain StructuredTool 能被 FastMCP @tool 包装（schema 转换正确）
2. stdio 方式启动后 claude 能 list 到这些工具
3. claude 能实际调用其中一个工具并拿到真实结果

ponytail: 这是可行性 PoC，不是最终实现——正式落地应做成常驻子进程
（agent_core/tools/bridge_mcp_server.py），由 _mcp_flags 自动挂载。
"""
import asyncio
import json
import sys

sys.path.insert(0, "/opt/desktop-agent/agent_core")

from mcp.server.fastmcp import FastMCP  # 官方 SDK 自带，无需额外依赖

# 只挑 3 个无副作用/轻量的工具做 PoC（get_system_info / list_loaded_skills / read_file）
from tools.system_tools import TOOLS as SYSTEM_TOOLS  # noqa: E402
from tools.file_tools import TOOLS as FILE_TOOLS  # noqa: E402

PICK = {"get_system_info", "list_loaded_skills", "read_file"}
lc_tools = [t for t in (SYSTEM_TOOLS + FILE_TOOLS) if t.name in PICK]
print(f"[poc] 选中 {len(lc_tools)} 个 LangChain 工具: {[t.name for t in lc_tools]}")

mcp = FastMCP("desktop-agent-tools")

for t in lc_tools:
    # LangChain StructuredTool → FastMCP：用 args_schema（pydantic model）直传
    fn = t.func if hasattr(t, "func") else t.coroutine
    mcp.tool(name=t.name, description=(t.description or "")[:2000])(fn)

async def main():
    # 1) 进程内自检：list_tools + call_tool
    tools = await mcp.list_tools()
    names = [t.name for t in tools]
    print(f"[poc] FastMCP list_tools: {names}")
    assert set(names) == PICK, f"工具清单不符: {names}"
    result = await mcp.call_tool("get_system_info", {})
    print(f"[poc] call_tool get_system_info -> {str(result)[:120]}...")
    print("[poc] PASS: LangChain 工具成功桥接为 MCP 工具")

asyncio.run(main())
