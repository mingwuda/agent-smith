"""DesktopAgent 的模块级辅助函数与类（从 agent.py 抽出，便于维护与单测）。"""
import asyncio
import contextvars
import hashlib
import json
import os
import re
import socket
import time
from datetime import datetime
from pathlib import Path
from typing import Any, AsyncGenerator, Callable, Optional
from urllib.parse import urlparse

from langchain_anthropic import ChatAnthropic
from langchain_openai import ChatOpenAI
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import Runnable
from langgraph.prebuilt import create_react_agent
from langgraph.types import Command
from langgraph.checkpoint.memory import MemorySaver

from config import AgentConfig
from context_manager import (
    HARD_MESSAGE_LIMIT,
    checkpoint_replacement,
    compact_messages,
    compaction_threshold_tokens,
    estimate_message_tokens,
    estimate_messages_tokens,
    should_compact,
)
from logger import get_logger
from memory.local_memory import set_current_user
from monitoring.usage_tracker import get_tracker, UsageTracker
from network_resolver import configure_host_resolution
from skills.registry import get_registry, SkillRegistry
from sse_schema import sse as _sse
__all__ = ['logger', '_extract_tool_name', '_extract_tool_args', '_truncate', '_sse', '_tool_signature', '_tool_call_label', '_loop_guard_message', '_SCENE_PROMPTS', '_detect_scene', '_get_nested', '_extract_usage_tokens', '_message_text', '_normalize_messages', '_dump_context_profile', '_is_recursion_limit_error', '_recursion_limit_message', '_synthesize_guard_summary', '_connection_diagnostic', '_human_content', '_synthetic_ocr_sse_steps', '_SCREENSHOT_URL_RE', '_strip_screenshot_urls_from_text', '_strip_image_content_from_message', '_strip_image_content_from_messages', '_tool_call_ids', '_tool_message_id', '_drop_dangling_tool_call_messages', '_split_inflight_tail', '_recent_round_user_indexes', 'session_messages_to_langchain', 'compact_history_messages', '_extract_steps_from_messages', '_truncate_args', '_on_llm_idle_retry', '_astream_with_idle_timeout', 'RetryableLLM', 'is_rate_limit_error', 'llm_waiting', '_mark_llm_wait', '_llm_wait_ctx', 'op_busy', 'OpBusy', '_op_busy_ctx', 'resolve_outer_idle_timeout', '_memory_recall_block']


"""桌面 AI 智能体核心"""


logger = get_logger(__name__)


def _extract_tool_name(msg) -> str:
    """从消息中提取工具名"""
    if hasattr(msg, "tool_calls") and msg.tool_calls:
        return msg.tool_calls[0].get("name", "") if isinstance(msg.tool_calls[0], dict) else msg.tool_calls[0].name
    return ""


def _extract_tool_args(msg) -> dict:
    """从消息中提取工具参数"""
    if hasattr(msg, "tool_calls") and msg.tool_calls:
        tc = msg.tool_calls[0]
        if isinstance(tc, dict):
            return tc.get("args", {}) or tc.get("parameters", {})
        return getattr(tc, "args", {})
    return {}


def _truncate(text: str, max_len: int = 300) -> str:
    if len(text) <= max_len:
        return text
    return text[:max_len] + "..."


def _tool_signature(tool_name: str, args: object) -> str:
    if isinstance(args, dict):
        normalized = {}
        for k, v in sorted(args.items()):
            if k.startswith("_"):
                continue
            raw = str(v)
            # 值超过 300 字符时用 md5 代替截断，避免不同内容因截断而碰撞
            normalized[k] = hashlib.md5(raw.encode()).hexdigest() if len(raw) > 300 else raw
    else:
        normalized = hashlib.md5(str(args).encode()).hexdigest() if len(str(args)) > 300 else str(args)[:300]
    return f"{tool_name}:{json.dumps(normalized, ensure_ascii=False, sort_keys=True)}"


def _tool_call_label(item: dict) -> str:
    tool = item.get("tool", "") or "unknown"
    args = item.get("args")
    if isinstance(args, dict):
        if tool == "web_search" and args.get("query"):
            return f"{tool}({str(args.get('query'))[:48]})"
        if tool == "web_fetch" and args.get("url"):
            return f"{tool}({str(args.get('url'))[:48]})"
        if args.get("path"):
            return f"{tool}({str(args.get('path'))[:48]})"
    return tool


def _loop_guard_message(reason: str, calls: list[dict], recursion_limit: int) -> str:
    recent = " -> ".join(_tool_call_label(item) for item in calls[-8:] if item.get("tool"))
    return (
        "检测到工具调用可能陷入重复循环，已提前停止本轮任务，避免继续消耗步骤和上下文。\n\n"
        f"- 判断原因：{reason}\n"
        f"- 最近工具链路：{recent or '无'}\n"
        f"- 当前最大推理步数：{recursion_limit}\n\n"
        "建议把任务拆得更具体一些，或直接指定要检查的文件/关键词后重试。"
    )


_SCENE_PROMPTS = {
    "coding": (
        "## 编程场景\n"
        "- 优先使用项目已有依赖和工具，不要引入新依赖。\n"
        "- 代码改动后先做语法检查再重启服务。\n"
        "- 遵循项目现有风格和架构，不做过度设计。"
    ),
    "browser": (
        "## 浏览器自动化场景\n"
        "- 优先使用 browser_ 系列工具操作页面。\n"
        "- 遇到验证码先识别再处理，不要盲目重试。\n"
        "- 操作前先确认页面状态和元素可见性。"
    ),
    "ppt": (
        "## PPT 制作场景\n"
        "- 使用 Node.js + PptxGenJS 生成 .pptx 文件。\n"
        "- 先确认主题和幻灯片内容，再调用脚本。\n"
        "- 输出文件保存在 reports/ 目录。"
    ),
    "article": (
        "## 文章写作场景\n"
        "- 先明确文章类型、受众和字数要求。\n"
        "- 结构化输出：标题 -> 大纲 -> 正文 -> 总结。\n"
        "- 避免空洞套话，给出具体可执行的内容。"
    ),
    "image": (
        "## 图片生成场景\n"
        "- 使用英文编写详细 prompt（主体+场景+风格+光照+构图+质量）。\n"
        "- 默认尺寸 1024x768，竖屏用 1024x1536。\n"
        "- 图片以 URL 形式返回，直接展示给用户。"
    ),
    "analysis": (
        "## 分析验证场景\n"
        "- 先看数据/日志/代码，不要凭印象下结论。\n"
        "- 区分事实、推测、待验证项，结论必须附带证据来源。\n"
        "- 涉及统计/趋势/对比时，先确认口径和样本范围。\n"
        "- 定位到问题根因后可直接用 edit_file 修复，不要只报告不动手。"
    ),
}


# ── 查询时记忆自动召回（query-time recall）────────────────────────────────
# 此前记忆只有两条通路：system prompt 静态注入 top-5（与当轮 query 无关）+
# recall_memory 被动工具（模型想起来才调）。本函数补第三条：每轮入口用当前
# user message 做相关性检索，把命中的长期记忆注入当轮上下文，让「该想起来的
# 经验」无需模型主动查询也能到场。检索失败/无命中一律返回 None，绝不阻断主流程。
_MEMORY_RECALL_MAX_CHARS = 600
_MEMORY_RECALL_MIN_SCORE = 30  # 过滤仅因子串偶然重合命中的弱相关项


def _memory_recall_block(message: str, user_id: str = "") -> Optional[str]:
    """按当轮用户消息自动召回相关长期记忆，返回可注入的文本块或 None。

    - 只召回经验/踩坑/Case 等真实记忆（exclude_archive=True 排除压缩归档暂存）；
    - 当前请求带项目上下文时走 search_scoped（项目内 + 全局记忆优先，见 search_scoped）；
    - min_score=30 过滤弱相关（key 前缀命中 40+、value 包含 30+ 才能通过）；
    - 总长截断，避免长记忆刷爆当轮上下文；
    - 任何异常静默返回 None（记忆是增强，不是依赖）。
    """
    text = (message or "").strip()
    if len(text) < 4:
        return None  # 过短消息（寒暄/单字指令）没有可检索的语义
    try:
        from memory.local_memory import get_current_project, get_memory
        mem = get_memory(user_id) if user_id else get_memory()
        project = get_current_project()
        if project:
            result = mem.search_scoped(
                text, project=project, min_score=_MEMORY_RECALL_MIN_SCORE,
                exclude_archive=True)
        else:
            result = mem.search(text, min_score=_MEMORY_RECALL_MIN_SCORE, exclude_archive=True)
        if not result or result.startswith(("未找到包含", "该维度下")):
            return None
        block = result[:_MEMORY_RECALL_MAX_CHARS]
        return (
            "## 相关长期记忆（按本轮消息自动召回，可能与当前任务相关）\n"
            + block
        )
    except Exception:
        return None


