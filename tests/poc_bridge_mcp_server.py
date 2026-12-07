#!/usr/bin/env python3
"""PoC 第 2 步：stdio MCP server（供 claude --mcp-config 挂载）。

把 desktop-agent 的 3 个轻量内置工具暴露为 MCP 工具，验证 claude 能否
list + call。正式落地时扩展为全量工具 + 常驻服务。
"""
import sys

sys.path.insert(0, "/opt/desktop-agent/agent_core")

from mcp.server.fastmcp import FastMCP

from tools.system_tools import TOOLS as _SYS
from tools.file_tools import TOOLS as _FILE

# @tool 装饰后导入名是 StructuredTool 对象（非裸函数），FastMCP 需要原始 .func
_lc = {t.name: t for t in (_SYS + _FILE)}

mcp = FastMCP("desktop-agent-tools")
for _name, _desc in [
    ("get_system_info", "获取当前系统的基本信息（操作系统、Python 版本、CPU、内存等）"),
    ("list_loaded_skills", "列出当前已加载的 Skills 名称与描述"),
    ("read_file", "读取 desktop-agent 工作区文件内容（支持按行区段）"),
]:
    _t = _lc[_name]
    mcp.tool(name=_name if _name != "read_file" else "da_read_file",
             description=_desc)(_t.func)

if __name__ == "__main__":
    mcp.run()