# ── 场景化工具过滤（借鉴 Claude Code「最小可行工具集」原则）────────────────
# 命中场景时只把白名单工具暴露给 LLM，减少无关工具定义对选择的干扰与 token 开销。
# 设计原则：
#   1. 每个场景白名单 = 该场景核心工具 + 通用基础工具（文件/shell/todo/记忆等），
#      宁可多给基础工具也不让 agent 在场景中"失能"。
#   2. 未列出的工具（如 browser_* 在 coding 场景）不暴露——若模型确实需要，
#      用户消息里会带浏览器关键词，下一轮自然命中 browser 场景拿到全量。
#   3. ponytail: 白名单按"模块前缀 + 显式清单"维护，新增工具默认不进任何场景
#      （只进全量图），避免新工具静默改变场景行为；要进场景需显式加到这里。
_SCENE_TOOL_WHITELIST: dict[str, set[str]] = {
    "coding": {
        # 文件读写（编程核心）
        "read_file", "read_bytes", "write_file", "edit_file", "edit_ipynb",
        "delete_file", "list_files", "search_files", "get_workspace_path",
        # shell 与代码执行
        "run_shell", "run_python",
        # 异步任务跟进（run_shell 长任务配套）
        "get_async_task", "wait_async_task", "list_async_tasks", "cancel_async_task",
        # git
        "git_status", "git_diff", "git_log", "git_show", "git_add", "git_commit",
        "git_commit_all", "git_push", "git_revert", "git_command",
        # 任务与上下文管理
        "manage_todo", "compress_context", "session_history_search",
        # 记忆
        "remember", "recall_memory", "list_memories", "forget_memory",
        # 系统信息与技能
        "get_system_info", "list_loaded_skills",
        # 联网查资料（编程常需查文档）
        "web_search", "web_fetch",
        # 用户征询（需求确认）
        "ask_user",
        # 子代理（并行开发/审查/排障）
        "delegate_task", "delegate_tasks_parallel",
        # OCR（截图看 UI/报错）
        "ocr_image",
    },
    "browser": {
        # 浏览器全家桶（22 个全保留——场景核心）
        "browser_navigate", "browser_click", "browser_fill", "browser_select",
        "browser_get_text", "browser_get_dom", "browser_screenshot", "browser_evaluate",
        "browser_wait", "browser_wait_for_element", "browser_wait_for_dom_stable",
        "browser_scroll_to", "browser_drag", "browser_slide", "browser_takeover",
        "browser_captcha_recognize", "browser_captcha_click_sequence",
        "browser_click_captcha", "browser_captcha_scan_grid", "browser_captcha_refresh",
        "browser_form_inspect", "browser_form_fill",
        # 文件（保存截图/导出数据）
        "read_file", "write_file", "list_files", "search_files", "get_workspace_path",
        # shell（跑脚本处理抓取结果）
        "run_shell", "run_python",
        "get_async_task", "wait_async_task", "list_async_tasks", "cancel_async_task",
        # 联网（查资料辅助）
        "web_search", "web_fetch",
        # 任务与记忆
        "manage_todo", "compress_context", "session_history_search",
        "remember", "recall_memory", "list_memories", "forget_memory",
        "get_system_info", "list_loaded_skills",
        "ask_user", "delegate_task", "delegate_tasks_parallel", "ocr_image",
    },
    "ppt": {
        # PPT 生成走 Node.js 脚本 → shell + 文件为主
        "run_shell", "run_python",
        "get_async_task", "wait_async_task", "list_async_tasks", "cancel_async_task",
        "read_file", "read_bytes", "write_file", "edit_file", "edit_ipynb", "list_files",
        "search_files", "get_workspace_path",
        "web_search", "web_fetch",
        "run_shell", "run_python",
        "get_async_task", "wait_async_task", "list_async_tasks", "cancel_async_task",
        "manage_todo", "compress_context", "session_history_search",
        "remember", "recall_memory", "list_memories", "forget_memory",
        "get_system_info", "list_loaded_skills",
        "ask_user", "delegate_task", "delegate_tasks_parallel", "ocr_image",
    },
    "article": {
        # 写作：文件 + 联网 + 记忆为主
        "read_file", "read_bytes", "write_file", "edit_file", "edit_ipynb", "list_files",
        "web_search", "web_fetch",
        "run_shell", "run_python",
        "get_async_task", "wait_async_task", "list_async_tasks", "cancel_async_task",
        "manage_todo", "compress_context", "session_history_search",
        "remember", "recall_memory", "list_memories", "forget_memory",
        "get_system_info", "list_loaded_skills",
        "ask_user", "delegate_task", "delegate_tasks_parallel", "ocr_image",
    },
    "image": {
        # 图片生成：shell 跑脚本 + 文件 + OCR 看结果
        "run_shell", "run_python",
        "get_async_task", "wait_async_task", "list_async_tasks", "cancel_async_task",
        "read_file", "write_file", "list_files", "search_files", "get_workspace_path",
        "web_search", "web_fetch",
        "manage_todo", "compress_context", "session_history_search",
        "remember", "recall_memory", "list_memories", "forget_memory",
        "get_system_info", "list_loaded_skills",
        "ask_user", "delegate_task", "delegate_tasks_parallel", "ocr_image",
    },
    "analysis": {
        # 分析 = coding 工具集 + 数据库取证。分析与编程常常同一条消息（"分析这段
        # 代码为什么崩"），场景差异只体现在 _SCENE_PROMPTS 提示文案上，工具集共用，
        # 避免「分析」关键词误判后拿不到 edit_file。
        "read_file", "read_bytes", "write_file", "edit_file", "edit_ipynb",
        "delete_file", "list_files", "search_files", "get_workspace_path",
        "run_shell", "run_python",
        "get_async_task", "wait_async_task", "list_async_tasks", "cancel_async_task",
        "db_connections", "db_query", "db_schema",
        "git_status", "git_diff", "git_log", "git_show", "git_add", "git_commit",
        "git_commit_all", "git_push", "git_revert", "git_command",
        "web_search", "web_fetch",
        "manage_todo", "compress_context", "session_history_search",
        "remember", "recall_memory", "list_memories", "forget_memory",
        "get_system_info", "list_loaded_skills",
        "ask_user", "delegate_task", "delegate_tasks_parallel", "ocr_image",
    },
}


def filter_tools_for_scene(tools: list, scene: str) -> list:
    """按场景白名单过滤工具列表。

    - scene 为空或不在白名单 → 原样返回（全量，行为与旧版一致）
    - 白名单中的工具按 tools 原有顺序保留；tools 里不存在白名单工具时静默跳过
      （如 MCP 动态工具、未来新增工具），保证函数对任意工具集安全。
    """
    if not scene:
        return tools
    whitelist = _SCENE_TOOL_WHITELIST.get(scene)
    if not whitelist:
        return tools
    return [t for t in tools if getattr(t, "name", "") in whitelist]


def _detect_scene(message: str, history: Optional[list[dict]] = None) -> str:
    """根据「最新一条用户消息」推断场景，返回命中的场景 key（空串表示未命中）。

    ponytail: 关键词启发式，已知天花板——「分析一下代码」这类跨场景请求会按
    优先级命中靠前的场景；工具集过滤是「最小可行工具集」而非硬限制（隐藏工具
    被调用时 ToolNode 返回可纠正的错误提示），误判不会造成不可逆后果。
    升级路径：换成 LLM 意图分类（首 token 前小请求）。
    """
    text = message or ""
    # 当前消息为空时（如纯追问/继续），回退到历史里最后一条用户消息
    if not text and history:
        for m in reversed(history):
            if m.get("role") == "user":
                text = m.get("content") or ""
                if text:
                    break
    if not text:
        return ""
    msg = text.lower()
    # —— image / ppt 优先（避免被 coding 的关键词抢先命中）——
    if any(k in msg for k in ["图片", "画图", "image", "生成图片", "插画"]) or re.search(r'画.*图', msg) or re.search(r'生成.*图', msg):
        return "image"
    if any(k in msg for k in ["ppt", "演示文稿", "powerpoint", "pptx", "幻灯片"]):
        return "ppt"
    if any(k in msg for k in ["浏览器", "网页", "browser", "打开网站", "截图"]):
        return "browser"
    if any(k in msg for k in ["文章", "写作", "blog", "写一篇", "文案"]):
        return "article"
    # 分析/编程都是代码场景：改代码、查问题常常同一条消息里出现，命中 analysis
    # 或 coding 任一都应给「编程全量工具集」——只按关键词二选一会把
    # 「分析一下这段代码为什么崩」判进 analysis 而拿不到 edit_file。
    # ponytail: analysis 与 coding 共用工具集（analysis 白名单 = coding 白名单
    # + db 工具），差异只体现在 _SCENE_PROMPTS 的场景提示文案上。
    if any(k in msg for k in ["分析", "验证", "检查", "审查", "review", "debug", "测试", "调研", "数据", "统计", "为什么", "原因", "排查"]):
        return "analysis"
    if any(k in msg for k in ["代码", "编程", "coding", "实现", "开发", "修复bug", "重构", "python", "javascript"]):
        return "coding"
    return ""


def _get_nested(mapping: dict, *keys: str):
    value = mapping
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def _extract_usage_tokens(payload) -> tuple[int, int, int]:
    """从 LangChain/OpenAI 响应对象中提取 input/output/cached token。"""
    if payload is None:
        return 0, 0, 0

    usage = getattr(payload, "usage_metadata", None)
    if not usage:
        usage = getattr(payload, "response_metadata", None)
        if isinstance(usage, dict):
            usage = usage.get("token_usage") or usage.get("usage") or usage

    if isinstance(usage, dict):
        input_tokens = (
            usage.get("input_tokens")
            or usage.get("prompt_tokens")
            or _get_nested(usage, "token_usage", "prompt_tokens")
            or 0
        )
        output_tokens = (
            usage.get("output_tokens")
            or usage.get("completion_tokens")
            or _get_nested(usage, "token_usage", "completion_tokens")
            or 0
        )
        cached_tokens = (
            usage.get("cached_input_tokens")
            or _get_nested(usage, "input_token_details", "cache_read")
            or _get_nested(usage, "prompt_tokens_details", "cached_tokens")
            or 0
        )
        return int(input_tokens or 0), int(output_tokens or 0), int(cached_tokens or 0)

    input_tokens = getattr(usage, "input_tokens", 0) or getattr(usage, "prompt_tokens", 0) or 0
    output_tokens = getattr(usage, "output_tokens", 0) or getattr(usage, "completion_tokens", 0) or 0
    cached_tokens = getattr(usage, "cached_input_tokens", 0) or 0
    return int(input_tokens or 0), int(output_tokens or 0), int(cached_tokens or 0)


def _message_text(content) -> str:
    """把 LangChain 消息 content（str 或多模态 list）拼成纯文本，用于日志预览。"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict):
                parts.append(str(part.get("text", "")))
            else:
                parts.append(str(part))
        return "\n".join(parts)
    return str(content)


def _extract_reasoning(chunk) -> str:
    """从流式 chunk 中抽取推理/思考 token（推理模型专属）。

    不同厂商字段不同，这里做多源兼容：
      - DeepSeek / 兼容端点（agnes、qwen 推理版等）：chunk.reasoning_content
        或 chunk.additional_kwargs["reasoning_content"]
      - Claude extended thinking：chunk.additional_kwargs["thinking"]
      - 部分封装会把推理放在 additional_kwargs["reasoning"]

    非推理模型这些字段为空，返回 "" 不影响既有逻辑。
    """
    if chunk is None:
        return ""
    # 1) 直接属性（ChatOpenAI + DeepSeek 网关常直接暴露 reasoning_content）
    r = getattr(chunk, "reasoning_content", "")
    if isinstance(r, str) and r:
        return r
    # 2) additional_kwargs 兜底（langchain 把非标准字段放这里）
    ak = getattr(chunk, "additional_kwargs", None) or {}
    for key in ("reasoning_content", "reasoning", "thinking"):
        v = ak.get(key)
        if isinstance(v, str) and v:
            return v
    return ""


# 匹配内联在正文里的思考块：<think>...</think> / <thinking>...</thinking>
# 部分网关（DeepSeek-R1 系、某些兼容代理）不把推理放进 reasoning_content 字段，
# 而是直接混进 chunk.content 里用 think 标签包裹。若不剥离，思考过程会漏进最终答案。
_THINK_BLOCK_RE = re.compile(r"<think(?:ing)?\b[^>]*>.*?</think(?:ing)?>", re.IGNORECASE | re.DOTALL)
# 只有起始标签、缺闭合标签的残缺情况（流被截断/网关只发了一半）：从 <think> 一直吃到文本结尾。
_THINK_OPEN_ONLY_RE = re.compile(r"<think(?:ing)?\b[^>]*>.*\Z", re.IGNORECASE | re.DOTALL)


def _strip_think_tags(text: str) -> str:
    """从最终答案文本里剥离内联的 <think>...</think> / <thinking>...</thinking> 思考块。

    设计目标：只清理明确的 think 标签包裹内容，绝不误伤正常正文。
    - 成对标签整块删除；
    - 仅剩起始标签（无闭合）时，删除从起始标签到结尾的残余推理；
    - 无 think 标签时原样返回（对绝大多数模型零影响）。
    """
    if not text or "<think" not in text.lower():
        return text
    cleaned = _THINK_BLOCK_RE.sub("", text)
    cleaned = _THINK_OPEN_ONLY_RE.sub("", cleaned)
    # 剥离后可能留下多余的首尾空白/连续空行
    return cleaned.strip()


def _looks_truncated(text: str) -> bool:
    """判断一段最终回答是否疑似被上游中途截断（finish_reason 却报 stop）。

    背景（2026-11-23 agnes-3.0-flash）：网关偶发在句中停流——如
    "shim 代码本身已经通了（签"——但 finish_reason=stop，现有只查
    finish_reason=length 的逻辑识别不了，半截回复被当成最终答案落盘。
    上游行为我们控制不了，只能兜底提示用户说「继续」。

    ponytail: 只认「成对标点未闭合」这类铁证，宁可漏报也不误报——
    正常回答不会以悬空的（/「//code fence 结尾。不做语义或长度启发式。
    """
    if not text:
        return False
    # ponytail: 只查中文成对标点——ASCII () 和 ``` 在代码片段里太常见，误报率高。
    for left, right in (("（", "）"), ("「", "」"), ("【", "】")):
        if text.count(left) > text.count(right):
            return True
    return False


# ── 开场白式早停守卫（agnes-3.0-flash，2026-12-15）────────────────
# 症状：finish=stop、无 tool_calls、正文是一句完整但只讲「我要去做」的行动预告，
# 例如「我先查一下日志，确认根因。」——图因此正常收尾，任务实际没做。
# prompt 软约束无效，只能在图层面把它拉回来再走一轮。
_EARLY_STOP_MARK = "【防早停自动续跑】"
_EARLY_STOP_MAX_NUDGES = 3
_PREVIEW_RE = re.compile(
    r"我需要先|我先|让我|我来|我继续|接下来我|下面我|我现在|我将|我打算|我按之前|"
    r"我查一下|我直接|先做|先查|先看|先确认|先核对|先测|先找|先直接|先去|先试|"
    r"准备先|开始查|开始做"
)
_CONCLUSION_RE = re.compile(
    r"结论|总结|已修好|已解决|已完成|完成|实锤|结果如下|根因是|原因是|建议"
)


def _looks_like_action_preview(text: str) -> bool:
    """判断最终回复是否只是「我接下来要做…」的行动预告（不是真正的答案）。

    ponytail: 只认「短 + 行动预告措辞 + 完整句 + 无结论措辞」这四重铁证，
    不做语义判断——宁可漏掉个别变体，也不能把正常回答（尤其是用户问
    「你接下来打算怎么做」时的正当回答）误判成早停而白白续跑三轮。
    """
    if not text:
        return False
    s = str(text).strip()
    if not s or len(s) > 200:
        return False
    if "```" in s or "\n## " in s or s.startswith("#"):
        return False
    if not _PREVIEW_RE.search(s[:80]):
        return False
    if _CONCLUSION_RE.search(s):
        return False
    return s.endswith(("。", "！", "？", "…", "!", "?", ".", "..."))


def _normalize_messages(inp):
    """把 LangChain on_chat_model_start 回调的 input 归一化为扁平的消息列表。

    LangChain 实际传入的结构可能是多层的，例如：
      - list[BaseMessage]
      - list[list[BaseMessage]]            (外层包了一层)
      - dict{'messages': list[BaseMessage]}
      - dict{'messages': list[list[BaseMessage]]}
    递归解开 list 包裹，直到首元素不再是 list，返回真正的消息对象列表。
    """
    if isinstance(inp, dict):
        inp = inp.get("messages", inp)
    while isinstance(inp, list) and len(inp) == 1 and isinstance(inp[0], list):
        inp = inp[0]
    return inp if isinstance(inp, list) else []


def _dump_context_profile(_input, run_id: str) -> int:
    """打印本次 LLM 调用的上下文画像，返回真实上下文 token 估算（用项目自带估算器）。

    真实 token 规模**总是计算并返回**（供 LLM_END 的 real= 字段直接对比网关虚高）；
    但详细的 [CTX] 画像日志与 [CTX_FULL] 全文 dump 仅由环境变量 AGENT_LOG_CONTEXT 开启：
      "1" -> INFO 级画像：消息数、真实 token、各消息类型/大小、Top8 大消息预览
      "2"/"full" -> 额外 DEBUG 级逐条 dump 每条消息全文（截断 4000 字防刷屏）
    """
    flag = os.getenv("AGENT_LOG_CONTEXT", "0").strip().lower()
    verbose = flag not in ("", "0", "false", "no", "off")
    full = flag in ("2", "full")
    _input = _normalize_messages(_input)
    if not isinstance(_input, list) or not _input:
        return 0
    try:
        from context_manager import estimate_messages_tokens, estimate_message_tokens

        rows = []
        for idx, m in enumerate(_input):
            mtype = getattr(m, "type", type(m).__name__)
            text = _message_text(getattr(m, "content", ""))
            tok = estimate_message_tokens(m) if hasattr(m, "type") else 0
            rows.append((idx, mtype, len(text), tok, text))
        total_tokens = estimate_messages_tokens([m for m in _input if hasattr(m, "type")])

        if not verbose:
            return total_tokens

        rows_sorted = sorted(rows, key=lambda r: r[3], reverse=True)
        type_counts: dict = {}
        for _, mtype, _, _, _ in rows:
            type_counts[mtype] = type_counts.get(mtype, 0) + 1

        logger.info(
            "[CTX] run_id=%s msgs=%d real_tokens≈%d "
            "(网关上报的 input_tokens 多为 session 累计虚高，真实规模以此为准)",
            run_id, len(_input), total_tokens,
        )
        logger.info("[CTX]   类型分布: %s", " ".join(f"{k}={v}" for k, v in sorted(type_counts.items())))
        for idx, mtype, clen, tok, text in rows_sorted[:8]:
            preview = text[:300].replace("\n", " ").replace("\r", " ")
            logger.info("[CTX]   #%-3d %-10s chars=%-7d tok=%-7d | %s", idx, mtype, clen, tok, preview)
        if full:
            for idx, mtype, clen, tok, text in rows:
                logger.debug("[CTX_FULL] #%d %s chars=%d tok=%d\n%s", idx, mtype, clen, tok, text[:4000])
        return total_tokens
    except Exception as e:
        logger.warning("[CTX] 上下文画像生成失败: %s", e)
        return 0


def _is_recursion_limit_error(exc: Exception) -> bool:
    return type(exc).__name__ == "GraphRecursionError"


def _recursion_limit_message(limit: int) -> str:
    return (
        f"执行步骤达到上限（recursion_limit={limit}），Agent 可能在反复调用工具或没有生成最终回答。"
        "可以在设置里调大“最大推理步数”，或把任务拆小后重试。"
    )


async def _synthesize_guard_summary(
    agent: "DesktopAgent",
    run_config: dict,
    subagent_results: list[dict],
    prior_final_buffer: str,
) -> str:
    """防循环触发后，基于已收集的工具/子代理结果生成真实汇总，而不是发送空壳占位。

    返回可直接作为最终回复的文本。任何异常都回退到已有的 final_buffer。
    """
    # 1) 优先使用子代理返回的真实结果
    context_parts: list[str] = []
    for r in subagent_results or []:
        task = r.get("task") or r.get("agent_type") or "子任务"
        result = (r.get("result") or "").strip()
        if result:
            context_parts.append(f"### 子任务：{task}\n{result}")

    # 2) 没有子代理结果时，尝试从图状态里取出工具返回内容
    if not context_parts:
        try:
            snapshot = await agent._get_graph().aget_state(run_config)
            msgs = list(getattr(snapshot, "values", {}).get("messages") or [])
            for m in msgs:
                if getattr(m, "type", "") == "tool" and getattr(m, "content", ""):
                    content = str(m.content).strip()
                    if len(content) > 20:
                        context_parts.append(content[:3000])
        except Exception:
            pass

    # 3) 没有可复用结果，但模型已流式输出过内容 → 直接保留
    if not context_parts:
        if prior_final_buffer.strip():
            return prior_final_buffer.strip()
        return "⚠️ 任务已被防循环机制提前结束，但没有可汇总的工具结果。"

    joined = "\n\n".join(context_parts)
    system_msg = SystemMessage(content=(
        "你是桌面 AI 智能体的汇总模块。下面是与用户任务相关的工具/子代理返回结果。"
        "请直接基于这些内容生成面向用户的最终回答，不要调用任何工具，"
        "也不要使用‘我将…’‘下面为你…’这类开场白，直接进入结论。"
    ))
    human_msg = HumanMessage(content=(
        f"以下是本轮已收集的结果：\n\n{joined}\n\n请直接给出最终回答（汇总结论）。"
    ))
    try:
        resp = await agent.llm.ainvoke([system_msg, human_msg])
        text = str(getattr(resp, "content", "")).strip()
        if text:
            return text
    except Exception as exc:  # noqa: BLE001
        logger.warning("[防循环] 生成汇总失败，回退到已有内容: %s", exc)
    return prior_final_buffer.strip() or context_parts[0][:2000]


def _connection_diagnostic(exc: Exception, config: AgentConfig) -> str:
    message = f"{type(exc).__name__}: {exc}"
    exc_name = type(exc).__name__
    if "support image input" in message or "image input" in message:
        return "\n".join([
            message,
            (
                f"当前模型端点不支持图片输入：provider={config.active_provider}，"
                f"model={config.model}，base_url={config.base_url or '默认 OpenAI'}。"
            ),
            "图片粘贴和前端传输已生效，但需要切换到支持 vision/image input 的模型或网关后才能分析图片。",
        ])
    if exc_name == "ReadTimeout" or "ReadTimeout" in message:
        return "\n".join([
            message or "ReadTimeout: 模型响应读超时",
            (
                f"模型响应读超时：当前 provider={config.active_provider}，model={config.model}，"
                f"timeout={config.api_timeout_seconds}s，base_url={config.base_url or '默认 OpenAI'}。"
            ),
            "这通常表示模型网关已连接，但在超时时间内没有返回下一段响应；长上下文、工具结果较多或模型端排队都会触发。",
            "可以新开会话减少上下文，或在设置里把 AGENT_API_TIMEOUT_SECONDS 临时调大到 180 再重试。",
        ])
    if exc_name != "APIConnectionError" and "Connection error" not in str(exc):
        return message

    details = [
        message,
        (
            f"模型连接失败，已重试 {config.api_max_retries} 次仍未成功。"
            f"当前 provider={config.active_provider}，model={config.model}，base_url={config.base_url or '默认 OpenAI'}。"
        ),
    ]
    if config.base_url:
        host = urlparse(config.base_url).hostname
        if host:
            try:
                ip = socket.gethostbyname(host)
                details.append(f"Python DNS 检查：{host} -> {ip}。请检查模型服务是否可访问、API Key 是否有效，或稍后重试。")
            except OSError as dns_exc:
                details.append(
                    f"Python DNS 检查失败：无法解析 {host}（{dns_exc}）。"
                    "这通常是运行服务的 Python 进程 DNS/网络环境问题，不是任务工具执行失败。"
                )
    return "\n".join(details)


def _human_content(message: str, attachments: Optional[list[dict]] = None, ocr_fallback: bool = False, ocr_sink: Optional[list] = None):
    attachments = attachments or []
    valid_images = [
        item for item in attachments
        if isinstance(item, dict)
        and str(item.get("mime_type") or "").startswith("image/")
        and str(item.get("data_url") or "").startswith("data:image/")
    ]
    if not valid_images:
        return message

    # 图片路由（ponytail：用户要求"非视觉模型不要直接失败，先给视觉模型描述再发文本"）：
    #   当前模型不支持视觉时，把图片交给视觉模型生成中文描述，再把文本喂给当前模型。
    #   视觉模型调用失败 / 未配置时，保留一条友好降级文本（不再依赖 tesseract OCR）。
    # ocr_sink 非 None 时，把每次降级动作记录进列表，供上层注入 synthetic 工具卡片
    # （纯文本模型收图时模型不会真的调用 ocr_image 工具，历史里就看不到
    # "识别图片"这个步骤；把降级动作补成工具卡片后，实时流与历史回放都能显示）。
    if ocr_fallback:
        from tools.vision_router import image_to_text
        parts = [message] if message else []
        for idx, item in enumerate(valid_images, 1):
            desc = image_to_text(item["data_url"])
            parts.append(f"[图片 {idx} 描述]\n{desc}")
            if ocr_sink is not None:
                ocr_sink.append({
                    "tool": "ocr_image",
                    "args": {
                        "index": idx,
                        "mime": str(item.get("mime_type") or ""),
                        "reason": "当前模型不支持视觉，已自动路由至视觉模型描述",
                        "via": "vision",
                    },
                    "result": desc,
                })
        return "\n\n".join(parts)

    # 主模型本身支持视觉（ocr_fallback=False）：图片直接以 image_url 给模型，
    # 但仍先压缩（降分辨率/转 JPEG），减小 payload 与超时概率。
    from tools.vision_router import _compress_image_data_url
    content = []
    for item in valid_images:
        content.append({"type": "image_url", "image_url": {"url": _compress_image_data_url(item["data_url"])}})
    content.append({"type": "text", "text": message or "请分析这些图片。"})
    return content


def _synthetic_ocr_sse_steps(ocr_sink: list) -> list:
    """把 OCR 降级记录转成 synthetic SSE 事件对（tool_start / tool_result）。

    字段与真实工具事件保持一致（step/ts/duration_ms/result/error），前端
    handleStreamEvent 与历史回放（collected_steps）无需改动即可渲染
    「调用工具: ocr_image」卡片。
    """
    steps = []
    for i, item in enumerate(ocr_sink, 1):
        steps.append({
            "type": "tool_start",
            "tool": "ocr_image",
            "args": item.get("args") or {},
            "step": i,
            "ts": int(time.time() * 1000),
        })
        steps.append({
            "type": "tool_result",
            "tool": "ocr_image",
            "step": i,
            "result": _truncate(str(item.get("result") or ""), 400),
            "error": False,
            "duration_ms": 0,
        })
    return steps


# ── 模型视觉能力判断（用于图片 → 视觉模型描述降级）──
# 显式已知支持/不支持图片输入的模型关键词。
# 未知模型默认按「不支持视觉」处理（走视觉模型描述降级）：宁可多调一次视觉模型，
# 也绝不让纯文本模型收到 image_url 导致 400 中断回复。
# 需要保留图片输入的模型请加入 _VISION_MODEL_KEYWORDS，
# 或用 AGENT_OCR_FALLBACK=0 环境变量强制关闭降级。
_NON_VISION_MODEL_KEYWORDS = [
    "deepseek",                               # DeepSeek 官方全系文本模型（chat/reasoner/v4-flash 等变体）
    "qwen-turbo", "qwen-long", "qwen-plus",   # 通义千问部分文本模型
    "llama3", "llama2", "mistral", "phi3",    # 本地 Ollama 常见文本模型
    "agnes-2.0-flash",                         # 当前默认模型（文本）
]
# 显式支持视觉的模型（命中则绝不降级，即使环境变量强制开启也尊重）
_VISION_MODEL_KEYWORDS = [
    "gpt-4o", "gpt-4.1", "gpt-4-vision", "gpt-4v",
    "claude-3", "claude-4", "claude-sonnet-4", "claude-opus-4", "claude-haiku-4",
    "gemini", "qwen-vl", "qwen-vl-max", "glm-4v", "internvl", "minicpm-v",
]


def _model_supports_vision(config: AgentConfig, provider_id: str = "", model: str = "") -> bool:
    """判断（本次请求实际使用的）模型是否支持图片输入。

    provider_id / model 可选：传入时基于"本次解析出的 provider/model"判断，而非全局
    config.model。修复：发送区切换厂商后，实际模型是该厂商自己的 model（如 step-router-v1），
    但旧逻辑读全局 config.model（可能是另一个被标视觉的模型如 agnes-2.5-flash），导致误判为
    支持视觉、图片原样直发非视觉模型 → 400 image input not supported。

    判断顺序（优先级从高到低）：
      0. 自适应缓存：若 provider/model 在 _model_image_unsupported 缓存里（说明该模型
         曾因"doesn't support image input"报错），直接返回 False，走视觉路由。
         优先级最高，避免用户错标后反复失败。
      1. 环境变量 AGENT_OCR_FALLBACK=1/0 强制开关（覆盖关键词判断）
      2. 用户在设置页显式标记的支持视觉的模型（provider.vision_models）——只要该厂商
         有显式标记，就完全采信用户的勾选（勾了=视觉，没勾=非视觉），不再回退关键词；
         这样用户能精确控制，例如把 step/video 等网关实际支持的视觉模型标记为视觉。
      3. 命中视觉模型关键词 → 支持
      4. 命中非视觉模型关键词 → 不支持
      5. 未知模型 → 默认不支持（走 OCR 降级），绝不让纯文本模型收到 image_url
    """
    env_flag = os.getenv("AGENT_OCR_FALLBACK", "").strip().lower()
    if env_flag in ("1", "true", "on", "force"):
        return False  # 强制视觉模型描述降级
    if env_flag in ("0", "false", "off", "no"):
        return True   # 强制关闭降级

    pid = (provider_id or config.active_provider or "").strip()
    mdl = (model or config.model or "").strip()
    # 优先级 0：自适应缓存（provider/model 维度）
    if f"{pid}/{mdl}" in _model_image_unsupported:
        return False

    model_lower = mdl.lower()
    provider_lower = pid.lower()

    # 优先采信用户在设置页显式标记的视觉模型（vision_models）。
    # 仅当该厂商被用户配置过视觉列表时才采信——否则回退关键词启发式。
    prov = (config.providers or {}).get(pid, {})
    vision_models = [str(m).lower() for m in (prov.get("vision_models") or [])]
    if vision_models:
        return model_lower in vision_models

    combined = f"{provider_lower}/{model_lower}"
    if any(k in model_lower for k in _VISION_MODEL_KEYWORDS):
        return True
    if any(k in combined for k in _NON_VISION_MODEL_KEYWORDS):
        return False
    return False  # 未知模型默认不支持视觉（走视觉模型描述降级），绝不让纯文本模型收到 image_url


# ── 自适应缓存：API 拒绝图片后把 provider/model 标为"实际不支持视觉"，让下次自动走路由 ──
_model_image_unsupported: set[str] = set()


def record_model_image_unsupported(provider_id: str, model: str) -> None:
    """把"API 已拒绝过该模型收图"的事实记入内存缓存。

    调用时机：agent_run.py 捕获到 400 + "doesn't support image input" / "model_incompatible"
    类错误时。后续 _model_supports_vision() 会优先检查这个缓存，避免重蹈覆辙。

    ponytail: 仅 in-memory，进程重启后清空（用户也可能改了供应商配置）。这是好事——
    重启后第一次会再试一次图片直传，如果厂商更新了服务或换了模型，又能恢复视觉能力。
    """
    if not provider_id or not model:
        return
    key = f"{provider_id}/{model}"
    if key in _model_image_unsupported:
        return
    _model_image_unsupported.add(key)
    logger.warning(
        "[视觉自适应] 模型 %s 已被 API 拒绝图片输入，自动加入不支持视觉缓存（用户可取消 vision_models 标记或重启后端清除）",
        key,
    )


def is_image_input_error(exc: BaseException) -> bool:
    """判断异常是否为"模型不支持图片输入"类型。

    ponytail: 匹配用「归一化 + 宽松子串」而非精确短语——真实错误消息里厂商可能写
    `doesn't` / `doesnt` / `does not` 三种变体。归一化后只要命中 `does not support image`
    即可覆盖全部写法；再用 `model_incompatible`（OpenAI 兼容网关 type 字段）和中文
    变体兜底，避免厂商微调措辞就漏判。
    """
    msg = (str(exc) or "").lower()
    if not msg:
        return False
    # 归一化：把缩写/无撇号变体统一成 "does not" 等完整写法
    normalized = (
        msg.replace("doesn't", "does not")
           .replace("doesnt", "does not")
           .replace("don't", "do not")
           .replace("dont", "do not")
           .replace("can't", "cannot")
           .replace("cant", "cannot")
           .replace("isn't", "is not")
           .replace("isnt", "is not")
    )
    needles = (
        "does not support image",        # 覆盖 doesn't / doesnt / does not 三种写法
        "does not support the image",
        "do not support image",
        "cannot support image",
        "not support image input",
        "image input is not supported",
        "image input not supported",
        "image_url is not supported",
        "image_url not supported",
        "does not support vision",
        "does not support multimodal",
        "model_incompatible",            # OpenAI 兼容网关的 type 字段
        "only support text",             # stepfun 等网关：Model only support text input
        "support text input",            # 同上变体（model only supports text input）
        "不支持图片",                      # 中文：不支持图片输入/识别
        "不支持图像",                      # 中文：图像
        "不支持视觉",
    )
    return any(n.lower() in normalized for n in needles)


def is_rate_limit_error(exc) -> bool:
    """判断异常/错误消息是否为「限流」类（HTTP 429 / rate limit）。

    兼容两种输入：异常对象，或已经是字符串的错误消息（流式错误常被转成文本再判断，
    与 is_image_input_error 的调用约定一致）。
    多源匹配，避免厂商/网关措辞差异导致漏判：
      - 类型名 RateLimitError（openai SDK 对 429 的映射）
      - 状态码属性 429（含 exc.response.status_code）
      - 常见文案：rate limit / rate_limited / too many requests / 频率限制 / 限流
    """
    if exc is None:
        return False
    if type(exc).__name__ == "RateLimitError":
        return True
    code = getattr(exc, "status_code", None)
    if code is None:
        code = getattr(getattr(exc, "response", None), "status_code", None)
    if code == 429:
        return True
    msg = (str(exc) or "").lower()
    if not msg:
        return False
    return any(
        n in msg
        for n in (
            "rate limit", "rate_limit", "rate_limited", "ratelimit",
            "too many requests", "429",
            "频率限制", "限流", "请求过于频繁", "请求太频繁",
        )
    )


def is_context_overflow(exc) -> bool:
    """判断异常/错误消息是否为「上下文超长」(context window exceeded)。

    兼容异常对象或字符串错误消息。多源匹配通用措辞：
      - 类型名（openai/其它 SDK 对 context length 的映射）
      - 常见文案：context length / context window / maximum context /
        input too long / token limit / 上下文超长 / 超过上下文
    """
    if exc is None:
        return False
    msg = (str(exc) or "").lower()
    if not msg:
        return False
    return any(
        n in msg
        for n in (
            "context length", "context window", "context_length",
            "maximum context", "max context", "context is too long",
            "input is too long", "input too long", "too many tokens",
            "token limit", "maximum token", "this model's maximum",
            "请减少输入", "上下文过长", "上下文超长", "上下文长度",
            "超过模型的上下文", "超出上下文长度", "输入内容过长",
        )
    )


# 上下文溢出时的「压缩 handler」注入：per-request 由运行层（run/stream_run）设置一个
# async 回调，RetryableLLM 在捕获到 context-overflow 时调用它压缩 checkpoint。
# ContextVar 保证并发请求隔离。handler 返回 True 表示已压缩、可安全重试本次 LLM 调用。
_overflow_compact_ctx: contextvars.ContextVar[Optional[Callable[..., Any]]] = (
    contextvars.ContextVar("overflow_compact_handler", default=None)
)


def set_overflow_compact_handler(handler) -> None:
    """为当前请求绑定「上下文超长时压缩 checkpoint」的回调。"""
    _overflow_compact_ctx.set(handler)


def get_overflow_compact_handler():
    return _overflow_compact_ctx.get()


def get_unsupported_image_models() -> set[str]:
    """返回当前自适应的"不支持视觉"模型集合（仅供调试/前端展示）。"""
    return set(_model_image_unsupported)


def clear_unsupported_image_model(provider_id: str, model: str) -> bool:
    """手动清除某模型的"不支持视觉"标记（用户可前端触发重试视觉能力）。

    返回 True 表示清除了一个条目，False 表示该条目不存在。
    """
    if not provider_id or not model:
        return False
    key = f"{provider_id}/{model}"
    if key in _model_image_unsupported:
        _model_image_unsupported.discard(key)
        return True
    return False


_SCREENSHOT_URL_RE = re.compile(r"!\[([^\]]*)\]\(/api/screenshot\?token=[^)]+\)")


def _strip_screenshot_urls_from_text(text: str) -> tuple[str, bool]:
    """从文本中移除浏览器截图的 markdown 图片引用，避免旧截图 URL 泄漏到新回复。"""
    if not text or "/api/screenshot" not in text:
        return text, False
    new_text, count = _SCREENSHOT_URL_RE.subn("", text)
    # 清理可能留下的空行
    new_text = re.sub(r"\n{3,}", "\n\n", new_text).strip()
    return new_text, count > 0


def _strip_image_content_from_message(message):
    content = getattr(message, "content", None)

    # 处理纯文本内容中的浏览器截图 URL（如 "![截图](/api/screenshot?token=xxx)"）
    if isinstance(content, str):
        stripped, changed = _strip_screenshot_urls_from_text(content)
        if not changed:
            return message, False
        note = "\n\n[已移除历史浏览器截图引用，避免跨请求串扰]"
        stripped += note
        if hasattr(message, "model_copy"):
            return message.model_copy(update={"content": stripped}), True
        return message.copy(update={"content": stripped}), True

    if not isinstance(content, list):
        return message, False

    text_parts = []
    removed_images = 0
    for item in content:
        if not isinstance(item, dict):
            continue
        item_type = item.get("type")
        if item_type == "text":
            # 同时清理文本部分中的截图 URL
            text = str(item.get("text") or "")
            text, _ = _strip_screenshot_urls_from_text(text)
            text_parts.append(text)
        elif item_type in {"image_url", "input_image", "image"}:
            removed_images += 1

    if removed_images == 0:
        return message, False

    text = "\n".join(part for part in text_parts if part).strip() or "请分析这些图片。"
    text += f"\n\n[本轮曾包含 {removed_images} 张图片；图片内容已从会话内存中移除，避免后续纯文本请求重复携带图片。]"
    if hasattr(message, "model_copy"):
        return message.model_copy(update={"content": text}), True
    return message.copy(update={"content": text}), True


def _strip_image_content_from_messages(messages: list) -> tuple[list, bool]:
    changed = False
    stripped = []
    for message in messages:
        new_message, message_changed = _strip_image_content_from_message(message)
        stripped.append(new_message)
        changed = changed or message_changed
    return stripped, changed


def _tool_call_ids(message) -> set[str]:
    ids: set[str] = set()
    for tool_call in getattr(message, "tool_calls", None) or []:
        if isinstance(tool_call, dict):
            call_id = tool_call.get("id")
        else:
            call_id = getattr(tool_call, "id", "")
        if call_id:
            ids.add(str(call_id))
    return ids


def _tool_message_id(message) -> str:
    return str(getattr(message, "tool_call_id", "") or "")


def _drop_dangling_tool_call_messages(messages: list) -> tuple[list, bool]:
    """清理会破坏 LLM 校验（INVALID_CHAT_HISTORY）的两类残缺 tool 消息：

    1) 悬空 AIMessage：带 tool_calls 但后随的 ToolMessage 不齐（取消/超时/截断留下）；
    2) 孤儿 ToolMessage：前面没有匹配 tool_call 的 tool 消息（多由上下文压缩切片
       把 AIMessage 切进 older 摘要、只留下 tool 结果导致）。

    按「AI(tool_calls)+其 tool 结果」为一个块整体处理：块完整则整体保留，
    块残缺则整体丢弃；不属于任何有效块的 tool 消息按孤儿丢弃。

    ponytail: 校验必须按「数量」而非 set 去重——LLM 网关可能返回 tool_calls
    id 重复/为空的畸形块（实测 deepseek 流式偶发），此时 1 条 ToolMessage 在
    set 视角"已覆盖"，但 API 按 tool_calls 数量校验仍报 insufficient tool
    messages。用 Counter 对 id 计数，数量不足即判残缺、整块丢弃。

    ponytail: 带 invalid_tool_calls 的 AIMessage 也要整块丢弃。网关偶发返回
    arguments 非法的 tool_call（实测 agnes-3.0-flash 流式偶发），langchain 解析
    失败后不放进 tool_calls 而是存进 invalid_tool_calls；回灌时
    _convert_message_to_dict 会把原始非法字符串塞进 function.arguments →
    API 400 "arguments must be valid JSON"。若此处按 tool_calls 为空当普通 AI
    消息保留，脏块会一直在 checkpoint 里、每次「继续」都必现 400。
    """
    from collections import Counter

    result = []
    changed = False
    idx = 0
    while idx < len(messages):
        message = messages[idx]
        mtype = getattr(message, "type", "")
        if mtype == "ai":
            # 非法 tool_call（arguments 非 JSON）：langchain 把它存进 invalid_tool_calls，
            # tool_calls 为空。回灌时原始非法字符串会被塞进 function.arguments → API 400。
            # 连同其后随的 tool 结果整块丢弃，避免脏块残留 checkpoint 反复触发 400。
            has_invalid = bool(getattr(message, "invalid_tool_calls", None))
            if has_invalid:
                changed = True
                next_idx = idx + 1
                while next_idx < len(messages) and getattr(messages[next_idx], "type", "") == "tool":
                    next_idx += 1
                idx = next_idx
                continue
            if not _tool_call_ids(message):
                result.append(message)
                idx += 1
                continue
            expected: Counter = Counter()
            for call in getattr(message, "tool_calls", None) or []:
                cid = call.get("id") if isinstance(call, dict) else getattr(call, "id", "")
                if cid:
                    expected[str(cid)] += 1
            next_idx = idx + 1
            seen: Counter = Counter()
            while next_idx < len(messages) and getattr(messages[next_idx], "type", "") == "tool":
                tool_call_id = _tool_message_id(messages[next_idx])
                if tool_call_id:
                    seen[tool_call_id] += 1
                next_idx += 1
            # 块完整 ⇔ 每个 tool_call_id 都有足够数量的 ToolMessage 响应
            if expected and all(seen.get(cid, 0) >= cnt for cid, cnt in expected.items()):
                # 块完整：AIMessage 及其全部 tool 结果整体保留
                result.extend(messages[idx:next_idx])
            else:
                # 块残缺：整块丢弃（含已到的部分 tool 结果）
                changed = True
            idx = next_idx
            continue
        if mtype == "tool":
            # 孤儿 tool 消息：不在任何有效 AI(tool_calls) 块内，丢弃
            changed = True
            idx += 1
            continue
        result.append(message)
        idx += 1
    return result, changed


def _sanitize_llm_input(inp):
    """发包前剔除非法 tool_call 块（invalid_tool_calls），保持 input 结构不变。

    只处理带 type 属性的 BaseMessage 列表；其它结构（字符串、提示词模板等）原样返回。
    inp 可能是 list[BaseMessage] 或 dict{"messages": [...]}，按原结构回传。
    """
    if isinstance(inp, dict) and isinstance(inp.get("messages"), list):
        cleaned, changed = _drop_dangling_tool_call_messages(inp["messages"])
        if changed:
            out = dict(inp)
            out["messages"] = cleaned
            return out
        return inp
    if isinstance(inp, list) and inp and hasattr(inp[0], "type"):
        cleaned, changed = _drop_dangling_tool_call_messages(inp)
        return cleaned if changed else inp
    return inp


def _split_inflight_tail(messages: list) -> tuple[list, list]:
    """把消息切成 [可压缩历史 head, 在飞工具尾块 tail]。

    在飞工具尾块 = 从**最后一条**「带 tool_calls 的 AIMessage」起（含）到末尾。
    工具刚启动时，该 AI(tool_calls) 对应的 ToolMessage 尚未写入 checkpoint；若把
    它连同前面历史一起压缩，会被 `_drop_dangling_tool_call_messages` 判定为残缺
    整块丢弃，导致**当前正在执行的工具调用凭空消失**。工具前的按需压缩必须
    跳过这个尾块——压缩只作用于 head。

    保守语义：即使最后一条 AI(tool_calls) 已完整配对（后随 ToolMessage），也整块
    归入 tail 不压缩（最近的完整工具块保留，与「最近轮 verbatim」策略一致，换取
    安全）；无任何 tool_calls 时 tail 为空、head 为全部。
    """
    for i in range(len(messages) - 1, -1, -1):
        if getattr(messages[i], "type", "") == "ai" and _tool_call_ids(messages[i]):
            return messages[:i], messages[i:]
    return messages, []


def _recent_round_user_indexes(messages: list[dict], round_count: int = 5) -> set[int]:
    """计算最近 N 轮对话对应的 user 消息索引集合。

    一轮对话从一条 user 消息开始，到下一个 user 消息之前结束。
    只保留最近 `round_count` 条 user 消息的索引，用于决定是否保留历史图片。
    """
    if round_count <= 0:
        return set()

    user_indexes = [idx for idx, msg in enumerate(messages) if msg.get("role") == "user"]
    if len(user_indexes) <= round_count:
        return set(user_indexes)

    return set(user_indexes[-round_count:])


def session_messages_to_langchain(messages: list[dict], ocr_fallback: bool = False) -> list:
    """Convert persisted chat messages into LangChain messages.
    保留用户消息中的图片，让 LLM 能在后续轮次中看到历史图片。

    ocr_fallback=True（当前模型不支持图片输入）时，历史图片不注入 image_url，
    而是交给视觉模型生成描述文本随消息一起发送——否则纯文本模型会收到 image_url 并报
    400（unknown variant `image_url`, expected `text`）。此时所有带图历史轮
    统一走视觉模型描述（不再区分最近 N 轮，因为对不支持视觉的模型保留 image_url 无意义）。
    """
    converted = []
    keep_image_user_indexes = _recent_round_user_indexes(messages, round_count=5)
    for idx, msg in enumerate(messages):
        role = msg.get("role")
        content = msg.get("content") or ""
        images = msg.get("images") or []
        if role == "user":
            valid_data_urls = [
                url for url in images
                if isinstance(url, str) and url.startswith("data:image/")
            ]
            if valid_data_urls and (ocr_fallback or idx in keep_image_user_indexes):
                if ocr_fallback:
                    # 视觉模型描述：图片转纯文本
                    from tools.vision_router import image_to_text
                    parts = [content] if content else []
                    for url in valid_data_urls:
                        parts.append(f"[图片描述]\n{image_to_text(url)}")
                    converted.append(HumanMessage(content="\n\n".join(parts)))
                    continue
                # 多模态：图片 + 文本（仅最近 N 轮保留图片）
                multimodal = [{"type": "image_url", "image_url": {"url": url}} for url in valid_data_urls]
                if content:
                    multimodal.append({"type": "text", "text": content})
                converted.append(HumanMessage(content=multimodal))
                continue
            # 无图或图片格式无效：回退到纯文本
            if content:
                converted.append(HumanMessage(content=content))
        elif role == "assistant" and content:
            # 只取 text 字段，丢弃 steps/steps_full 等前端展示用字段，避免 LLM 看到工具过程记录
            try:
                parsed = json.loads(content)
                if isinstance(parsed, dict) and parsed.get("text"):
                    content = parsed["text"]
            except (json.JSONDecodeError, TypeError):
                pass
            # 剥离历史截图引用，避免 LLM 在后续回复中重复输出
            content = _strip_screenshot_urls_from_text(content)[0]
            # ── 读边界兜底：跳过失败请求遗留的脏 assistant 消息 ───────────
            # 历史事故（2026-10-02）：agent.py 失败路径曾把 "❌ " + error 当
            # assistant 落盘，回灌 LLM 后触发 OpenAI 400（tool call 非合法 JSON）。
            # P1 写边界已杜绝新增脏数据，这里只清理存量：content 为纯错误文本
            # （❌ 前缀、非 JSON 结构）时不生成 AIMessage。正常正文不以 ❌ 开头。
            if content and not (
                content.startswith("❌") and not content.lstrip().startswith("{")
            ):
                converted.append(AIMessage(content=content))
    return converted


def _ensure_no_image_for_non_vision(messages: list, config: AgentConfig, provider_id: str = "", model: str = "") -> list:
    """兜底：模型不支持图片输入时，把消息列表中残留的 image_url 交给视觉模型转成描述文本。

    正常情况下图片应在组装消息时（_human_content / session_messages_to_langchain）
    就完成视觉模型描述降级；此函数用于防御未来任何新路径把 image_url 漏进来（例如
    某些工具/注入块直接向消息追加图片），避免纯文本模型再次收到 400
    unknown variant `image_url`。命中非视觉模型且无图片时原样返回。

    provider_id / model 可选：与 _model_supports_vision 一致，基于本次实际使用的模型判断，
    而非全局 config.model（修复切换厂商后误判）。
    """
    if _model_supports_vision(config, provider_id=provider_id, model=model):
        return messages

    from tools.vision_router import image_to_text

    out = []
    changed = False
    for message in messages:
        content = getattr(message, "content", None)
        if not isinstance(content, list):
            out.append(message)
            continue
        parts = []
        images = []
        for item in content:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "image_url":
                url = str((item.get("image_url") or {}).get("url") or "")
                if url.startswith("data:image/"):
                    images.append(url)
                    changed = True
                else:
                    parts.append(item)
            elif item.get("type") == "text":
                parts.append(item)
            else:
                parts.append(item)
        if not images:
            out.append(message)
            continue
        text_parts = [str(p.get("text") or "") for p in parts if p.get("type") == "text" and p.get("text")]
        text = "\n".join(text_parts).strip() or "请分析这些图片。"
        ocr_sections = [f"[图片描述]\n{image_to_text(url)}" for url in images]
        new_text = text + "\n\n" + "\n\n".join(ocr_sections)
        if hasattr(message, "model_copy"):
            out.append(message.model_copy(update={"content": new_text}))
        else:
            out.append(message.copy(update={"content": new_text}))
    if changed:
        logger.info("[ocr_fallback] 兜底：已将 %d 条消息中的图片转为视觉模型描述文本（模型不支持视觉）", sum(1 for m in messages if isinstance(getattr(m, "content", None), list) and any(isinstance(i, dict) and i.get("type") == "image_url" for i in m.content)))
    return out


def compact_history_messages(messages: list, config: AgentConfig, memory=None) -> list:
    # 与 agent_run 的硬上限口径一致：token 超阈值 或 条数超过硬上限都压缩，
    # 否则这条兜底路径会跟主路径给出不一致的历史长度（P1 修复）。
    if (should_compact(messages, config.model, config.context_window_tokens)
            or len(messages) > HARD_MESSAGE_LIMIT):
        return compact_messages(messages, config.model, config.context_window_tokens, memory,
                                use_jev_compaction=getattr(config, "jev_compaction_enabled", False))
    return messages


def _extract_steps_from_messages(messages: list) -> list[dict]:
    """从消息历史中提取中间步骤（工具调用 + 思考）"""
    steps = []
    for msg in messages:
        if msg.type == "ai" and hasattr(msg, "tool_calls") and msg.tool_calls:
            # AI 调用工具 —— 这是"思考"步骤
            name = _extract_tool_name(msg)
            args = _extract_tool_args(msg)
            thought = msg.content or ""
            steps.append({
                "type": "tool_call",
                "tool": name,
                "args": args,
                "thought": thought,
            })
        elif msg.type == "tool":
            # 工具返回结果
            tool_name = getattr(msg, "name", "") or ""
            raw = msg.content
            try:
                import json
                result_text = json.dumps(json.loads(raw), ensure_ascii=False) if raw.startswith("{") else raw
            except (json.JSONDecodeError, ValueError):
                result_text = raw
            # P1-5：带上状态分类，让历史回放也能区分「空结果」与「报错」
            try:
                from tool_result import classify, is_error

                _status = classify(result_text if isinstance(result_text, str) else str(result_text))
                _is_err = is_error(_status)
            except Exception:
                _status, _is_err = "ok", False
            steps.append({
                "type": "tool_result",
                "tool": tool_name,
                "result": _truncate(result_text),
                "result_full": result_text,
                "status": _status,
                "error": _is_err,
            })
        elif msg.type == "ai" and msg.content and not getattr(msg, "tool_calls", None):
            # AI 的纯文本思考（非工具调用）
            pass  # 不做特殊处理，因为最终回复会包含
    
    return steps


def _truncate_args(args: object, max_len: int = 80) -> str:
    """截断工具参数，用于反思日志。"""
    text = json.dumps(args, ensure_ascii=False) if isinstance(args, dict) else str(args)
    return text[:max_len] + "…" if len(text) > max_len else text


_retry_notifications_ctx: contextvars.ContextVar[list] = contextvars.ContextVar("retry_notifications", default=list)
# 限流等待窗口：ContextVar 持有「每请求可变容器」（与 _retry_notifications_ctx 同理，
# set 是 context 局部的，但容器本身跨 context 共享，故子任务里的写入对父任务可见）。
# RetryableLLM 在等待 429 冷却前置上截止时间，外层空闲看门狗据此豁免——
# 等待期间 LangGraph 不产生任何事件，否则会被误判为「模型卡死」而强杀整轮。
_llm_wait_ctx: contextvars.ContextVar[list] = contextvars.ContextVar("llm_wait_until", default=None)

def _mark_llm_wait(seconds: float) -> None:
    """标记「接下来 seconds 秒内 LLM 在限流等待」，让外层空闲看门狗跳过超时判定。

    仅当本请求已 set 过容器（stream_run 会做）才生效；未设置时为 no-op——
    避免写进跨请求共享的默认容器而串到别的会话。
    """
    try:
        box = _llm_wait_ctx.get()
        if box is not None:
            box[0] = time.time() + max(0.0, float(seconds))
    except Exception:
        pass


def llm_waiting() -> bool:
    """当前是否处于 LLM 限流等待窗口内（供 is_busy 跳过空闲超时检查）。"""
    try:
        box = _llm_wait_ctx.get()
        return box is not None and time.time() < float(box[0])
    except Exception:
        return False


# 无事件长任务的「忙」计数（每请求一个可变容器，跨 context 共享）。
# 用计数而非截止时间：上下文压缩这类操作耗时不可预知，截止时间可能中途过期。
# 它们会长时间 await 且不产生任何图事件，必须让外层空闲看门狗豁免，
# 否则会被误判为「模型卡死」而强杀整轮（线上实测：压缩 87s 被误杀，final_len=0）。
_op_busy_ctx: contextvars.ContextVar[list] = contextvars.ContextVar("op_busy_count", default=None)


class OpBusy:
    """with 语法标注「无事件的长任务进行中」，供 is_busy 豁免外层空闲超时。

    以 with 语义承载 try/finally，保证异常路径也会减计数——不会把看门狗永久关掉。
    """

    def __enter__(self):
        box = _op_busy_ctx.get()
        if box is not None:
            box[0] += 1
        return self

    def __exit__(self, *exc):
        box = _op_busy_ctx.get()
        if box is not None and box[0] > 0:
            box[0] -= 1
        return False


def op_busy() -> bool:
    """当前是否有「无事件的长任务」在进行（供 is_busy 跳过空闲超时检查）。"""
    try:
        box = _op_busy_ctx.get()
        return bool(box) and box[0] > 0
    except Exception:
        return False


# 外层空闲看门狗阈值的额外余量（秒）：盖住内层每次重试的退避 + 建连开销。
_LLM_TIMEOUT_MARGIN_SECONDS = 30.0


def resolve_outer_idle_timeout(config) -> float:
    """解析外层空闲看门狗阈值：取「配置值」与「内层 idle 重试总预算 + 余量」的较大者。

    ⚠️ 必须 ≥ 内层总预算，否则外层会抢在内层重试序列跑完前熔断，导致 RetryableLLM 的
    空闲重试**实际永远不生效**（历史故障：外层硬编码 90s < 内层 120s 时就是这样）。
    `llm_timeout_seconds` 为 0 或缺省表示「自动按内层预算推导」。
    """
    configured = float(getattr(config, "llm_timeout_seconds", 0.0) or 0.0)
    idle = float(getattr(config, "llm_idle_timeout_seconds", 90.0) or 0.0)
    retries = int(getattr(config, "llm_idle_max_retries", 0) or 0)
    inner_budget = idle * (retries + 1) + _LLM_TIMEOUT_MARGIN_SECONDS
    return max(configured, inner_budget)


def _make_inbox_pre_hook(user_id: str):
    """构造 create_react_agent 的 pre_model_hook：在每次 LLM 调用边界把 next_step 待办注入。

    仅在 LLM 调用边界注入、不打断正在执行的工具（与用户确认的「注入时机」一致）。

    pre_model_hook 是 LangGraph 的节点函数，签名 (state, runtime, config)。
    - state["messages"]: 当前图的对话状态（list[BaseMessage]）
    - config["configurable"]["thread_id"]: run 写入的 thread_key = "{user_id}:{session_id}"

    返回值：{"messages": [...]} —— 把注入消息追加进 graph state 的 messages（持久化到历史），
    同时作为 agent 节点（LLM）的输入。无待注入消息时返回 None，图行为零变化。
    """
    from inbox import get_inbox_manager

    def _hook(state, runtime=None, config=None) -> Optional[dict]:
        try:
            # LangGraph 会按节点参数名注入可运行配置；这里保持参数名为 config 但不加
            # Pydantic/RunnableConfig 类型注解，避免其被参数改写为严格类型，保证原样透传。
            thread_key = (config or {}).get("configurable", {}).get("thread_id", "")
            if not thread_key or ":" not in thread_key:
                return None
            _uid, _sid = thread_key.split(":", 1)
            if _uid != user_id:
                return None
            inbox = get_inbox_manager().get(_uid, _sid)
            claims = inbox.claim_next_step()
            if not claims:
                return None
            msgs = list(state.get("messages", []) or [])
            for _c in claims:
                msgs.append(HumanMessage(content=_c["content"]))
                get_inbox_manager().record_injected(_uid, _sid, _c["content"])
            return {"messages": msgs}
        except Exception:
            # 注入失败绝不影响主流程：无配置/无会话/异常都原样放行
            return None

    return _hook


_TODO_GUARD_MARK = "【任务清单收尾检查】"


def _make_todo_guard_post_hook():
    """构造 create_react_agent 的 post_model_hook：收尾前强制过一次任务清单。

    问题：模型常常做完活直接给最终回答，忘了把 todo 标 done，UI 就停在「3/4 已完成」。
    机制：create_react_agent 在「模型输出无 tool_calls（即准备结束本轮）」时会经过
    post_model_hook，此处返回 Command(goto="agent") 即可让模型再走一轮。
    - 仅当本轮 todo（peek 缓存，即本轮 create/update 过的清单）仍有 pending/in_progress 时介入；
    - 每轮最多提醒一次（按注入消息里的标记去重），避免与模型拉锯成死循环；
    - 工具调用轮、无清单、已全部完成都原样放行（返回 None，图行为零变化）；
    - 任何异常都放行，绝不影响主流程。

    模型收到提醒后应调用 manage_todo 更新状态（完成→done，做不了→blocked 并说明），
    再补一句收尾说明；agent_run 的结束兜底会再检查一次并如实提示用户。
    """
    def _hook(state, runtime=None, config=None) -> Optional[Command]:
        try:
            thread_key = (config or {}).get("configurable", {}).get("thread_id", "")
            if not thread_key:
                return None
            msgs = list(state.get("messages", []) or [])
            last = msgs[-1] if msgs else None
            # 只在「模型给出最终回答」这一刻介入；工具调用轮不打扰
            if not isinstance(last, AIMessage) or getattr(last, "tool_calls", None):
                return None
            # 高危命令确认 / 文件授权：模型是「故意停下等用户」的，绝不能逼它继续
            for _m in reversed(msgs[:-1]):
                if isinstance(_m, ToolMessage):
                    if "__CONFIRM_NEEDED__" in str(_m.content) or "__PERMISSION_NEEDED__" in str(_m.content):
                        return None
                    break  # 只看紧邻的最后一条工具结果
            # 本轮已提醒过 → 放行，交给结束兜底如实提示
            if any(_TODO_GUARD_MARK in str(getattr(m, "content", "")) for m in msgs):
                return None
            from tools.todo_tools import peek_todo_list, unfinished_items
            unfinished = unfinished_items(peek_todo_list(thread_key))
            if not unfinished:
                return None
            listing = "\n".join(
                f"- {i.get('id')}: {i.get('content')}" for i in unfinished
            )
            reminder = (
                f"{_TODO_GUARD_MARK}\n"
                f"你正要结束本轮，但任务清单还有 {len(unfinished)} 项未完成：\n{listing}\n"
                "请先用 manage_todo 更新它们的真实状态：已完成的用 complete_todo；"
                "确实没做或做不了的用 update_todo 标为 blocked，并在最终回答里说明原因。"
                "更新后只补一句清单收尾情况，不要重复之前的完整回答。"
            )
            logger.info(
                "[todo] 收尾守卫：%d 项未完成，提醒模型收尾（thread_key=%s）",
                len(unfinished), thread_key,
            )
            # 与 pre_model_hook 一致：返回完整 messages 列表（add_messages 按 id 去重，不会重复）
            return Command(
                goto="agent",
                update={"messages": msgs + [HumanMessage(content=reminder)]},
            )
        except Exception:
            return None

    return _hook


def _make_early_stop_post_hook():
    """构造 post_model_hook：模型只输出行动预告就收尾时，把它拉回图里继续做。

    与 todo guard 共用 create_react_agent 的 post_model_hook 插槽（由 agent_init
    串起来），此处只在「本次回复是行动预告且这一轮完全没碰过工具」时介入：
    - 最多续跑 _EARLY_STOP_MAX_NUDGES 次，按本轮注入的标记计数（独立于用户上一轮）；
    - 正在等用户确认/授权（ToolMessage 带确认标记）时不介入——那是故意停下；
    - 本轮已有工具调用/工具结果时不介入——那是正常的多轮执行，不是早停；
    - 任何异常都放行，绝不影响主流程。
    """
    def _hook(state, runtime=None, config=None) -> Optional[Command]:
        try:
            msgs = list(state.get("messages", []) or [])
            last = msgs[-1] if msgs else None
            if not isinstance(last, AIMessage) or getattr(last, "tool_calls", None):
                return None
            if not _looks_like_action_preview(_message_text(getattr(last, "content", ""))):
                return None

            # 等用户确认/授权是「故意停下」，不能逼它继续
            for _m in reversed(msgs[:-1]):
                if isinstance(_m, ToolMessage):
                    if any(k in str(_m.content) for k in ("__CONFIRM_NEEDED__", "__PERMISSION_NEEDED__")):
                        return None
                    break

            # 从末尾往前数本轮的续跑次数；遇到未标记的 HumanMessage 即本轮用户边界。
            # 用「边界 + 计数」而不是「全历史有无标记」，否则用过一次后这个会话永久失效。
            nudges = 0
            tool_seen = False
            for _m in reversed(msgs[:-1]):
                _c = str(getattr(_m, "content", "") or "")
                if _EARLY_STOP_MARK in _c:
                    nudges += 1
                    continue
                if isinstance(_m, ToolMessage) or getattr(_m, "tool_calls", None):
                    tool_seen = True
                if isinstance(_m, HumanMessage) and _TODO_GUARD_MARK not in _c:
                    break
            if tool_seen or nudges >= _EARLY_STOP_MAX_NUDGES:
                return None

            reminder = (
                f"{_EARLY_STOP_MARK}\n"
                f"你上一条回复只说了接下来要做什么（第 {nudges + 1}/{_EARLY_STOP_MAX_NUDGES} 次自动续跑），"
                "任务其实还没执行。\n"
                "请立刻执行上一条用户消息里的任务：能调用工具就马上调用工具开始做，做完再给完整结论；"
                "确实做不了就直接说明原因和结论。\n"
                "不要重复行动预告，也不要复述上一条已经说过的话。"
            )
            logger.info(
                "[early_stop] 行动预告式早停，拉回模型续跑 %d/%d（msgs=%d）",
                nudges + 1, _EARLY_STOP_MAX_NUDGES, len(msgs),
            )
            return Command(
                goto="agent",
                update={"messages": msgs + [HumanMessage(content=reminder)]},
            )
        except Exception:
            return None

    return _hook


def _on_llm_idle_retry(attempt: int, reason: str, wait: float = 0.0):
    """把 LLM 重试事件（空闲超时 / 限流）记录到当前请求队列，供 stream_run 转成 SSE 告知前端。

    wait: 本次重试前的等待秒数（限流固定 30s；空闲超时为 0），前端据此提示「等 N 秒再重试」。
    """
    try:
        _retry_notifications_ctx.get().append({"attempt": attempt, "reason": reason, "wait": wait})
    except Exception:
        pass


def _chunk_has_progress(chunk) -> bool:
    """判断一个 LLM 流式 chunk 是否代表「真实进展」（应刷新空闲看门狗）。

    仅以下情况算进展：
      - 有正文 content（非空字符串 / 非空列表）
      - 有工具调用块 tool_call_chunks
      - 推理模型的思考 token（reasoning_content 属性，或 additional_kwargs 中的推理字段）
    空 keepalive chunk（如上游为保活发出的 role-only / 空 data 块）不算进展，
    否则空闲看门狗会被空包一直重置，导致上游假死时既不超时也不重试。
    """
    if chunk is None:
        return False
    if getattr(chunk, "content", None):
        return True
    if getattr(chunk, "tool_call_chunks", None):
        return True
    if getattr(chunk, "reasoning_content", None):
        return True
    ak = getattr(chunk, "additional_kwargs", None) or {}
    if any(k in ak for k in ("reasoning_content", "reasoning", "thinking")):
        return True
    return False


async def _astream_with_idle_timeout(agen, idle_timeout: float):
    """包装异步生成器：若首块超时未到，或任意相邻两次「有效进展」之间的间隔超过 idle_timeout，
    抛出 asyncio.TimeoutError（交由 RetryableLLM 就地重发本次 LLM 调用）。

    ponytail: 用「距上次有效进展」而非「距上次任意 chunk」计时——上游只发空 keepalive 时，
    空包会不断抵达使 __anext__ 立即返回，若按「任意 chunk」计时则永不触发，retry 失效。
    """
    last_progress = time.monotonic()
    try:
        first = await asyncio.wait_for(agen.__anext__(), timeout=idle_timeout)
    except StopAsyncIteration:
        return
    if _chunk_has_progress(first):
        last_progress = time.monotonic()
    yield first
    while True:
        try:
            chunk = await asyncio.wait_for(agen.__anext__(), timeout=idle_timeout)
        except StopAsyncIteration:
            return
        if _chunk_has_progress(chunk):
            last_progress = time.monotonic()
        elif time.monotonic() - last_progress > idle_timeout:
            # 长时间只有空 keepalive、无任何真实进展 → 判超时，触发重试
            raise asyncio.TimeoutError()
        yield chunk


# 限流等待豁免窗口的额外余量（秒）：覆盖一次 429 后「SDK 自带重试 + 建连」的耗时，
# 保证连续多次限流重试的豁免窗口能与下一次无缝衔接（见 _mark_llm_wait 调用处）。
_RL_WAIT_MARGIN_SECONDS = 20.0


class RetryableLLM(Runnable):
    """包裹 chat model，做两类「就地重试」——不重启整个 LangGraph 节点，已执行的工具结果会被保留：

    1. 空闲超时：一次调用在 idle_timeout 内未产出首个 token（或块间停顿过久）→ 退避重试。
    2. 限流(429)：上游回 rate limit 时**不立即抛异常**，固定等待 rate_limit_wait 秒后重试
       （默认 30s），并通过 on_retry 上报，供上层转成 SSE 提示用户「限流，等待 N 秒后重试」。

    - 重试次数分别由 max_idle_retries / max_rate_limit_retries 控制。
    - 限流重试仅在「本次调用尚未产出任何 chunk」时进行——否则重发会重复已流出的内容。
    - 其它异常直接上抛（连接级错误交给 LangChain 自带的 max_retries 处理）。
    """

    def __init__(
        self,
        llm,
        idle_timeout: float = 90.0,
        max_idle_retries: int = 3,
        on_retry=None,
        rate_limit_wait: float = 30.0,
        max_rate_limit_retries: int = 3,
        max_overflow_retries: int = 1,
    ):
        self.llm = llm
        self.idle_timeout = idle_timeout
        self.max_idle_retries = max_idle_retries
        self.on_retry = on_retry
        self.rate_limit_wait = rate_limit_wait
        self.max_rate_limit_retries = max_rate_limit_retries
        self.max_overflow_retries = max_overflow_retries

    def bind_tools(self, tools, **kwargs):
        return RetryableLLM(
            llm=self.llm.bind_tools(tools, **kwargs),
            idle_timeout=self.idle_timeout,
            max_idle_retries=self.max_idle_retries,
            on_retry=self.on_retry,
            rate_limit_wait=self.rate_limit_wait,
            max_rate_limit_retries=self.max_rate_limit_retries,
            max_overflow_retries=self.max_overflow_retries,
        )

    async def astream(self, input, config=None, **kwargs):
        # ponytail: 发包前最后一道防线——剔除 arguments 非法的 tool_call 块。
        # checkpoint 修复（_repair_checkpoint_tool_history）在 on_chat_model_start
        # 事件里跑，那时本次 model_input 已从 checkpoint 加载完，修的是「下一次」；
        # 而 post_model_hook 注入的脏 AIMessage 在节点内直接进 LLM input，根本不过
        # checkpoint。两处都会让 invalid_tool_calls 原样回灌 → 400 must be valid JSON。
        # 这里在真正构造 payload 前整块剔除（连带其后 tool 结果，避免孤儿 ToolMessage）。
        input = _sanitize_llm_input(input)
        idle_attempt = 0
        rl_attempt = 0
        ovf_attempt = 0
        while True:
            agen = None
            yielded = False
            try:
                agen = self.llm.astream(input, config=config, **kwargs)
                async for chunk in _astream_with_idle_timeout(agen, self.idle_timeout):
                    yielded = True
                    yield chunk
                return
            except Exception as e:
                # 先清理挂起的连接，避免重试时泄漏
                if agen is not None:
                    try:
                        await agen.aclose()
                    except Exception:
                        pass
                # ── 限流(429)：不立即抛异常，固定等待后就地重试本次 LLM 调用 ──
                # 仅当本次尚未产出任何 chunk 时才可安全重试（否则会重复已流出的内容）。
                if (
                    not yielded
                    and is_rate_limit_error(e)
                    and rl_attempt < self.max_rate_limit_retries
                ):
                    rl_attempt += 1
                    if self.on_retry:
                        try:
                            self.on_retry(rl_attempt, "rate_limit", self.rate_limit_wait)
                        except Exception:
                            pass
                    # 等待期间无任何图事件 → 标记豁免窗口，避免被外层空闲看门狗(≈90s)误杀。
                    # 余量必须盖住「本次 429 后 SDK 自带重试」的耗时，使连续多次限流重试的
                    # 豁免窗口首尾相接；否则中间出现空档时 now-last_event_at 已超阈值会被强杀。
                    _mark_llm_wait(self.rate_limit_wait + _RL_WAIT_MARGIN_SECONDS)
                    logger.warning(
                        "[RetryableLLM] 限流(429)，等待 %.0fs 后重试本次调用（第 %d/%d 次）",
                        self.rate_limit_wait, rl_attempt, self.max_rate_limit_retries,
                    )
                    await asyncio.sleep(self.rate_limit_wait)
                    continue
                # ── 上下文超长(context-overflow)：先压缩 checkpoint，再重试本次 LLM 调用 ──
                # 仅当尚未产出 chunk、且运行层已注入压缩 handler（set_overflow_compact_handler）
                # 时才可能安全重试。压缩成功(handler 返回 True) → 重试；压缩失败/无 handler → 上抛。
                if (
                    not yielded
                    and is_context_overflow(e)
                    and ovf_attempt < self.max_overflow_retries
                ):
                    handler = get_overflow_compact_handler()
                    if handler is None:
                        raise
                    ok = False
                    try:
                        ok = bool(await handler())
                    except Exception:
                        ok = False
                    if not ok:
                        raise
                    ovf_attempt += 1
                    if self.on_retry:
                        try:
                            self.on_retry(ovf_attempt, "context_overflow")
                        except Exception:
                            pass
                    logger.warning(
                        "[RetryableLLM] 上下文超长，已压缩 checkpoint，重试本次调用（第 %d/%d 次）",
                        ovf_attempt, self.max_overflow_retries,
                    )
                    continue
                # ── 空闲超时：退避后重试 ──
                if isinstance(e, asyncio.TimeoutError) and idle_attempt < self.max_idle_retries:
                    idle_attempt += 1
                    if self.on_retry:
                        try:
                            self.on_retry(idle_attempt, "idle_timeout")
                        except Exception:
                            pass
                    # ponytail: 空闲重试期间（等待重发首 token + 退避）LangGraph 不产生任何事件，
                    # 若不像限流那样标记豁免窗口，外层 90s 空闲看门狗会在重试序列中途强杀整轮——
                    # 这正是用户「90s 没收到回复就断开、且没重试」的根因（空闲重试被外层看门狗掐死，
                    # 转而产出 _timeout 错误而非真正的重试）。此处标记的窗口需盖住余下可能的最长重试序列：
                    # 本次调用尚未结束，任一 retry 都可能再次超时，故按「最多还会空闲 (剩余重试+1) 次 × idle」上界豁免。
                    _remaining = (self.max_idle_retries - idle_attempt + 1) * self.idle_timeout
                    _mark_llm_wait(_remaining + min(2 ** (idle_attempt - 1), 5))
                    logger.warning(
                        "[RetryableLLM] 空闲超时，退避 %.1fs 后重试本次调用（第 %d/%d 次）",
                        min(2 ** (idle_attempt - 1), 5), idle_attempt, self.max_idle_retries,
                    )
                    await asyncio.sleep(min(2 ** (idle_attempt - 1), 5))
                    continue
                raise

    async def ainvoke(self, input, config=None, **kwargs):
        # 统一走 astream，使「空闲超时 + 重试」逻辑只写在一处
        chunks = []
        async for chunk in self.astream(input, config=config, **kwargs):
            chunks.append(chunk)
        if not chunks:
            raise ValueError("LLM 未返回任何内容")
        merged = chunks[0]
        for c in chunks[1:]:
            merged = merged + c
        return merged

    def invoke(self, input, config=None, **kwargs):
        # 同步路径：直接透传到底层模型（流式/异步路径才走空闲超时 + 重试）。
        # LangGraph 的流式节点只调用 ainvoke，故此处无需重试逻辑。
        return self.llm.invoke(input, config=config, **kwargs)
